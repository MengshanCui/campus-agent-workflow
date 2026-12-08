import json
import os
import re
import tomllib
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
POSTING = re.compile(r"/postings/(\d+)/?$")
HANDSHAKE = re.compile(r"/(?:jobs|stu/jobs)/(\d+)/?$")
CONTACT_FIELDS = {"first_name", "last_name", "email", "phone", "school", "degree",
                  "major", "minor", "graduation", "employer", "job_title", "start_date", "end_date"}


def today():
    return datetime.now(NY).date()


def normalized(value):
    return " ".join(str(value or "").split())


def key(value):
    return normalized(value).casefold().rstrip(":* ")


def public_url(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.port not in {None, 443} or not re.fullmatch(r"[a-zA-Z0-9.-]+", parts.hostname)):
            return ""
    except (ValueError, TypeError):
        return ""
    return urlunsplit(("https", parts.hostname, parts.path.rstrip("/") or "/", "", ""))


def handshake(host):
    return host == "handshake.example" or bool(host and host.endswith(".handshake.example"))


def job_identity(source, url, number=""):
    parts = urlsplit(url)
    if parts.hostname == "jobs.campus.example" and (match := POSTING.fullmatch(parts.path)):
        return "rocs:" + match[1], "rocs"
    if handshake(parts.hostname) and (match := HANDSHAKE.fullmatch(parts.path)):
        return "handshake:" + match[1], "handshake"
    if source == "oit" and parts.hostname == "it.campus.example":
        article = re.match(r"/(\d{4})/(\d{2})/(\d{2})/([a-z0-9-]+)$", parts.path)
        if article:
            return "oit:" + "-".join(article.groups()), "oit"
    if source == "manual" and number and url:
        return "manual:" + parts.hostname + ":" + number.casefold(), "manual"
    raise ValueError("Unsupported posting link or missing posting number")


def private_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name("." + path.name + "." + str(os.getpid()))
    try:
        with temporary.open("xb" if isinstance(data, bytes) else "x",
                            encoding=None if isinstance(data, bytes) else "utf-8") as handle:
            handle.write(data)
        temporary.chmod(0o600)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class Settings:
    def __init__(self, filename):
        self.filename = Path(filename).expanduser().resolve()
        self.root = self.filename.parent
        with self.filename.open("rb") as stream:
            self.data = tomllib.load(stream)
        self.state = self.path(self.data.get("state_dir", "state"))
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state.chmod(0o700)

    def path(self, value):
        return (self.root / Path(value).expanduser()).resolve()

    def section(self, name):
        return self.data.get(name, {})

    def profile(self):
        path = self.path(self.data.get("profile", "private/profile.json"))
        return json.loads(path.read_text()) if path.is_file() else {
            "facts": [], "confirmed": False, "fields": {}, "eligibility": {}
        }
