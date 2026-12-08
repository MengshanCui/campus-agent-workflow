# CampusApply — Campus Job Application Assistant

**Turn campus job listings into a ranked shortlist, tailored draft materials, and a clear review queue.**

CampusApply is a local Python assistant for the repetitive parts of a campus job search: consolidating postings, checking role requirements, matching relevant experience, preparing application packets, and tracking what still needs attention. It combines a SQLite workflow with rule-based screening and an optional local language model.

This public edition demonstrates the workflow with fictional applicants and postings. It includes the application-preparation engine and form-adapter interfaces; it is not a ready-to-use connection to a real university job board.

## The problem

Applying for campus jobs involves more than finding a promising title. The same posting may appear through several links, requirements may be incomplete, each application asks different questions, and draft materials need to stay consistent with the applicant's actual experience.

CampusApply brings those steps into one local workflow. Every job keeps its source information and status, every generated packet records the facts it used, and missing answers remain visible for review.

## What it does

| Step | Implemented behavior |
| --- | --- |
| Collect the working list | Import structured postings and deduplicate canonical job identities and cross-links in SQLite. |
| Screen opportunities | Apply role priorities and checks for location, part-time status, deadlines, stated qualifications, and configured work-hour constraints. Uncertain information becomes a review item. |
| Select relevant experience | Match job text against approved profile facts. Optionally ask a local Ollama model to select from those fact IDs. |
| Prepare the packet | Assemble a tailored cover letter in TXT/PDF, draft supported answers, and record the evidence used. |
| Track next actions | Generate a local HTML dashboard with job states, packet details, unanswered questions, and workflow events. |
| Support controlled form work | Retain field-mapping and submission interfaces with packet-specific approval and receipt checks for separately configured integrations. |

![Posting import, preparation, and review workflow](docs/architecture.png)

## A design choice: verified experience stays in control

The optional language model has a bounded job: choose up to two existing, approved fact IDs and a permitted application focus. Its JSON output is checked against the approved facts and schema; invalid output falls back to deterministic rules.

The cover letter is assembled from those selected facts and templates. This makes the relationship between a job, a claim, and its source inspectable. Resume text can be imported as candidate evidence, but extracted lines are not automatically treated as verified experience.

Application questions have a separate review state. Personal declarations and unresolved answers do not become confirmed just because a draft packet was generated.

## Try the offline demo

Requires **Python 3.11+**. The default demo and unit tests need only the standard library.

From the repository root:

```bash
python demo.py
python -m unittest discover -s tests -v
```

The demo imports the same two fictional postings twice, prepares materials for a synthetic applicant, and writes its results under `demo-output/`. Preparation blocks socket creation, so the example remains local.

### What the recorded demo produced

| Output | Result |
| --- | --- |
| Unique postings after repeated imports | 2 |
| Office-role application | 1 draft PDF packet; status `NEEDS_REVIEW` |
| Specialized laboratory role | `FILTERED` by the illustrative role policy |
| Submitted applications | 0 |

The review status is part of the demonstration: unanswered questions and unverified portal permission remain visible instead of being silently resolved. See [the recorded output](docs/demo-result.json) and [validation notes](docs/validation.md).

The package CLI also supports importing and preparing the bundled examples:

```bash
python -m campus_agent import examples/synthetic-postings.json
python -m campus_agent run --mode prepare --offline
python -m campus_agent dashboard
```

The included configuration disables remote retrieval, mailbox access, the local model, and application submission. The dedicated `demo.py` sets up a complete fictional profile and resume for its demonstration; the import commands alone do not make the example profile ready for submission.

## Workflow state and submission handling

SQLite tracks `DISCOVERED`, `FILTERED`, `PREPARED`, `NEEDS_REVIEW`, `SUBMITTED`, and `FAILED` states. Preparing a draft can leave a job in `NEEDS_REVIEW`; creating a file is not equivalent to completing an application.

The form path binds approval to a hash of the current packet, uses expiring approvals and a one-time submission reservation, and requires a matching receipt before recording `SUBMITTED`. If a click may have happened but its outcome is uncertain, the reservation remains for review instead of triggering an automatic retry.

These mechanisms are implemented in the source. A real portal still needs its own permitted integration, field mapping, and validation; the public configuration uses reserved `.example` and `.invalid` hosts.

## What has been verified

The repository records **17 passing standard-library tests** and **4 optional browser tests skipped** on December 8, 2026. The checks cover deduplication, incomplete postings, screening/review logic, approved facts, invalid model output, packet changes, approval expiry, submission reservations, and receipt uniqueness.

Optional intercepted browser fixtures can be run on a machine with Chrome and Playwright:

```bash
python -m pip install -r requirements-browser.txt
RUN_BROWSER_TESTS=1 python -m unittest discover -s tests -p test_browser.py -v
```

Those fixtures intercept browser traffic locally. Live Ollama output, mailbox authorization, actual job-board compatibility, application submission, and scheduler installation were not validated for this public release. The source includes adapter and macOS scheduling helpers, but the recorded result is an offline preparation workflow.

## Explore the code

- [`sources.py`](campus_agent/sources.py): posting normalization, parsers, and source-adapter interfaces.
- [`match.py`](campus_agent/match.py): screening, fact selection, and application-question handling.
- [`materials.py`](campus_agent/materials.py): resume candidate extraction, TXT/PDF generation, and packet hashes.
- [`store.py`](campus_agent/store.py): job identities, states, approvals, reservations, and receipts.
- [`forms.py`](campus_agent/forms.py): field mapping and browser form boundaries.
- [`dashboard.py`](campus_agent/dashboard.py) and [`cli.py`](campus_agent/cli.py): local review interface and workflow commands.

The included eligibility rules reflect the original project's specific campus-office/IT use case; they are illustrative policy, not a universal eligibility checker. Personal profiles, resumes, credentials, databases, and generated packets belong in local ignored paths. [SOURCE_NOTICE.md](SOURCE_NOTICE.md) describes the public adaptation and its design references. No repository-wide license has been assigned.
