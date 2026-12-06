from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import sync_playwright


PAGE_RESOURCES = Path(__file__).resolve().parent / "page-resources"


def is_web_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme in {"http", "https"} and bool(parts.hostname) and parts.username is None

    except ValueError:
        return False


def capture_page(url: str, headless: bool = False) -> tuple[Path, Path]:
    """Save the rendered document HTML and a full-page PNG from a fresh Chrome session."""
    if not is_web_url(url):
        raise ValueError("Provide an absolute HTTP or HTTPS URL without credentials.")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=headless, chromium_sandbox=True)
        try:
            page = browser.new_page()
            page.goto(url, timeout=20_000)
            html = page.content()
            screenshot = page.screenshot(full_page=True)

        finally:
            browser.close()

    directory = PAGE_RESOURCES / uuid4().hex
    directory.mkdir(parents=True)
    html_path = directory / "page.html"
    screenshot_path = directory / "screenshot.png"
    html_path.write_text(html, encoding="utf-8")
    screenshot_path.write_bytes(screenshot)

    return html_path, screenshot_path
