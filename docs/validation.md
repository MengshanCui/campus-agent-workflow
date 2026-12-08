# Verification record — 2026-12-08

- `python -m unittest discover -s tests -v`: 21 discovered, 17 passed, 4 optional browser tests skipped by explicit opt-in gate.
- `python demo.py`: completed and asserted the synthetic two-posting workflow.
- Actual result: two deduplicated jobs, `SYN-001=NEEDS_REVIEW`, `SYN-002=FILTERED`, one generated PDF packet, zero submissions.
- `demo.py` blocked socket creation during preparation; unit-test source/model/browser calls were mocked. No collection, message, or application was sent.
- Browser integration, real mailbox authorization, live local-model output, real portal compatibility, and scheduler installation were not validated.
- Runtime demo output was removed after copying only the synthetic summary to `demo-result.json`.
