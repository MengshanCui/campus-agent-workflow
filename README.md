# Campus Agent Workflow

An offline-first job-preparation prototype with evidence-bound materials, explicit review states, and packet-scoped approval safeguards. This public edition uses **fictional identities and postings only**. All portal examples use reserved `.example` / `.invalid` addresses.

![Implemented preparation and review flow](docs/architecture.png)

## What is implemented

- Structured posting import and canonical cross-link deduplication in SQLite.
- Rule-based eligibility/review checks and deterministic ranking.
- Approved fact IDs as the only applicant evidence available to material generation; optional local Ollama selection with schema/ID validation and rule fallback.
- PDF/TXT letter drafts, unanswered-question queues, a local HTML dashboard, and tracked workflow states.
- Packet hashes, expiring approvals, one-time submission reservations, and receipt validation.
- Optional browser adapters with isolated form-field and receipt fixtures; browser tests require explicit opt-in.

This is workflow engineering, not a trained ranking model. It does not claim successful applications, autonomous access to protected job boards, or a deployed scheduler.

## Offline demonstration

Python 3.11+; the default demo and unit tests use only the standard library.

```bash
python -m unittest discover -s tests -v
python demo.py
```

The demo imports the same two fictional postings twice, prepares a synthetic applicant's packet, writes a local dashboard, and asserts that no application is submitted. It blocks socket creation during preparation. Generated files stay under ignored `demo-output/`; remove that directory to start fresh.

- `SYN-001`: office role held in `NEEDS_REVIEW` for unanswered questions and unverified platform permission.
- `SYN-002`: specialized laboratory role `FILTERED` by the illustrative role policy.
- One generated letter PDF; two deduplicated jobs; **zero submissions**.

The executed result is preserved in [docs/demo-result.json](docs/demo-result.json). It contains no real applicant or employer record.

For the package CLI:

```bash
python -m campus_agent import examples/synthetic-postings.json
python -m campus_agent run --mode prepare --offline
python -m campus_agent dashboard
```

The bundled `config.toml` disables all retrieval, mailbox, local-model, browser submission, and scheduled execution by default. Profile and state directories are local runtime artifacts, not repository inputs.

## Approval and browser boundaries

Prepare can create a draft while leaving a job in review. It cannot certify an applicant's declarations. Cached answers never bypass sensitive-question review. An Apply attempt needs compatible form mapping, separate platform permission, a current approval bound to the exact packet, an explicit run flag, and a verified matching receipt. Uncertain submissions keep their reservation and are not retried automatically.

The public source retains adapter interfaces, but all configured hosts are reserved synthetic addresses. It is **not a working connector to any real university or mailbox**. Real-site adaptation would require its own integration, permission, and validation work. The source's illustrative region, role, and 20-hour checks are demo policy choices, not a general eligibility system.

To run the optional intercepted browser fixtures on a machine with Chrome and Playwright:

```bash
python -m pip install -r requirements-browser.txt
RUN_BROWSER_TESTS=1 python -m unittest discover -s tests -p test_browser.py -v
```

These fixtures fulfill/abort every browser request locally. They do not interact with a real employer. Optional resume import and Gmail adapter dependencies are listed separately in `requirements-optional.txt`; they are not needed or enabled for the offline demo.

## Verification and remaining work

On 2026-12-08, **17 standard-library unit tests passed**; **4 optional browser tests were not executed**. The offline demonstration completed with two deduplicated jobs, one generated PDF packet, and zero submissions. See [docs/validation.md](docs/validation.md).

The tests cover canonical deduplication, incomplete postings, date/hour review, fact whitelists, invalid LLM output, mail-link parsing with fixtures, parser boundaries, draft behavior, packet changes, expired approvals, duplicate reservations, and receipt uniqueness. They do not establish current real-site compatibility. No live Ollama or Gmail integration, actual application submission, or scheduler installation was performed for this export.

## Layout and public-data boundary

- `campus_agent/`: workflow implementation.
- `examples/`: newly authored synthetic profile/postings.
- `tests/`: synthetic unit and opt-in browser fixtures.
- `demo.py`: no-network end-to-end preparation demonstration.
- `docs/`: actual verification counters and implementation flow.

Do not commit personal profiles, resumes, mail, OAuth files, databases, generated applications, or run state. `.gitignore` excludes those runtime locations and common secret formats. See [SOURCE_NOTICE.md](SOURCE_NOTICE.md) for provenance.
