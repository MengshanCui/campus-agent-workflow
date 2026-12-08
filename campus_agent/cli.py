import argparse
import fcntl
import json
import logging
import os
import plistlib
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

from .dashboard import dashboard
from .forms import Review, permitted, run_form
from .match import analyze, answer_questions, approved_facts, classify
from .materials import make_packet, resume_ingest
from .settings import Settings, private_write
from .sources import PublicReader, alert_jobs, gmail_credentials, gmail_feed, make_job, oit_feed, parse_rocs, rocs_feed
from .store import Store, digest

LOG = logging.getLogger("campus_agent")


def packets_for(directory, rows):
    return {job["id"]: directory / "packets" / (re.sub(r"[^A-Za-z0-9_-]", "-", job["id"])[:80]
             + "-" + digest(job["id"])[:10]) for job in rows}


def refresh(settings, store):
    rows = store.jobs()
    events = store.db.execute("SELECT time,event,detail FROM events ORDER BY id DESC LIMIT 25").fetchall()
    return dashboard(settings, rows, events, packets_for(settings.state, rows))


def display_job_id(job_id):
    return job_id if re.fullmatch(r"[\w:.-]{1,100}", job_id) else "posting"


def problem(error):
    # Network responses, screenshots, field values, browser exceptions and tokens are never logged.
    if isinstance(error, HTTPError):
        return "HTTP " + str(error.code)
    if isinstance(error, ModuleNotFoundError):
        return "Optional dependency is missing"
    if isinstance(error, PermissionError):
        return "Access policy, robots check, or credentials require review"
    return type(error).__name__


def read_local_postings(directory, on_issue):
    for path in sorted(directory.glob("*.json")):
        try:
            if path.stat().st_size > 2_000_000:
                raise ValueError("Posting import exceeds size limit")
            data = json.loads(path.read_text())
        except (OSError, ValueError) as error:
            on_issue("posting_import", error)
            continue
        for posting in data if isinstance(data, list) else [data]:
            try:
                yield make_job(posting)
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                on_issue("posting_import", error)


def read_alert_inbox(directory):
    for path in sorted(directory.glob("*.eml")):
        if path.stat().st_size <= 2_000_000:
            yield from alert_jobs(path.read_bytes())


def scan(settings, store):
    reader = PublicReader()
    rocs = settings.section("rocs")
    def on_issue(name, error):
        status = f"{name}: {problem(error)}"
        LOG.warning("%s", status)
        store.event("SOURCE_PAUSED", status)

    pending = [
        ("posting_import", read_local_postings(settings.path(settings.data.get("inbox", "private/postings")), on_issue)),
        ("alert_inbox", read_alert_inbox(settings.path(settings.data.get("mail_inbox", "private/alerts")))),
    ]
    if rocs.get("enabled"):
        pending.append(("rocs", rocs_feed(reader, rocs, int(settings.data.get("max_scan", 20)))))
    if settings.section("oit").get("enabled"):
        pending.append(("oit", oit_feed(reader)))
    if settings.section("gmail").get("enabled"):
        pending.append(("gmail", gmail_feed(settings)))
    for name, batch in pending:
        collected = 0
        try:
            for job in batch:
                try:
                    store.ingest(job)
                    collected += 1
                except ValueError as error:
                    on_issue(name, error)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError) as error:
            on_issue(name, error)
        LOG.info("%s: %s postings read", name, collected)


