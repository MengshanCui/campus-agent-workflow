import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .match import SENSITIVE
from .settings import CONTACT_FIELDS, handshake, key, public_url

CONTROLS = "input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]), select, textarea"
LOOKS_LIKE_LOGIN = re.compile(r"login|sign[-_ ]?in|authenticate|captcha|duo|sso", re.I)


class Review(Exception):
    pass


@dataclass
class FormResult:
    fields: list = field(default_factory=list)
    files: list = field(default_factory=list)
    receipt_id: str = ""
    receipt_url: str = ""


def origin(url):
    value = urlsplit(url)
    return value.scheme, value.hostname, value.port or (443 if value.scheme == "https" else 80)


def permitted(job, spec, submit=False):
    if (not spec.get("allow_prefill") or not spec.get("policy_evidence", "").strip()
            or not spec.get("form_selector") or not spec.get("posting_selector") or not job["number"]):
        return False
    url = public_url(job["application_url"])
    host = urlsplit(url).hostname
    if not url or handshake(host) or host != spec.get("host"):
        return False
    if not spec.get("url_pattern") or not re.fullmatch(spec["url_pattern"], url):
        return False
    return not submit or bool(spec.get("allow_submit") and spec.get("submission_policy_evidence", "").strip()
                              and spec.get("submit_pattern") and spec.get("receipt_path_pattern")
                              and spec.get("receipt_selector") and spec.get("receipt_regex"))


def plan_fields(controls, spec, values, files):
    mapped = {}
    filled = []
    blocked = []
    for control, metadata in controls:
        name, label, kind = metadata["name"], metadata["label"], metadata["type"]
        selector = spec.get("controls", {}).get(name)
        display = label or name or "Unlabeled control"
        if SENSITIVE.search(display + " " + name) or kind in {"password", "hidden"}:
            blocked.append("Statement or sensitive question: " + display[:180])
            continue
        if not selector or key(selector.get("label")) != key(label) or not label or name in mapped:
            blocked.append("Unknown or changed form field: " + display[:180])
            continue
        mapped[name] = metadata
        if kind != selector["type"]:
            blocked.append("Unexpected input type: " + display[:180])
            continue
        if kind == "file":
            path = files.get(selector["key"])
            if path is None:
                blocked.append("Missing attachment: " + display[:180])
                continue
            filled.append((control, kind, path, display))
            continue
        value = values.get(selector["key"])
        if kind not in {"text", "email", "tel", "date", "month", "url", "textarea", "select-one"} or not value:
            blocked.append("Unverified response: " + display[:180])
            continue
        if metadata["existing"] and metadata["existing"] != value:
            blocked.append("Existing value needs review: " + display[:180])
            continue
        filled.append((control, kind, value, display))
    if set(spec.get("controls", {})) - set(mapped):
        blocked.append("One or more expected controls are missing")
    # Stop before filling any field when the displayed form does not match the audited mapping.
    if blocked:
        raise Review("; ".join(dict.fromkeys(blocked)))
    return mapped, filled


