"""Playwright checks against an intercepted test origin. The fixture never contacts Example University."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from campus_agent.forms import Review, portal
from campus_agent.materials import pdf_bytes

ORIGIN = "https://campus-form.example"
FORM = """<div id="job" data-posting-number="SYN-001"></div>
<form id="apply" method="post" action="/applications" enctype="multipart/form-data">
<label for="name">First name</label><input required name="first" id="name">
<label for="email">Email</label><input required type="email" name="email" id="email">
<label for="school">University</label><input required name="school" id="school">
<label for="employer">Employer</label><input required name="employer" id="employer">
<label for="resume">Resume</label><input required type="file" name="resume" id="resume">
<label for="letter">Cover letter</label><input required type="file" name="letter" id="letter">
<button type="submit">Apply</button></form>"""
SPEC = {
    "posting_selector": "#job", "form_selector": "#apply", "submit_pattern": ORIGIN + "/applications",
    "receipt_path_pattern": r"/receipts/\w+", "receipt_selector": "#receipt",
    "receipt_regex": r"Application received (?P<receipt>[A-Z0-9]+)",
    "controls": {
        "first": {"key": "first_name", "label": "First name", "type": "text"},
        "email": {"key": "email", "label": "Email", "type": "email"},
        "school": {"key": "school", "label": "University", "type": "text"},
        "employer": {"key": "experience.sample.employer", "label": "Employer", "type": "text"},
        "resume": {"key": "resume", "label": "Resume", "type": "file"},
        "letter": {"key": "cover_letter", "label": "Cover letter", "type": "file"},
    },
}
VALUES = {"first_name": "Sample", "email": "test@example.invalid", "school": "Example University",
          "experience.sample.employer": "Example Co."}
JOB = {"application_url": ORIGIN + "/job/SYN-001", "number": "SYN-001"}


@unittest.skipUnless(os.environ.get("RUN_BROWSER_TESTS") == "1" and importlib.util.find_spec("playwright"),
                     "Browser fixture tests require RUN_BROWSER_TESTS=1 and optional Playwright")
class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import Error, sync_playwright
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch(channel="chrome", timeout=12_000)
        except Error as error:
            cls.playwright.stop()
            raise unittest.SkipTest("Chrome cannot launch in this environment") from error

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(service_workers="block")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.files = {name: Path(tmp.name) / f"{name}.pdf" for name in ("resume", "cover_letter")}
        for file in self.files.values():
            file.write_bytes(pdf_bytes("A sample attachment."))
        self.posts = []
        self.reservations = []
        self.content = FORM
        self.receipt_job = JOB["number"]
        self.context.route("**/*", self.fixture)

    def fixture(self, route):
        url = route.request.url
        if url == JOB["application_url"]:
            route.fulfill(status=200, content_type="text/html", body=self.content)
        elif url == ORIGIN + "/applications" and route.request.method == "POST":
            self.posts.append(route.request.post_data_buffer)
            route.fulfill(status=303, headers={"Location": ORIGIN + "/receipts/TEST123"})
        elif url == ORIGIN + "/receipts/TEST123":
            route.fulfill(status=200, content_type="text/html",
                          body=f'<p id="receipt" data-posting-number="{self.receipt_job}">Application received TEST123</p>')
        else:
            route.abort()

    def test_prepare_values_upload_controls_and_no_post(self):
        result = portal(self.page, JOB, SPEC, VALUES, self.files)
        self.assertEqual(4, len(result.fields))
        self.assertEqual("Example University", self.page.locator("#school").input_value())
        self.assertEqual("Example Co.", self.page.locator("#employer").input_value())
        self.assertEqual(["resume.pdf", "cover_letter.pdf"], result.files)
        self.assertEqual([], self.posts)

    def test_required_certification_stops_before_filling(self):
        self.content = FORM.replace("</form>",
            '<label for="cert">I certify this application</label><input required type="checkbox" id="cert" name="cert"></form>')
        with self.assertRaises(Review):
            portal(self.page, JOB, SPEC, VALUES, self.files)
        self.assertEqual("", self.page.locator("#name").input_value())
        self.assertEqual([], self.posts)

    def test_fixture_submit_validates_receipt_and_multipart_files(self):
        result = portal(self.page, JOB, SPEC, VALUES, self.files, True, lambda: self.reservations.append(True))
        self.assertEqual([True], self.reservations)
        self.assertEqual(1, len(self.posts))
        self.assertIn(b"resume.pdf", self.posts[0])
        self.assertIn(b"cover_letter.pdf", self.posts[0])
        self.assertEqual("TEST123", result.receipt_id)

    def test_receipt_for_another_posting_fails(self):
        self.receipt_job = "SYN-999"
        with self.assertRaises(Review):
            portal(self.page, JOB, SPEC, VALUES, self.files, True, lambda: self.reservations.append(True))
        self.assertEqual([True], self.reservations)
