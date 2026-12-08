import io
import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from campus_agent.cli import process, scan
from campus_agent.forms import FormResult, Review, permitted, plan_fields
from campus_agent.match import analyze, answer_questions, approved_facts, classify
from campus_agent.materials import letter, pdf_bytes, sha_file
from campus_agent.settings import Settings, today
from campus_agent.sources import Links, NoRedirect, PublicReader, alert_jobs, make_job, parse_rocs
from campus_agent.store import Store, stamp

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = json.loads((ROOT / "examples/synthetic-postings.json").read_text())
FACT = {"id": "office", "source": "reviewed test resume", "text": "At Example Co., I maintained weekly spreadsheets.",
        "verified": True, "tags": ["records", "data", "office"]}


def applicant():
    return {"confirmed": True, "facts": [FACT],
            "fields": {"first_name": "Sample", "last_name": "Applicant", "email": "applicant@example.invalid"},
            "eligibility": {"graduate": False, "federal_work_study": False, "major": "Computer Science",
                            "school": "Example University", "minor": "Economics",
                            "graduation": "May 2030", "weekly_other_campus_hours": 0, "hours_as_of": str(today())}}


def posting(**overrides):
    fields = dict(EXAMPLES[0], **overrides)
    return make_job(fields)


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "config.toml"
        self.config.write_text('[oit]\nenabled=false\n')
        self.settings = Settings(self.config)
        self.store = Store(self.settings.state)
        self.addCleanup(self.store.close)

    def test_synthetic_postings(self):
        job = posting()
        score, review, eligible = classify(job, applicant())
        self.assertGreaterEqual(score, 83)
        self.assertTrue(eligible)
        self.assertIn("Review the posting’s minimum qualifications", review)
        self.assertEqual(classify(make_job(EXAMPLES[1]), applicant())[2], False)

    def test_eligibility(self):
        for changes in [
            {"requirements": "Federal Work-Study award required."},
            {"requirements": "Must be enrolled in a master's degree program."},
            {"location": "Newark, NJ"},
            {"on_campus": False},
            {"hours": "21–24 hours weekly"},
            {"deadline": "2026-12-05"},
        ]:
            with self.subTest(changes=changes):
                self.assertFalse(classify(posting(**changes), applicant(), date(2026, 12, 6))[2])
        self.assertTrue(classify(posting(requirements="Work-study not required. Master's preferred."),
                                 applicant())[2])
        profile = applicant()
        profile["eligibility"]["weekly_other_campus_hours"] = 8
        self.assertFalse(classify(posting(hours="15-20 hours per week"), profile)[2])
        _, review, eligible = classify(posting(hours="8-15 hours per week"), profile)
        self.assertTrue(eligible)
        self.assertTrue(any("combined campus work" in r for r in review))
        profile["eligibility"]["hours_as_of"] = str(today() - timedelta(days=31))
        self.assertTrue(any("past 30 days" in r for r in classify(posting(), profile)[1]))

    def test_canonical_dedupe_keeps_richer_posting_and_number(self):
        first = self.store.ingest(posting())
        self.assertEqual(first, self.store.ingest(posting(url=EXAMPLES[0]["url"] + "?utm_campaign=other")))
        self.assertEqual(first, self.store.ingest(posting(url="https://jobs.campus.example/postings/290000")))
        self.store.ingest(posting(partial=True, description=""))
        self.assertEqual(1, len(self.store.jobs()))
        self.assertIn("registrar office", self.store.job(first)["description"])

    def test_rocs_cross_post_merges_existing_partial_alert(self):
        self.store.ingest(posting())
        alert_url = "https://campus.handshake.example/jobs/123"
        partial = make_job({"url": alert_url, "title": "Assistant", "partial": True})
        self.store.ingest(partial)
        merged = make_job({"url": alert_url, "application_url": EXAMPLES[0]["url"], "title": "Office Assistant"})
        self.assertEqual("rocs:900001", self.store.ingest(merged))
        self.assertEqual("rocs:900001", self.store.ingest(partial))
        self.assertEqual(1, len(self.store.jobs()))
        self.assertEqual("SYN-001", self.store.jobs()[0]["number"])

    def test_alert_does_not_follow_tracking(self):
        def message(sender):
            return (f"From: Alerts <{sender}>\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
                    '<a href="https://campus.handshake.example/jobs/123?utm=tracking">Office Assistant</a>'
                    '<a href="https://tracking.invalid/jobs/456">External link</a>').encode()
        jobs = list(alert_jobs(message("alerts@notifications.handshake.example")))
        self.assertEqual(["handshake:123"], [row["id"] for row in jobs])
        self.assertEqual("Office Assistant", jobs[0]["title"])
        self.assertTrue(jobs[0]["partial"])
        self.assertFalse(list(alert_jobs(message("alerts@fake.invalid"))))

    def test_rocs_html_and_hourly_pay_not_guessed(self):
        html = """<table><tr><th>Recruitment/Posting Title</th><td>Student Assistant</td></tr>
        <tr><th>Department</th><td>Registrar</td></tr><tr><th>Posting Summary</th><td>Data entry.</td></tr>
        <tr><th>Minimum Salary</th><td>15.92</td></tr><tr><th>Working Hours</th><td>12–16 hours per week</td></tr>
        <tr><th>Position Status</th><td>Part Time</td></tr><tr><th>Work Arrangement</th><td>On-site</td></tr>
        <tr><th>City</th><td>New Brunswick</td></tr><tr><th>Posting Number</th><td>SYN-001</td></tr></table>
        <a href="/postings/900001/pre_apply">Apply for this Job</a>"""
        doc = Links(html)
        job = parse_rocs(doc.plain(), EXAMPLES[0]["url"], doc.links)
        self.assertEqual("SYN-001", job["number"])
        self.assertEqual("Registrar", job["department"])
        self.assertEqual("", job["hourly_pay"])
        self.assertEqual((12, 16), (job["hours_min"], job["hours_max"]))
        self.assertTrue(job["open"])
        self.assertTrue(job["application_url"].endswith("/pre_apply"))

    def test_llm_offline_fallback_and_grounded_pdf(self):
        p = applicant()
        p["facts"].append({"id": "bad", "text": "I managed a million staff.", "source": "unreviewed", "verified": False})
        job, facts = posting(), approved_facts(p)
        a = analyze(job, facts, {"enabled": True, "endpoint": "https://external.invalid"})
        self.assertEqual(a["engine"], "rules_fallback")
        text = letter(job, p, facts, a)
        self.assertIn(FACT["text"], text)
        self.assertIn("May 2030", text)
        self.assertNotIn("million staff", text)
        self.assertIn(b"%%EOF", pdf_bytes(text))
        questions = answer_questions(job, p, facts, a)
        self.assertTrue(all(not item["answer"] and not item["verified"] for item in questions))

    def test_llm_can_rank_and_only_use_fact_ids_from_resume(self):
        options = {"enabled": True, "endpoint": "http://127.0.0.1:11434/api/chat", "model": "fixture"}
        facts = approved_facts(applicant())
        with patch("campus_agent.match.build_opener") as openers:
            client = openers.return_value
            for ids, engine in [(["office"], "ollama"), (["fabricated"], "rules_fallback")]:
                reply = {"message": {"content": json.dumps({"fact_ids": ids, "focus": "data entry", "fit": "strong"})}}
                client.open.return_value = io.BytesIO(json.dumps(reply).encode())
                self.assertEqual(engine, analyze(posting(), facts, options)["engine"])
                sent = client.open.call_args.args[0]
                self.assertEqual(options["endpoint"], sent.full_url)
                self.assertNotIn(b"applicant@example.invalid", sent.data)

    def test_certification_requires_user_even_when_cached(self):
        p = applicant()
        p["approved_answers"] = {"rocs:900001": {"i certify this application": {"answer": "Yes", "confirmed": True}}}
        job = posting(questions=[{"text": "I certify this application", "choices": ["Yes", "No"]}])
        rows = answer_questions(job, p, approved_facts(p), {"fact_ids": [], "focus": "data entry"})
        self.assertFalse(rows[0]["verified"])

    def test_scan_retains_jobs_when_source_has_network_failure(self):
        self.config.write_text("[oit]\nenabled=true\n")
        self.settings = Settings(self.config)
        inbox = self.root / "private" / "postings"
        inbox.mkdir(parents=True)
        (inbox / "job.json").write_text(json.dumps(EXAMPLES[0]))
        with patch("campus_agent.sources.PublicReader.request", side_effect=PermissionError):
            scan(self.settings, self.store)
        self.assertEqual(1, len(self.store.jobs()))
        event = self.store.db.execute("SELECT event FROM events").fetchone()
        self.assertEqual("SOURCE_PAUSED", event[0])

    def test_robots_fail_closed_and_redirects_are_disabled(self):
        reader = PublicReader()
        with patch.object(reader, "request", return_value="User-agent: *\nDisallow: /postings/") as call:
            with self.assertRaises(PermissionError):
                reader.get("https://jobs.campus.example/postings/900001", "jobs.campus.example")
            self.assertEqual(1, call.call_count)
        self.assertIsNone(NoRedirect().redirect_request(None, None, None, None, None, None))

    def test_held_job_gets_materials_and_prepare_does_not_click(self):
        job_id = self.store.ingest(posting())
        with patch("campus_agent.cli.run_form") as browser:
            process(self.settings, self.store, self.store.job(job_id), applicant(), "prepare")
        browser.assert_not_called()
        self.assertEqual("NEEDS_REVIEW", self.store.job(job_id)["status"])
        self.assertEqual(2, self.store.db.execute("SELECT COUNT(*) FROM answers").fetchone()[0])
        self.assertIsNone(self.store.app(job_id)["click_started"])
        self.assertEqual(1, len(list(self.settings.state.glob("packets/*/cover-letter.pdf"))))

    def test_approval_scope_receipt_and_uncertain_retry(self):
        job_id = self.store.ingest(posting())
        self.store.packet(job_id, "packet-one", [])
        self.store.approve(job_id, "packet-one", "2099-01-01T00:00:00+00:00")
        with self.assertRaises(ValueError):
            self.store.reserve(job_id, "packet-two")
        self.store.reserve(job_id, "packet-one")
        with self.assertRaises(ValueError):
            self.store.reserve(job_id, "packet-one")
        with self.assertRaises(ValueError):
            self.store.record_receipt(job_id, "", "")
        process(self.settings, self.store, self.store.job(job_id), applicant(), "apply", True)
        self.assertEqual("NEEDS_REVIEW", self.store.job(job_id)["status"])
        self.store.record_receipt(job_id, "rocs:rx-9876", "https://jobs.campus.example/receipt/9876")
        self.assertEqual("SUBMITTED", self.store.job(job_id)["status"])
        with self.assertRaises(ValueError):
            self.store.set_status(job_id, "SUBMITTED", "", 0)
        self.store.set_status(job_id, "FAILED", "", 0)
        self.assertEqual("SUBMITTED", self.store.job(job_id)["status"])

    def test_expired_approval_and_unique_receipt(self):
        ids = [self.store.ingest(posting()), self.store.ingest(make_job(EXAMPLES[1]))]
        for job_id in ids:
            self.store.packet(job_id, "p", [])
            self.store.approve(job_id, "p", "2001-01-01T00:00:00+00:00")
            with self.assertRaises(ValueError):
                self.store.reserve(job_id, "p")
            self.store.approve(job_id, "p", "2099-01-01T00:00:00+00:00")
            self.store.reserve(job_id, "p")
        self.store.record_receipt(ids[0], "unique", "https://example.invalid/receipt")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.record_receipt(ids[1], "unique", "https://example.invalid/receipt")
        self.assertNotEqual("SUBMITTED", self.store.job(ids[1])["status"])

    def test_platform_gate_excludes_handshake(self):
        row = make_job({"source": "handshake", "url": "https://campus.handshake.example/jobs/123",
                        "title": "Office Assistant"})
        spec = {"host": "campus.handshake.example", "allow_prefill": True,
                "policy_evidence": "test", "url_pattern": ".*"}
        self.assertFalse(permitted(row, spec))

    def test_field_plan_passes_verified_education_experience_and_files_only(self):
        education = {"name": "uni", "label": "University", "type": "text", "existing": ""}
        experience = {"name": "employer", "label": "Employer", "type": "text", "existing": ""}
        resume = {"name": "resume", "label": "Resume", "type": "file", "existing": ""}
        certificate = {"name": "cert", "label": "I certify the application", "type": "checkbox", "existing": ""}
        spec = {"controls": {
            "uni": {"key": "school", "label": "University", "type": "text"},
            "employer": {"key": "experience.retail.employer", "label": "Employer", "type": "text"},
            "resume": {"key": "resume", "label": "Resume", "type": "file"},
        }}
        values = {"school": "Example University", "experience.retail.employer": "Example Co."}
        files = {"resume": Path("test.pdf")}
        fields = [(0, education), (1, experience), (2, resume)]
        mapping, plan = plan_fields(fields, spec, values, files)
        self.assertEqual({"uni", "employer", "resume"}, set(mapping))
        self.assertEqual(["Example University", "Example Co.", Path("test.pdf")], [item[2] for item in plan])
        for controls, attachments in [(fields + [(3, certificate)], files), (fields, {})]:
            with self.assertRaises(Review):
                plan_fields(controls, spec, values, attachments)

    def test_orchestration_pins_materials_and_only_calls_submit_after_approval(self):
        spec = """[apply]
enabled = true
[forms.rocs]
host = "jobs.campus.example"
url_pattern = "https://jobs.campus.example/postings/900001/pre_apply"
allow_prefill = true
policy_evidence = "local fixture only"
form_selector = "#application"
posting_selector = "#posting"
allow_submit = true
submission_policy_evidence = "local fixture only"
submit_pattern = "https://jobs.campus.example/postings/900001"
receipt_path_pattern = "/receipt/[0-9]+"
receipt_selector = "#receipt"
receipt_regex = "Accepted (?P<receipt>[0-9]+)"
"""
        self.config.write_text(spec)
        self.settings = Settings(self.config)
        job_id = self.store.ingest(posting(questions=[]))
        profile = applicant()
        profile["approved_qualifications"] = {job_id: posting()["requirements"]}
        resume = self.root / "test.pdf"
        resume.write_bytes(pdf_bytes("Test candidate's resume"))
        profile.update(resume_file=str(resume), resume_approved=True, resume_sha256=sha_file(resume))
        def browser(job, spec, profile, answers, files, submit, reserve):
            if submit:
                reserve()
                return FormResult(receipt_id="12345", receipt_url="https://jobs.campus.example/receipt/12345")
            return FormResult(fields=["Name"], files=[files["resume"].name, files["cover_letter"].name])
        with patch("campus_agent.cli.run_form", side_effect=browser) as mock:
            process(self.settings, self.store, self.store.job(job_id), profile, "prepare")
            self.assertEqual("PREPARED", self.store.job(job_id)["status"])
            self.assertFalse(mock.call_args.args[5])
            packet = self.store.app(job_id)["packet"]
            process(self.settings, self.store, self.store.job(job_id), profile, "apply", True)
            self.assertEqual(1, mock.call_count)
            self.store.approve(job_id, packet, "2099-01-01T00:00:00+00:00")
            process(self.settings, self.store, self.store.job(job_id), profile, "apply", True)
            process(self.settings, self.store, self.store.job(job_id), profile, "apply", True)
            self.assertEqual(2, mock.call_count)
            self.assertTrue(mock.call_args.args[5])
        self.assertEqual("SUBMITTED", self.store.job(job_id)["status"])


if __name__ == "__main__":
    unittest.main()