def portal(page, job, spec, values, files, submit=False, reserve=None):
    """One audited, native form page. A browser context is discarded after each attempt."""
    begin = job["application_url"]
    expected = origin(begin)
    armed = False
    sent = False

    def route_request(route):
        nonlocal sent
        request = route.request
        if origin(request.url) != expected:
            route.abort()
        elif request.method in {"GET", "HEAD"}:
            target = urlsplit(request.url)
            approved_receipt = (armed and request.is_navigation_request()
                                and re.fullmatch(spec.get("receipt_path_pattern", "(?!)"), target.path))
            initial_page = request.is_navigation_request() and request.url.rstrip("/") == begin.rstrip("/")
            static_asset = (not target.query and request.resource_type in {"stylesheet", "font", "image"}
                            and any(re.fullmatch(pattern, target.path) for pattern in spec.get("static_paths", [])))
            if approved_receipt or initial_page or static_asset:
                route.continue_()
            else:
                route.abort()
        elif (armed and not sent and request.method == "POST"
              and re.fullmatch(spec.get("submit_pattern", "(?!)"), request.url)):
            sent = True
            route.continue_()
        else:
            route.abort()

    page.route("**/*", route_request)
    response = page.goto(begin, wait_until="domcontentloaded")
    if (not response or response.status >= 400 or origin(page.url) != expected
            or page.url.rstrip("/") != begin.rstrip("/")
            or LOOKS_LIKE_LOGIN.search(urlsplit(page.url).path)
            or page.locator('input[type="password"], iframe[src*="captcha"], [data-sitekey]').count()):
        raise Review("Application page changed, requires sign-in, or has an access challenge")
    posting = page.locator(spec["posting_selector"])
    if posting.count() != 1 or posting.get_attribute(spec.get("posting_attribute", "data-posting-number")) != job["number"]:
        raise Review("The application page could not be matched to this posting")
    form = page.locator(spec["form_selector"])
    if form.count() != 1:
        raise Review("The expected application form is missing or ambiguous")
    if form.evaluate("(f) => f.tagName !== 'FORM'"):
        raise Review("The configured selector must identify a native form")
    result = FormResult()
    controls = []
    for control in form.locator(CONTROLS).all():
        if not control.is_visible() or control.is_disabled():
            continue
        metadata = control.evaluate("""el => ({
            name: el.name, type: el.type, id: el.id,
            label: Array.from(el.labels || []).map(x => x.textContent.trim()).join(' ') ||
                el.getAttribute('aria-label') || el.getAttribute('title') || '',
            required: el.required || el.getAttribute('aria-required') === 'true',
            existing: el.type === 'checkbox' || el.type === 'radio' ? el.checked : el.value
        })""")
        controls.append((control, metadata))
    mapped, filled = plan_fields(controls, spec, values, files)
    for control, kind, value, label in filled:
        if kind == "file":
            control.set_input_files(str(value))
            if control.evaluate("el => Array.from(el.files, f => [f.name, f.size])") != [[value.name, value.stat().st_size]]:
                raise Review("Attachment selection could not be verified")
            result.files.append(value.name)
        else:
            if kind == "select-one":
                control.select_option(value=value)
            else:
                control.fill(value)
            if control.input_value() != value:
                raise Review("Field value did not verify: " + label[:180])
            result.fields.append(label)
    # Recheck shape after filling since answers can reveal additional controls.
    visible = [control.evaluate("el => el.name") for control in form.locator(CONTROLS).all()
               if control.is_visible() and not control.is_disabled()]
    if len(visible) != len(mapped) or set(visible) != set(mapped):
        raise Review("New form fields appeared after filling")
    if not form.evaluate("(f) => f.checkValidity()"):
        raise Review("Form is incomplete or an input value is invalid")
    if not submit:
        return result
    button = form.locator(spec.get("submit_selector", 'button[type="submit"]'))
    if button.count() != 1 or not button.is_visible() or not button.is_enabled():
        raise Review("Expected final submit button is unavailable")
    method, destination, target = button.evaluate("""b => [
        (b.formMethod || b.form.method).toUpperCase(), b.getAttribute('formaction') ? b.formAction : b.form.action,
        b.formTarget || b.form.target || '_self']""")
    if (method != "POST" or target != "_self" or origin(destination) != expected
            or not re.fullmatch(spec["submit_pattern"], destination)):
        raise Review("Final form target or method differs from the authorized one")
    reserve()
    armed = True
    button.click(timeout=10_000)
    page.wait_for_url(lambda url: origin(url) == expected and re.fullmatch(
        spec["receipt_path_pattern"], urlsplit(url).path) is not None, wait_until="domcontentloaded", timeout=12_000)
    receipt = page.locator(spec["receipt_selector"])
    if not sent or receipt.count() != 1 or not receipt.is_visible():
        raise Review("No unique platform receipt after the attempted submission")
    confirmation = re.fullmatch(spec["receipt_regex"], receipt.inner_text().strip())
    posting_id = receipt.get_attribute(spec.get("receipt_job_attribute", "data-posting-number"))
    if not confirmation or posting_id != job["number"] or not confirmation.groupdict().get("receipt"):
        raise Review("The platform receipt could not be matched to this posting")
    result.receipt_id = confirmation["receipt"]
    result.receipt_url = public_url(page.url)
    return result


def run_form(job, spec, profile, answers, files, submit, reserve):
    if not permitted(job, spec, submit):
        raise Review("No verified platform permission for this browser action")
    from playwright.sync_api import sync_playwright

    values = {name: str(value) for name, value in profile.get("fields", {}).items() if name in CONTACT_FIELDS}
    for role, experience in profile.get("experiences", {}).items():
        if experience.get("verified") is True:
            values.update({f"experience.{role}.{field}": str(experience[field])
                           for field in ("employer", "job_title", "start_date", "end_date") if experience.get(field)})
    values.update({"question:" + key(row["question"]): row["answer"] for row in answers if row["verified"]})
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=spec.get("channel", "chrome"), headless=True,
                                             chromium_sandbox=True, timeout=15_000)
        try:
            context = browser.new_context(accept_downloads=False, service_workers="block", permissions=[])
            try:
                page = context.new_page()
                page.route_web_socket("**/*", lambda connection: connection.close())
                return portal(page, job, spec, values, files, submit, reserve)
            finally:
                context.close()
        finally:
            browser.close()
