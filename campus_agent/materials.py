import hashlib
import io
import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

from .settings import normalized, private_write, today
from .store import digest


def sha_file(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def resume_ingest(settings, filename):
    source = Path(filename).expanduser().resolve(strict=True)
    if source.stat().st_size > 10_000_000:
        raise ValueError("Resume exceeds 10 MB")
    if source.suffix.lower() == ".txt":
        text = source.read_text()
    elif source.suffix.lower() == ".pdf":
        if shutil.which("pdftotext"):
            text = subprocess.check_output(["pdftotext", "-layout", str(source), "-"], timeout=30).decode()
        else:
            from pypdf import PdfReader
            text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(source.read_bytes())).pages)
    else:
        raise ValueError("Import a text file or PDF")
    if not text.strip():
        raise ValueError("Resume contains no extractable text")
    private = settings.path("private")
    clean_name = "English-Resume" + source.suffix.lower()
    private_write(private / clean_name, source.read_bytes())
    private_write(private / "resume-source.txt", text)
    profile_path = settings.path(settings.data.get("profile", "private/profile.json"))
    profile = settings.profile()
    profile.update(resume_file=str((private / clean_name).relative_to(settings.root)),
                   resume_sha256=sha_file(private / clean_name), resume_source=source.name,
                   resume_approved=False, confirmed=False)
    # Extract searchable evidence for review. Existing curated facts retain their original sources.
    snippets = [normalized(line) for line in text.splitlines() if normalized(line)]
    private_write(private / "resume-candidates.json", json.dumps([
        {"id": f"resume_line_{i}", "source": source.name + f" extracted line {i}", "text": entry,
         "verified": False, "tags": []} for i, entry in enumerate(snippets, 1)], indent=2, ensure_ascii=False))
    private_write(profile_path, json.dumps(profile, indent=2, ensure_ascii=False))
    return clean_name


def letter(job, profile, facts, assessment):
    info = profile.get("eligibility", {})
    introduction = "I am applying for the " + job["title"] + " position"
    if job["department"]:
        introduction += " with " + job["department"]
    introduction += " at Example University."
    if info.get("school") and info.get("major"):
        introduction += " I am an undergraduate studying " + info["major"] + " at " + info["school"]
        if info.get("minor"):
            introduction += ", with a minor in " + info["minor"]
        if info.get("graduation"):
            introduction += ". I expect to graduate in " + info["graduation"]
        introduction += "."
    name = " ".join(normalized(profile.get("fields", {}).get(k)) for k in ("first_name", "last_name")).strip()
    evidence = " ".join(facts[i]["text"].rstrip(".") + "." for i in assessment["fact_ids"])
    bridge = {
        "data entry": "I would bring the same attention to detail to maintaining accurate records and supporting the day-to-day work of your office.",
        "office support": "I would bring a careful and organized approach to supporting your team and responding to routine requests.",
        "technology support": "I would bring a systematic approach to troubleshooting and explaining technical steps clearly to students and staff.",
    }[assessment["focus"]]
    return "\n\n".join(filter(None, ["Dear Hiring Committee,", introduction, evidence,
        bridge + " Thank you for considering my application.", "Sincerely,\n" + (name or "[Your name]")])) + "\n"


def pdf_bytes(text):
    substitutions = str.maketrans({"–": "-", "—": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "…": "..."})
    lines = [line for paragraph in text.translate(substitutions).splitlines()
             for line in (textwrap.wrap(paragraph, 81) or [""])]
    if len(lines) > 43:
        raise ValueError("Cover letter exceeds one page")
    def pdf_string(line):
        return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("cp1252", "replace")
    drawing = b"BT /F1 11 Tf 15 TL 58 729 Td\n" + b"".join(
        b"(" + pdf_string(line) + b") Tj T*\n" for line in lines) + b"ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        f"<< /Length {len(drawing)} >>\nstream\n".encode() + drawing + b"\nendstream",
    ]
    result = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, content in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode() + content + b"\nendobj\n")
    start = len(result)
    result.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for number in offsets[1:]:
        result.extend(f"{number:010d} 00000 n \n".encode())
    result.extend(f"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(result)


def make_packet(settings, job, profile, facts, assessment, answers):
    name = re.sub(r"[^A-Za-z0-9_-]", "-", job["id"])[:80]
    directory = settings.state / "packets" / (name + "-" + digest(job["id"])[:10])
    text = letter(job, profile, facts, assessment)
    pdf = pdf_bytes(text)
    private_write(directory / "cover-letter.txt", text)
    private_write(directory / "cover-letter.pdf", pdf)
    private_write(directory / "answers.json", json.dumps(answers, indent=2, ensure_ascii=False))
    private_write(directory / "evidence.json", json.dumps({
        "job_url": job["url"], "job_number": job["number"], "prepared_on": str(today()),
        "assessment": assessment, "facts_used": [facts[i] for i in assessment["fact_ids"]],
    }, indent=2, ensure_ascii=False))
    resume = settings.path(profile["resume_file"]) if profile.get("resume_file") else None
    valid_resume = (resume is not None and resume.is_file() and resume.suffix.lower() == ".pdf"
                    and profile.get("resume_approved") is True
                    and sha_file(resume) == profile.get("resume_sha256"))
    files = {"cover_letter": directory / "cover-letter.pdf"}
    if valid_resume:
        files["resume"] = resume
    packet = digest({"job": {k: v for k, v in job.items() if k not in {"status", "reason", "score"}},
                     "profile": profile, "answers": answers, "assessment": assessment,
                     "files": {name: sha_file(path) for name, path in files.items()},
                     "form": settings.section("forms").get(job["platform"], {})})
    return packet, directory, files
