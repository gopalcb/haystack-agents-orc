from base64 import b64decode
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from haystack import component
from haystack.dataclasses import ChatMessage

from services.haystack_factory import OpenAIChatGenerator, load_agent_profile


agent = import_module("agents.playwright-agent.agent")
browser = import_module("agents.playwright-agent.browser")
HOME = "https://example.com/"
PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aP9sAAAAASUVORK5CYII=")


class BrowserAgentTest(unittest.TestCase):
    def test_workflow_saves_full_page_and_sends_png_to_private_reviewer(self):
        html = "<!DOCTYPE html><html><body>Example</body></html>"
        with (
            TemporaryDirectory() as directory,
            patch.object(browser, "PAGE_RESOURCES", Path(directory)),
            patch.object(browser, "sync_playwright") as playwright,
            patch.object(OpenAIChatGenerator, "run", autospec=True) as generator
        ):
            chromium = playwright.return_value.__enter__.return_value.chromium
            chrome = chromium.launch.return_value
            page = chrome.new_page.return_value
            page.content.return_value = html
            page.screenshot.return_value = PNG
            component.output_types(replies=list[ChatMessage])(generator)
            generator.return_value = {"replies": [ChatMessage.from_assistant("The page shows an example.")]}

            profile = load_agent_profile("playwright-agent")
            result = agent.run_workflow(f"Capture {HOME}", profile)
            html_path, = Path(directory).glob("*/page.html")
            screenshot_path = html_path.with_name("screenshot.png")
            self.assertEqual(html_path.read_text(encoding="utf-8"), html)
            self.assertEqual(screenshot_path.read_bytes(), PNG)

        chromium.launch.assert_called_once_with(channel="chrome", headless=False, chromium_sandbox=True)
        page.goto.assert_called_once_with(HOME, timeout=20_000)
        page.screenshot.assert_called_once_with(full_page=True)
        chrome.close.assert_called_once()
        generator.assert_called_once()
        image, = generator.call_args.kwargs["messages"][-1].images
        self.assertEqual(image.mime_type, "image/png")
        self.assertEqual(b64decode(image.base64_image), PNG)
        self.assertFalse(load_agent_profile(agent.REVIEWER_ID)["routable"])
        self.assertEqual(result["exit_reason"], "text")
        for line in (str(html_path), str(screenshot_path), "The page shows an example."):
            self.assertIn(line, result["last_message"].text)

    def test_reports_saved_paths_when_review_fails(self):
        with (
            patch.object(agent, "capture_page", return_value=(Path("page.html"), Path("screenshot.png"))),
            patch.object(agent, "review_screenshot", side_effect=RuntimeError("Vision unavailable")),
            self.assertLogs(agent.logger, level="ERROR")
        ):
            answer, complete = agent.run_browser(HOME)

        self.assertFalse(complete)
        self.assertIn("page.html", answer)
        self.assertIn("screenshot.png", answer)
        self.assertIn("Screenshot review failed", answer)
