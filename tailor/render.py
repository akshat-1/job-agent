"""Render a resume document (dict, same shape as resume/master.yaml) to HTML and a one-page PDF."""
import copy
import os
import re

from jinja2 import Environment, FileSystemLoader, select_autoescape

from config import CANDIDATE_PROFILE as P

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = ["classic", "modern", "compact", "table"]
_env = Environment(loader=FileSystemLoader(os.path.join(HERE, "templates")),
                   autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)


def _bold_numbers(text):
    """Make metrics stand out (40%, 91%, 70+, 1391) — after escaping, so it is safe."""
    from markupsafe import Markup, escape
    t = str(escape(text))
    def bold(m):
        num = m.group(0)
        if re.fullmatch(r"(?:19|20)\d\d", num):   # years stay plain
            return num
        return f"<b>{num}</b>"
    t = re.sub(r"\d{1,3}(?:,\d{3})+(?:\+|%)?|\d+(?:\.\d+)?\s?(?:%|\+)|\b\d{3,}\b", bold, t)
    return Markup(t)


_env.filters["metrics"] = _bold_numbers


def _short_url(u):
    return re.sub(r"^https?://(www\.)?", "", u or "").rstrip("/")


_env.filters["short_url"] = _short_url


def context(doc):
    d = copy.deepcopy(doc)
    c = d.setdefault("contact", {})
    c["phone"] = c.get("phone") or P.get("phone") or ""
    return d


def render_html(doc, template="modern"):
    return _env.get_template(f"{template}.html").render(**context(doc))


def render_pdf(doc, out_path, template="modern", browser=None):
    """Write the PDF; returns number of pages. Pass an open Playwright browser to reuse it."""
    html = render_html(doc, template)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    own = None
    if browser is None:
        from playwright.sync_api import sync_playwright
        own = sync_playwright().start()
        browser = own.chromium.launch(headless=True)
    try:
        page = browser.new_page()
        page.set_content(html, wait_until="load")
        page.pdf(path=out_path, format="A4", print_background=True, prefer_css_page_size=True)
        page.close()
    finally:
        if own:
            browser.close()
            own.stop()
    from pypdf import PdfReader
    return len(PdfReader(out_path).pages)


class Renderer:
    """Keeps one headless browser open for many renders. Pass `browser` to reuse an existing one
    (Playwright's sync API allows only one instance per thread)."""

    def __init__(self, browser=None):
        self.browser = browser
        self._pw = None

    def __enter__(self):
        if self.browser is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self.browser = self._pw.chromium.launch(headless=True)
        return self

    def __exit__(self, *exc):
        if self._pw:
            self.browser.close()
            self._pw.stop()

    def pdf(self, doc, out_path, template="modern"):
        return render_pdf(doc, out_path, template, browser=self.browser)