def process(settings, store, job, profile, mode, allow_submit=False):
    job_id = job["id"]
    old = store.app(job_id)
    if job["status"] == "SUBMITTED":
        return
    if old.get("click_started"):
        store.set_status(job_id, "NEEDS_REVIEW", "Submission may have occurred. Verify the receipt before any retry.", job["score"])
        return
    score, review, eligible = classify(job, profile)
    if not eligible:
        store.set_status(job_id, "FILTERED", " · ".join(review), score)
        return
    if mode == "scan":
        target = "NEEDS_REVIEW" if review else "DISCOVERED"
        if job["status"] == "PREPARED" and not review:
            target = "PREPARED"
        store.set_status(job_id, target, " · ".join(review), score)
        return
    if job["partial"]:
        store.set_status(job_id, "NEEDS_REVIEW", " · ".join(review), score)
        return
    facts = approved_facts(profile)
    assessment = analyze(job, facts, settings.section("llm"))
    bonus = {"strong": 4, "possible": 1, "weak": -8, "unrated": 0}[assessment["fit"]]
    score = max(0, min(score + bonus, 100))
    if assessment["engine"] == "rules_fallback":
        LOG.info("Local model unavailable for %s. Used verified fact rules.", display_job_id(job_id))
    answers = answer_questions(job, profile, facts, assessment)
    packet, directory, files = make_packet(settings, job, profile, facts, assessment, answers)
    store.packet(job_id, packet, answers)
    if not facts or profile.get("confirmed") is not True:
        review.append("Confirm your profile and resume facts")
    if not all(profile.get("fields", {}).get(field) for field in ("first_name", "last_name", "email")):
        review.append("Confirm your application name and email")
    if "resume" not in files:
        review.append("Approve the English resume PDF for attachment")
    if any(not row["verified"] for row in answers):
        review.append("Review unanswered or unverified application questions")
    for document in job["documents"]:
        if not re.fullmatch(r"resume(?:/cv)?|cv|cover letter(?:/letter of application)?|letter of application", document, re.I):
            review.append("A required application document needs review")
            break
    spec = settings.section("forms").get(job["platform"], {})
    if not permitted(job, spec):
        review.append("Platform automation permission is unverified. Open the application manually.")
    if review:
        private_write(directory / "review.txt", "\n".join(review) + "\n")
        store.set_status(job_id, "NEEDS_REVIEW", " · ".join(review), score)
        return
    # A draft run can prefill only. Live submission has separate platform, user, and run gates.
    wants_submit = (mode == "apply" and allow_submit and settings.section("apply").get("enabled") is True)
    if mode == "apply" and (not wants_submit or not permitted(job, spec, True)
                            or old.get("approval") != packet or (old.get("approval_expires") or "") <
                            datetime.now(timezone.utc).isoformat(timespec="seconds")):
        store.set_status(job_id, "NEEDS_REVIEW", "A permitted live submission needs a current approval for this packet.", score)
        return
    def reserve():
        store.reserve(job_id, packet)
    try:
        outcome = run_form(job, spec, profile, answers, files, wants_submit, reserve)
        if wants_submit:
            store.record_receipt(job_id, job["platform"] + ":" + outcome.receipt_id, outcome.receipt_url)
        else:
            details = f"Prefilled {len(outcome.fields)} fields and verified {len(outcome.files)} selected attachments."
            store.set_status(job_id, "PREPARED", details, score)
            private_write(directory / "review.txt", details + "\n")
    except Review as error:
        private_write(directory / "review.txt", str(error)[:3000] + "\n")
        reason = ("Submission may have occurred. Verify the receipt before any retry."
                  if store.app(job_id).get("click_started")
                  else "The application form needs manual review. Verify unexpected fields, sign-in, or attachments.")
        store.set_status(job_id, "NEEDS_REVIEW", reason, score)
    except Exception as error:
        if store.app(job_id).get("click_started"):
            store.set_status(job_id, "NEEDS_REVIEW", "Submission may have occurred. Verify the receipt before any retry.", score)
        else:
            store.set_status(job_id, "FAILED", "Form preparation failed. " + problem(error), score)
        LOG.warning("Form issue for %s: %s", display_job_id(job_id), problem(error))


def schedule(settings, minute, install):
    state = settings.state
    label = "local.example_campus.campus-job-agent"
    path = state / (label + ".plist")
    data = {
        "Label": label,
        "ProgramArguments": [sys.executable, "-m", "campus_agent", "--config", str(settings.filename), "run"],
        "WorkingDirectory": str(Path(__file__).resolve().parents[1]),
        "StartCalendarInterval": {"Minute": minute}, "RunAtLoad": True,
        "StandardOutPath": str(state / "launchd.stdout.log"), "StandardErrorPath": str(state / "launchd.stderr.log"),
        "ProcessType": "Background", "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
    }
    private_write(path, plistlib.dumps(data))
    print(path)
    domain = f"gui/{os.getuid()}"
    if install:
        agent = Path.home() / "Library/LaunchAgents" / path.name
        # Install a persistent copy before registering. Avoid replacing a running task from another project.
        if agent.is_file():
            if agent.read_bytes() != path.read_bytes():
                raise ValueError("A different launch agent already uses this label")
        else:
            private_write(agent, path.read_bytes())
        existing = subprocess.run(["launchctl", "print", f"{domain}/{label}"], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, check=False)
        if existing.returncode:
            subprocess.run(["launchctl", "bootstrap", domain, str(agent)], check=True)
        print(f"Registered {domain}/{label}")
    return path


