import argparse
import logging
from pathlib import Path
import re

from haystack.dataclasses import ChatMessage, ImageContent

from services.chat_session import chat_user_messages
from services.haystack_factory import create_registered_agent, load_agent_profile

from .browser import capture_page, is_web_url


REVIEWER_ID = "screenshot-review-agent"
GOOGLE_HOME = "https://www.google.com/"
CHAT_URL = re.compile(r'https?://[^\s<>"`]+', re.IGNORECASE)
logger = logging.getLogger("haystack.playwright_agent")


def urls_in(message: str) -> list[str]:
    urls = []
    for match in CHAT_URL.finditer(message):
        url = match[0]
        if match.end() == len(message) or message[match.end()] not in '<>"`':
            url = url.rstrip(".,")

        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1].rstrip(".,")

        urls.append(url)

    return urls


def start_url_for(task: str, messages: tuple[str, ...]) -> str:
    delegated = urls_in(task)
    if messages:
        supplied = urls_in(messages[-1])
        if supplied:
            return next((url for url in delegated if url in supplied), supplied[0])

    return delegated[0] if delegated else GOOGLE_HOME


def review_screenshot(screenshot_path: Path) -> str:
    reviewer = create_registered_agent(REVIEWER_ID, load_agent_profile(REVIEWER_ID))
    message = ChatMessage.from_user(content_parts=[
        "Describe what is visible in this webpage screenshot.",
        ImageContent.from_file_path(screenshot_path),
    ])
    result = reviewer.run(messages=[message])
    description = (result["last_message"].text or "").strip()
    if not description:
        raise RuntimeError("The screenshot reviewer returned no description.")

    return description


def run_browser(start_url: str, headless: bool = False) -> tuple[str, bool]:
    try:
        logger.info("Capturing page HTML and screenshot in Chrome")
        html_path, screenshot_path = capture_page(start_url, headless)

    except Exception:
        logger.exception("Chrome page capture failed")

        return "Chrome could not capture the page. Check the activity log for details.", False

    files = f"HTML: `{html_path}`\n\nScreenshot: `{screenshot_path}`"
    try:
        logger.info("Delegating the screenshot to the screenshot reviewer")
        description = review_screenshot(screenshot_path)

    except Exception:
        logger.exception("Screenshot review failed")

        return f"{files}\n\nScreenshot review failed. Check the local vision model and activity log.", False

    return f"{files}\n\n{description}", True


def run_workflow(task: str, profile: dict) -> dict:
    start_url = start_url_for(task, chat_user_messages.get())
    if not is_web_url(start_url):
        answer = "Provide an absolute HTTP or HTTPS URL without credentials."
        complete = False
    else:
        answer, complete = run_browser(start_url)

    return {
        "last_message": ChatMessage.from_assistant(answer),
        "exit_reason": "text" if complete else "incomplete",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Save a Chrome page and describe its screenshot.")
    parser.add_argument("--url", required=True, help="HTTP or HTTPS page to capture")
    parser.add_argument("--headless", action="store_true", help="Run Chrome without a window")
    args = parser.parse_args()
    if not is_web_url(args.url):
        parser.error("Provide an absolute HTTP or HTTPS URL without credentials.")

    answer, complete = run_browser(args.url, args.headless)
    print(answer)

    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
