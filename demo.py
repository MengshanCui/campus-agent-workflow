"""Prepare two fictional postings locally; no browser, mailbox, or network calls."""
from datetime import date
import argparse
import json
from pathlib import Path
from unittest.mock import patch

from campus_agent.cli import process, refresh
from campus_agent.materials import pdf_bytes, sha_file
from campus_agent.settings import Settings
from campus_agent.sources import make_job
from campus_agent.store import Store

ROOT = Path(__file__).resolve().parent


def run(output):
    output.mkdir(parents=True, exist_ok=True)
    config = output / 'config.toml'
    config.write_text('state_dir="state"\nprofile="profile.json"\n[llm]\nenabled=false\n[apply]\nenabled=false\n')
    profile = json.loads((ROOT / 'examples/profile.example.json').read_text())
    profile['confirmed'] = True
    profile['eligibility'].update(weekly_other_campus_hours=0, hours_as_of=str(date.today()))
    resume = output / 'synthetic-resume.pdf'
    resume.write_bytes(pdf_bytes('Taylor Example\nFictional applicant. All facts and identity are synthetic.'))
    profile.update(resume_file=str(resume.resolve()), resume_approved=True, resume_sha256=sha_file(resume))
    (output / 'profile.json').write_text(json.dumps(profile, indent=2))
    settings = Settings(config)
    store = Store(settings.state)
    try:
        postings = json.loads((ROOT / 'examples/synthetic-postings.json').read_text())
        for _ in range(2):
            for posting in postings:
                store.ingest(make_job(posting))
        with patch('socket.socket', side_effect=AssertionError('Demo must remain offline')):
            for job in store.jobs():
                process(settings, store, job, profile, 'prepare')
        dashboard = refresh(settings, store)
        result = {'synthetic': True, 'postings': len(store.jobs()),
                  'duplicate_imports_added': 0,
                  'statuses': {job['number']: job['status'] for job in store.jobs()},
                  'submitted': sum(job['status'] == 'SUBMITTED' for job in store.jobs()),
                  'pdf_packets': len(list(settings.state.glob('packets/*/cover-letter.pdf'))),
                  'network_calls_allowed': False}
        assert result['postings'] == 2 and result['submitted'] == 0
        assert result['statuses'] == {'SYN-001': 'NEEDS_REVIEW', 'SYN-002': 'FILTERED'}
        (output / 'summary.json').write_text(json.dumps(result, indent=2) + '\n')
        return result
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'demo-output')
    print(json.dumps(run(parser.parse_args().output.resolve()), indent=2))


if __name__ == '__main__':
    main()