def get_parser():
    parser = argparse.ArgumentParser(description="Example University Campus Job Application Agent")
    parser.add_argument("--config", default="config.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--mode", choices=["scan", "prepare", "apply"])
    run.add_argument("--job")
    run.add_argument("--offline", action="store_true")
    run.add_argument("--live-submit", action="store_true")
    imp = sub.add_parser("import")
    imp.add_argument("file", type=Path)
    imp.add_argument("--rocs-url")
    resume = sub.add_parser("resume")
    resume.add_argument("file")
    sub.add_parser("dashboard")
    sub.add_parser("gmail-auth")
    show = sub.add_parser("show")
    show.add_argument("job")
    approve = sub.add_parser("approve")
    approve.add_argument("job")
    approve.add_argument("--packet", required=True)
    plan = sub.add_parser("schedule")
    plan.add_argument("--minute", type=int, choices=range(60), default=17, metavar="0-59")
    plan.add_argument("--install", action="store_true")
    return parser


def execute(settings, store, args):
    action = args.command
    if action == "run":
        mode = args.mode or settings.data.get("mode", "prepare")
        if mode not in {"scan", "prepare", "apply"} or (args.live_submit and (mode != "apply" or not args.job or args.offline)):
            raise ValueError("Use --live-submit only in Apply mode with a single --job and a current scan")
        store.event("RUN_STARTED", mode)
        LOG.info("Run started (%s)", mode)
        if not args.offline:
            scan(settings, store)
        profile = settings.profile()
        store.save_profile(profile)
        if args.job:
            job = store.job(args.job)
            if job is None:
                raise ValueError("Unknown job ID")
            jobs = [job]
        else:
            jobs = store.jobs()
        for job in jobs:
            try:
                scheduled = (not args.offline and mode == "apply"
                             and settings.section("apply").get("run_approved_automatically") is True)
                process(settings, store, job, profile, mode, args.live_submit or scheduled)
            except Exception as error:
                active = store.app(job["id"]).get("click_started")
                status = "NEEDS_REVIEW" if active else "FAILED"
                reason = "Submission may have occurred. Verify the receipt before any retry." if active else "Processing failed. " + problem(error)
                store.set_status(job["id"], status, reason, job["score"])
                LOG.warning("Job %s: %s", display_job_id(job["id"]), problem(error))
        store.event("RUN_FINISHED", f"{mode}. {len(jobs)} postings processed.")
        LOG.info("Run finished (%s). %s postings processed.", mode, len(jobs))
        print(refresh(settings, store))
    elif action == "import":
        if args.rocs_url:
            job = parse_rocs(args.file.read_text(), args.rocs_url)
            print(store.ingest(job))
        else:
            data = json.loads(args.file.read_text())
            for raw in data if isinstance(data, list) else [data]:
                print(store.ingest(make_job(raw)))
        refresh(settings, store)
    elif action == "resume":
        print(resume_ingest(settings, args.file))
    elif action == "dashboard":
        print(refresh(settings, store))
    elif action == "gmail-auth":
        gmail_credentials(settings, authorize=True)
        print("Gmail read-only authorization installed")
    elif action in {"approve", "show"}:
        job = store.job(args.job)
        if job is None:
            raise ValueError("Unknown job ID")
        if action == "show":
            print(json.dumps({"job": job, "application": store.app(args.job),
                              "packet_dir": str(packets_for(settings.state, [job])[args.job])},
                             indent=2, ensure_ascii=False))
        else:
            platform = settings.section("forms").get(job["platform"], {})
            if job["status"] != "PREPARED" or not permitted(job, platform, True):
                raise ValueError("Approval requires a reviewed, prepared packet on an explicitly permitted platform")
            valid_until = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec="seconds")
            store.approve(args.job, args.packet, valid_until)
            print("Current packet approved for 24 hours")
    elif action == "schedule":
        schedule(settings, args.minute, args.install)


def main():
    os.umask(0o077)
    args = get_parser().parse_args()
    settings = Settings(args.config)
    handler = RotatingFileHandler(settings.state / "run.log", maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    try:
        with (settings.state / "agent.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("An agent command is already running.")
                return 0
            store = Store(settings.state)
            try:
                execute(settings, store, args)
            finally:
                store.close()
    except (OSError, ValueError, KeyError, ImportError, subprocess.CalledProcessError) as error:
        if isinstance(error, ValueError):
            print(str(error), file=sys.stderr)
        else:
            print(problem(error), file=sys.stderr)
        return 1
    finally:
        LOG.removeHandler(handler)
        handler.close()
    return 0
