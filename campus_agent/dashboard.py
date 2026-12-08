from html import escape
from pathlib import Path

from .settings import private_write, public_url
from .store import STATES

CSS = """
:root{color-scheme:light;--ink:#182332;--muted:#535d6d;--red:#a81836;--line:#dce1e8}
*{box-sizing:border-box}
body{font:15px system-ui,sans-serif;background:#f4f6f9;color:var(--ink);margin:0}
main{max-width:1180px;margin:0 auto;padding:48px 26px}
h1{font-size:clamp(26px,4vw,42px);letter-spacing:-.04em;margin:0 0 12px}
h2{font-size:20px;margin:30px 0 12px} p{margin:0 0 12px;color:var(--muted)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:12px;margin:24px 0}
.card,.box{background:white;border:1px solid var(--line);border-radius:12px}
.card{padding:14px}.card strong{display:block;font-size:28px}
.card span,.meta{color:var(--muted);font-size:13px}.box{overflow:auto}
table{width:100%;border-collapse:collapse;text-align:left;min-width:760px}
th,td{padding:14px;vertical-align:top;border-bottom:1px solid var(--line)}
th{font-size:13px;background:#fafbfd}.title{font-weight:650}.badge{white-space:nowrap;color:var(--red)}
a{color:#951532} a:focus-visible{outline:2px solid #951532}
tbody tr:last-child td{border-bottom:0}
"""


def dashboard(settings, jobs, events, packets):
    counts = {status: sum(job["status"] == status for job in jobs) for status in STATES}
    cards = "".join(f'<div class="card"><strong>{n}</strong><span>{escape(s)}</span></div>'
                    for s, n in counts.items())
    rows = []
    for job in jobs:
        title = escape(job["title"])
        url = public_url(job["url"])
        apply_url = public_url(job["application_url"])
        title = (f'<a rel="noreferrer" href="{escape(url, quote=True)}">{title}</a>' if url else title)
        reason = escape(job["reason"])
        path = packets.get(job["id"])
        material = (f'<br><a rel="noreferrer" href="{escape(apply_url, quote=True)}">Official application</a>'
                    if apply_url and apply_url != url else "")
        if path and (path / "cover-letter.pdf").is_file():
            letter = escape((path / "cover-letter.pdf").relative_to(settings.state).as_posix(), quote=True)
            questions = escape((path / "answers.json").relative_to(settings.state).as_posix(), quote=True)
            material += f'<br><a href="{letter}">Cover letter</a> · <a href="{questions}">Questions</a>'
            if (path / "review.txt").is_file():
                review = escape((path / "review.txt").relative_to(settings.state).as_posix(), quote=True)
                material += f' · <a href="{review}">Review notes</a>'
        details = " · ".join(escape(str(v)) for v in [job["number"] or job["id"], job["department"], job["location"]] if v)
        pay = escape(job["hourly_pay"] or "—")
        deadline = escape(job["deadline"] or "—")
        rows.append(f'<tr><td><span class="title">{title}</span><div class="meta">{details}</div>{material}</td>'
                    f'<td>{pay}<br>{deadline}</td><td>{job["score"]}</td>'
                    f'<td><strong class="badge">{escape(job["status"])}</strong><br>{reason}</td></tr>')
    items = "".join(f'<tr><td>{escape(row["time"])}</td><td>{escape(row["event"])}</td>'
                    f'<td>{escape(row["detail"])}</td></tr>' for row in events)
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Example University Campus Jobs</title><style>{CSS}</style>
<main><h1>Example University Campus Jobs</h1><p>New Brunswick and Piscataway · Application tracker</p>
<section class="cards" aria-label="Application statuses">{cards}</section>
<h2>Postings</h2><div class="box"><table><thead><tr><th>Position</th><th>Hourly pay / deadline</th>
<th>Match</th><th>Status</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="4">No postings imported yet.</td></tr>'}</tbody></table></div>
<h2>Recent activity</h2><div class="box"><table><thead><tr><th>Time (UTC)</th><th>Event</th><th>Details</th></tr></thead>
<tbody>{items or '<tr><td colspan="3">No activity yet.</td></tr>'}</tbody></table></div></main></html>"""
    path = settings.state / "index.html"
    private_write(path, html)
    return path
