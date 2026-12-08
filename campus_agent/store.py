import hashlib
import json
import sqlite3
from datetime import datetime, timezone

STATES = ("DISCOVERED", "FILTERED", "PREPARED", "NEEDS_REVIEW", "SUBMITTED", "FAILED")


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, directory):
        self.db = sqlite3.connect(directory / "jobs.sqlite3", timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, platform TEXT NOT NULL, number TEXT, url TEXT NOT NULL,
                application_url TEXT NOT NULL, title TEXT NOT NULL, department TEXT, location TEXT,
                hourly_pay TEXT, deadline TEXT, requirements TEXT, description TEXT, raw TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, score INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'DISCOVERED'
                    CHECK(status IN ('DISCOVERED','FILTERED','PREPARED','NEEDS_REVIEW','SUBMITTED','FAILED')),
                reason TEXT NOT NULL DEFAULT '', UNIQUE(platform,number));
            CREATE TABLE IF NOT EXISTS posting_links (
                url TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id));
            CREATE TABLE IF NOT EXISTS profiles (
                id INTEGER PRIMARY KEY CHECK(id=1), content TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS applications (
                job_id TEXT PRIMARY KEY REFERENCES jobs(id), packet TEXT, approval TEXT,
                approval_expires TEXT, click_started TEXT, receipt_id TEXT UNIQUE, receipt_url TEXT,
                submitted_at TEXT, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS answers (
                job_id TEXT NOT NULL REFERENCES jobs(id), question TEXT NOT NULL,
                answer TEXT, verified INTEGER NOT NULL, fact_ids TEXT NOT NULL, PRIMARY KEY(job_id,question));
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, time TEXT NOT NULL, job_id TEXT REFERENCES jobs(id),
                event TEXT NOT NULL, detail TEXT NOT NULL);
        """)
        (directory / "jobs.sqlite3").chmod(0o600)

    def close(self):
        self.db.close()

    def event(self, event, detail="", job_id=None):
        with self.db:
            self.db.execute("INSERT INTO events(time,job_id,event,detail) VALUES (?,?,?,?)",
                            (stamp(), job_id, event, detail))

    def save_profile(self, profile):
        with self.db:
            self.db.execute("""INSERT INTO profiles VALUES (1,?,?)
                ON CONFLICT(id) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at""",
                            (encode(profile), stamp()))

    def ingest(self, row):
        now = stamp()
        fields = ("id", "platform", "number", "url", "application_url", "title", "department",
                  "location", "hourly_pay", "deadline", "requirements", "description")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            ids = {item[0] for item in self.db.execute("""SELECT id FROM jobs WHERE id=? OR
                (platform=? AND number=?) UNION SELECT job_id FROM posting_links WHERE url=?""",
                (row["id"], row["platform"], row.get("number"), row["url"]))}
            if len(ids) > 1:
                full = [identity for identity in ids if not self.job(identity)["partial"]]
                if len(full) != 1 or any(self.app(identity) for identity in ids if identity != full[0]):
                    raise ValueError("Conflicting posting identities need manual review")
                job_id = full[0]
                for alias in ids - {job_id}:
                    self.db.execute("UPDATE posting_links SET job_id=? WHERE job_id=?", (job_id, alias))
                    self.db.execute("UPDATE events SET job_id=? WHERE job_id=?", (job_id, alias))
                    self.db.execute("DELETE FROM jobs WHERE id=?", (alias,))
            else:
                job_id = next(iter(ids), row["id"])
            old = self.job(job_id)
            if old and not old.get("partial") and (row.get("partial") or
                    (old["platform"] == "rocs" and old["url"].startswith("https://jobs.campus.example/")
                     and not row["url"].startswith("https://jobs.campus.example/"))):
                self.db.execute("UPDATE jobs SET last_seen=? WHERE id=?", (now, job_id))
            else:
                row = dict(row, id=job_id)
                if old and not row["number"]:
                    row["number"] = old["number"]
                self.db.execute("""INSERT INTO jobs
                    (id,platform,number,url,application_url,title,department,location,hourly_pay,deadline,
                     requirements,description,raw,first_seen,last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET number=COALESCE(excluded.number,jobs.number),
                    url=excluded.url,application_url=excluded.application_url,title=excluded.title,
                    department=excluded.department,location=excluded.location,hourly_pay=excluded.hourly_pay,
                    deadline=excluded.deadline,requirements=excluded.requirements,description=excluded.description,
                    raw=excluded.raw,last_seen=excluded.last_seen""",
                    (*[row.get(field) for field in fields], encode(row), now, now))
            self.db.execute("INSERT OR IGNORE INTO posting_links VALUES (?,?)", (row["url"], job_id))
        return job_id

    def job(self, job_id):
        row = self.db.execute("SELECT raw,status,reason,score FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(json.loads(row["raw"]), status=row["status"], reason=row["reason"], score=row["score"]) if row else None

    def jobs(self):
        return [self.job(row[0]) for row in self.db.execute("SELECT id FROM jobs ORDER BY score DESC, last_seen DESC")]

    def app(self, job_id):
        row = self.db.execute("SELECT * FROM applications WHERE job_id=?", (job_id,)).fetchone()
        return dict(row) if row else {}

    def set_status(self, job_id, status, reason, score):
        if status == "SUBMITTED" or status not in STATES:
            raise ValueError("Invalid transition")
        with self.db:
            previous = self.db.execute("SELECT status,reason FROM jobs WHERE id=?", (job_id,)).fetchone()
            if previous["status"] == "SUBMITTED":
                return
            self.db.execute("UPDATE jobs SET status=?, reason=?, score=? WHERE id=?",
                            (status, reason, score, job_id))
            if (previous["status"], previous["reason"]) != (status, reason):
                self.db.execute("INSERT INTO events(time,job_id,event,detail) VALUES (?,?,?,?)",
                                (stamp(), job_id, status, reason))

    def packet(self, job_id, packet, answers):
        with self.db:
            self.db.execute("""INSERT INTO applications(job_id,packet,updated_at) VALUES (?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET packet=excluded.packet, updated_at=excluded.updated_at""",
                            (job_id, packet, stamp()))
            self.db.execute("DELETE FROM answers WHERE job_id=?", (job_id,))
            self.db.executemany("INSERT INTO answers VALUES (?,?,?,?,?)",
                [(job_id, row["question"], row["answer"], int(row["verified"]), encode(row["fact_ids"]))
                 for row in answers])

    def approve(self, job_id, packet, expires):
        with self.db:
            result = self.db.execute("""UPDATE applications SET approval=?,approval_expires=?,updated_at=?
                WHERE job_id=? AND packet=? AND click_started IS NULL AND receipt_id IS NULL""",
                                     (packet, expires, stamp(), job_id, packet))
            if result.rowcount != 1:
                raise ValueError("Packet changed or an application was already attempted")

    def reserve(self, job_id, packet):
        now = stamp()
        with self.db:
            result = self.db.execute("""UPDATE applications SET click_started=?,updated_at=?
              WHERE job_id=? AND packet=? AND approval=? AND approval_expires>=?
                AND click_started IS NULL AND receipt_id IS NULL""", (now, now, job_id, packet, packet, now))
            if result.rowcount != 1:
                raise ValueError("No current approval or an application was already attempted")

    def record_receipt(self, job_id, receipt_id, receipt_url):
        if not receipt_id or not receipt_url:
            raise ValueError("Receipt evidence required")
        now = stamp()
        with self.db:
            result = self.db.execute("""UPDATE applications SET receipt_id=?,receipt_url=?,submitted_at=?,updated_at=?
              WHERE job_id=? AND click_started IS NOT NULL AND receipt_id IS NULL""",
                (receipt_id, receipt_url, now, now, job_id))
            if result.rowcount != 1:
                raise ValueError("No reserved application or receipt already recorded")
            self.db.execute("UPDATE jobs SET status='SUBMITTED',reason='Verified platform receipt' WHERE id=?", (job_id,))
            self.db.execute("INSERT INTO events(time,job_id,event,detail) VALUES (?,?,?,?)",
                            (now, job_id, "SUBMITTED", "Verified platform receipt"))
