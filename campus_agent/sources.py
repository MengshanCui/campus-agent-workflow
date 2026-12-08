import base64
import json
import re
import time
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

from .settings import HANDSHAKE, POSTING, handshake, job_identity, normalized, private_write, public_url

USER_AGENT = "Example UniversityCampusJobAgent/1.0"
OIT_URL = "https://it.campus.example/student-consultant-jobs/student-consultant-jobs-at-example_campus-new-brunswick/"
OIT_NEWS = "https://it.campus.example/tag/computer-labs/"
MAX_BYTES = 2_000_000


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.links, self.lines, self.anchor = [], [""], None
        self.hidden = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag == "a":
            self.anchor = [dict(attrs).get("href", ""), ""]
        if tag in {"tr", "br", "h1", "h2", "h3", "h4", "ol", "ul", "li", "p", "div", "section"}:
            self.lines.append("")
        if tag in {"td", "th"} and normalized(self.lines[-1]):
            self.lines[-1] += " | "

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self.hidden = max(0, self.hidden - 1)
        if self.hidden:
            return
        if tag == "a" and self.anchor:
            self.links.append((self.anchor[0], normalized(self.anchor[1])))
            self.anchor = None
        if tag in {"tr", "h1", "h2", "h3", "h4", "li", "p", "div", "section"}:
            self.lines.append("")

    def handle_data(self, data):
        if not self.hidden:
            if self.anchor:
                self.anchor[1] += data
            data = normalized(data)
            if data:
                self.lines[-1] += " " + data

    def plain(self):
        return "\n".join(line.strip() for line in self.lines if line.strip())


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PublicReader:
    def __init__(self):
        self.opener = build_opener(NoRedirect)
        self.robots = {}
        self.last_request = {}

    def request(self, url, minimum_delay=1):
        host = urlsplit(url).hostname
        wait = minimum_delay - (time.monotonic() - self.last_request.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        self.last_request[host] = time.monotonic()
        with self.opener.open(Request(url, headers={"User-Agent": USER_AGENT}), timeout=15) as response:
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Public response exceeds the byte limit")
            return data.decode("utf-8", "replace")

    def get(self, url, host):
        parts = urlsplit(url)
        if not public_url(url) or parts.hostname != host or handshake(host):
            raise ValueError("Unapproved public host")
        if host not in self.robots:
            robots_url = "https://" + host + "/robots.txt"
            parser = RobotFileParser(robots_url)
            body = self.request(robots_url)
            if not re.search(r"(?im)^\s*user-agent\s*:", body):
                raise PermissionError("Could not verify robots rules")
            parser.parse(body.splitlines())
            self.robots[host] = parser
        rules = self.robots[host]
        if not rules.can_fetch(USER_AGENT, url):
            raise PermissionError("Robots rules disallow this URL")
        rate = rules.request_rate(USER_AGENT)
        gap = rate.seconds / rate.requests if rate and rate.requests > 0 else 0
        return self.request(url, max(1, rules.crawl_delay(USER_AGENT) or 0, gap))


def date_value(value):
    for pattern in ("%Y-%m-%d", "%m/%d/%Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value.strip(), pattern).date().isoformat()
        except ValueError:
            continue
    return None


def hours_value(value):
    clean = value.lower().replace("–", "-").replace("—", "-")
    if re.search(r"\b(?:at least|minimum|min\.|or more|more than|plus|over)\b|\+\s*hours", clean):
        return None, None
    match = re.fullmatch(r"(up to\s+)?(\d+(?:\.\d+)?)(?:\s*(?:-|to)\s*(\d+(?:\.\d+)?))?"
                         r"\s*(?:(?:hours?|hrs?\.?)\s*)?(?:a week|per week|/week|weekly)?", clean.strip())
    if not match:
        match = re.search(r"\b(up to\s+)?(\d+(?:\.\d+)?)(?:\s*(?:-|to)\s*(\d+(?:\.\d+)?))?"
                          r"\s*(?:hours?|hrs?\.?)\s*(?:a week|per week|/week|weekly)\b", clean)
    if not match:
        return None, None
    return (0 if match[1] else float(match[2])), float(match[3] or match[2])


def make_job(data):
    url = public_url(data["url"])
    number = normalized(data.get("number"))
    identity, platform = job_identity(data.get("source", "manual"), url, number)
    title = normalized(data.get("title"))
    if not title:
        raise ValueError("Posting title is required")
    low, high = hours_value(normalized(data.get("hours")))
    questions = []
    for q in data.get("questions", []):
        if normalized(q.get("text")):
            questions.append({"text": normalized(q["text"])[:500], "required": bool(q.get("required", True)),
                              "choices": [normalized(c) for c in q.get("choices", [])]})
    application_url = public_url(data.get("application_url", "")) or url
    destination = urlsplit(application_url)
    linked_rocs = re.fullmatch(r"/postings/(\d+)(?:/pre_apply)?/?", destination.path)
    if destination.hostname == "jobs.campus.example" and linked_rocs and platform != "rocs":
        identity, platform = "rocs:" + linked_rocs[1], "rocs"
    return {
        "id": identity, "platform": platform, "number": number or None, "url": url,
        "application_url": application_url,
        "title": title[:300], "department": normalized(data.get("department"))[:250],
        "location": normalized(data.get("location"))[:200], "description": normalized(data.get("description"))[:14000],
        "requirements": normalized(data.get("requirements"))[:10000],
        "preferred": normalized(data.get("preferred"))[:5000],
        "deadline": date_value(normalized(data.get("deadline"))),
        "hourly_pay": normalized(data.get("hourly_pay"))[:180],
        "hours_min": low, "hours_max": high, "part_time": data.get("part_time"),
        "on_campus": data.get("on_campus"), "open": data.get("open"),
        "questions": questions, "documents": [normalized(d) for d in data.get("documents", [])],
        "partial": bool(data.get("partial")), "source_type": normalized(data.get("source_type", "manual")),
    }


ROCS_LABELS = {
    "recruitment/posting title", "posting number", "department", "department name", "posting summary",
    "flsa", "grade", "salary details", "minimum salary", "mid range salary", "maximum salary",
    "offer information", "benefits", "position status", "working hours", "standard hours",
    "daily work shift", "work arrangement", "union description", "payroll designation", "seniority unit",
    "terms of appointment", "position pension eligibility", "qualifications", "minimum education and experience",
    "certifications/licenses", "required knowledge, skills, and abilities", "preferred qualifications",
    "equipment utilized", "physical demands and work environment", "special conditions", "posting details",
    "posting open date", "posting close date", "close date", "closing date", "open until filled",
    "special instructions to applicants", "regional campus", "home location campus", "city", "state",
    "location details", "pre-employment screenings", "supplemental questions", "applicant documents",
    "required documents", "optional documents",
}


def parse_rocs(text, url, links=()):
    sections = {}
    label = None
    for line in text.splitlines():
        line = normalized(line)
        if not line:
            continue
        left, _, right = line.partition("|")
        name = left.casefold().strip().rstrip(":")
        if name in ROCS_LABELS:
            label = name
            sections[label] = [right.strip()]
        elif label:
            sections[label].append(line)
    def value(*names):
        return next((normalized(" ".join(sections[name])) for name in names
                     if name in sections and normalized(" ".join(sections[name]))), "")
    if not value("posting number") or not value("recruitment/posting title"):
        raise ValueError("ROCS detail page is closed, unavailable or has changed")
    location = " / ".join(dict.fromkeys(filter(None, [value("city"), value("home location campus")])))
    salary = normalized(next(iter(sections.get("salary details", [])), ""))
    salary = salary if re.search(r"/\s*h(?:ou)?r|per hour|hourly", salary, re.I) else ""
    arrangements = value("work arrangement").lower()
    city_match = bool(re.search(r"\b(?:new brunswick|piscataway|busch|college avenue|livingston|cook|douglass)\b", location, re.I))
    questions = []
    for line in sections.get("supplemental questions", []):
        item = re.match(r"^(?:\d+[.)]\s*)?(\*)?\s*(.+?\??)$", line)
        if item and (line.endswith("?") or line.startswith("*") or re.match(r"^\d+[.)]", line)):
            questions.append({"text": item[2], "required": bool(item[1]) or "*" in line})
        elif questions and line.lstrip("-* ").casefold() in {"yes", "no"}:
            questions[-1].setdefault("choices", []).append(line.lstrip("-* "))
    docs = [re.sub(r"^\s*\d+[.)]\s*|^\s*[-*]\s*", "", doc).strip()
            for doc in sections.get("required documents", []) if doc.strip()]
    # Verify only links clearly labeled by the portal, and retain the detail page otherwise.
    apply_url = next((joined for href, name in links if name.casefold() == "apply for this job"
                      and (joined := public_url(urljoin(url, href)))
                      and urlsplit(joined).hostname == "jobs.campus.example"), url)
    return make_job({
        "source": "rocs", "source_type": "rocs_public", "url": url, "application_url": apply_url,
        "number": sections["posting number"][0].strip(), "title": value("recruitment/posting title"),
        "department": value("department", "department name"), "location": location,
        "description": value("posting summary"),
        "requirements": " ".join(filter(None, [value("minimum education and experience"),
                                             value("certifications/licenses"),
                                             value("required knowledge, skills, and abilities")])),
        "preferred": value("preferred qualifications"),
        "hourly_pay": salary, "deadline": value("posting close date", "close date", "closing date"),
        "hours": value("working hours"), "part_time": ("part time" in value("position status").lower()) if value("position status") else None,
        "on_campus": False if "fully remote" in arrangements else (True if city_match and "on-site" in arrangements else None),
        "open": True if apply_url != url else None, "questions": questions, "documents": docs,
    })


def rocs_feed(reader, options, limit):
    if not options.get("policy_evidence", "").strip():
        raise PermissionError("ROCS public access policy has not been verified")
    seen = set()
    for search_url in options.get("search_urls", []):
        if urlsplit(search_url).path not in {"/postings/search", "/postings/search.When"}:
            raise ValueError("Use the public ROCS search path")
        html = Links(reader.get(search_url, "jobs.campus.example"))
        for href, name in html.links:
            url = public_url(urljoin(search_url, href))
            parts = urlsplit(url)
            if (parts.hostname != "jobs.campus.example" or not POSTING.fullmatch(parts.path)
                    or url in seen or not re.search(r"assistant|help desk|data entry|front desk|consultant|reception", name, re.I)):
                continue
            if len(seen) >= limit:
                return
            seen.add(url)
            detail = Links(reader.get(url, "jobs.campus.example"))
            yield parse_rocs(detail.plain(), url, detail.links)


def oit_feed(reader):
    # The department FAQ is evergreen. Official dated hiring announcements supply closing dates when available.
    page = Links(reader.get(OIT_URL, "it.campus.example"))
    if "student consultant jobs" not in page.plain().lower():
        raise ValueError("OIT department page changed")
    news = Links(reader.get(OIT_NEWS, "it.campus.example"))
    seen = set()
    now = datetime.now(ZoneInfo("America/New_York")).date()
    for href, title in news.links:
        link = public_url(urljoin(OIT_NEWS, href))
        if urlsplit(link).hostname != "it.campus.example" or not re.search(
                r"(?:apply|hiring).{0,70}student.{0,20}consultant", title, re.I):
            continue
        match = re.match(r"/(\d{4})/(\d{2})/(\d{2})/", urlsplit(link).path)
        if not match or link in seen:
            continue
        seen.add(link)
        announced = date(*map(int, match.groups()))
        if (now - announced).days > 100:
            continue
        article = Links(reader.get(link, "it.campus.example"))
        content = article.plain()
        if "new brunswick" not in content.lower():
            continue
        closing = re.search(r"(?:deadline|applications? (?:close|due)|apply by)\s*(?:is|on|:)?\s*"
                            r"(?:[A-Za-z]+,\s*)?([A-Za-z]+ \d{1,2})(?:,\s*(\d{4}))?", content, re.I)
        deadline = date_value(closing[1] + ", " + (closing[2] or match[1])) if closing else None
        yield make_job({"source": "oit", "source_type": "oit_public", "url": link,
                        "title": "Student IT Consultant", "department": "Example University Office of Information Technology",
                        "location": "New Brunswick",
                        "description": "Staff the campus computer labs and IT Help Desk and troubleshoot computing issues.",
                        "requirements": "Current Example University–New Brunswick students. All majors welcome.",
                        "deadline": deadline, "on_campus": True, "part_time": True,
                        "open": date.fromisoformat(deadline) >= now if deadline else None})
        if len(seen) >= 5:
            break


def alert_jobs(raw):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    sender = parseaddr(str(message["From"] or ""))[1].rpartition("@")[2].lower()
    if not handshake(sender):
        return
    body = message.get_body(preferencelist=("html", "plain"))
    if not body:
        return
    content = body.get_content()
    links = Links(content).links if body.get_content_type() == "text/html" else []
    links.extend((url, "") for url in re.findall(r"https://[^\s<>\x22]+", content))
    seen, candidates = set(), []
    for candidate, title in links:
        url = public_url(candidate.rstrip(").,"))
        parts = urlsplit(url)
        if not handshake(parts.hostname) or not HANDSHAKE.fullmatch(parts.path) or url in seen:
            continue
        seen.add(url)
        candidates.append((url, title))
    for url, title in candidates:
        yield make_job({"source": "handshake", "source_type": "handshake_alert", "url": url,
                        "title": title or "Handshake job " + url.split("/")[-1], "partial": True})


def gmail_credentials(settings, authorize=False):
    from google.auth.transport.requests import Request as RefreshRequest
    from google.oauth2.credentials import Credentials

    options = settings.section("gmail")
    token = settings.path(options.get("token", "private/gmail-token.json"))
    scopes = ["https://www.googleapis.com/auth/gmail.readonly"]
    if authorize:
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(
            str(settings.path(options.get("client", "private/gmail-client.json"))), scopes)
        credentials = flow.run_local_server(host="127.0.0.1", port=0, authorization_prompt_message="")
    else:
        if not token.is_file():
            raise PermissionError("Gmail OAuth token is missing")
        credentials = Credentials.from_authorized_user_file(str(token), scopes)
        if credentials.valid:
            return credentials
        credentials.refresh(RefreshRequest())
    private_write(token, credentials.to_json())
    return credentials


def gmail_feed(settings):
    token = gmail_credentials(settings).token
    options = settings.section("gmail")
    root = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    def get(url):
        with urlopen(Request(url, headers={"Authorization": "Bearer " + token}), timeout=20) as response:
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Gmail message exceeds the byte limit")
        return json.loads(raw)
    query = {"q": options["query"], "maxResults": min(100, int(options.get("max_messages", 30)))}
    items = get(root + "?" + urlencode(query)).get("messages", [])
    for item in items:
        if not re.fullmatch(r"[a-f0-9]+", item["id"]):
            continue
        body = get(root + "/" + item["id"] + "?format=raw")["raw"]
        yield from alert_jobs(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
