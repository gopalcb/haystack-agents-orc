# from contextlib import contextmanager
# import logging
# from pathlib import Path
# from urllib.parse import urlsplit
# import uuid
# from collections.abc import Iterator

# from ddgs import DDGS
# from playwright.sync_api import Browser, Error, Page, sync_playwright
# import trafilatura

# from config import RUNTIME_DIR

# logger = logging.getLogger("[agent_runtime]")

# MAX_WEB_SEARCH_RESULTS = 5
# MAX_PAGE_CONTEXT_CHARS = 1200


# def search_web(query: str, max_results: int = MAX_WEB_SEARCH_RESULTS) -> list[dict[str, str]]:
#     with DDGS() as ddgs:
#         results = list(ddgs.text(query, max_results=max_results))

#     sources = []
#     for result in results:
#         url = result.get("href") or ""
#         if urlsplit(url).scheme in {"http", "https"}:
#             sources.append({
#                 "title": result.get("title") or "",
#                 "url": url,
#                 "snippet": result.get("body") or "",
#                 "page_excerpt": "",
#             })

#     return sources


# @contextmanager
# def open_chrome(headless: bool = False) -> Iterator[Browser]:
#     logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Opening Playwright Chrome")
#     with sync_playwright() as playwright:
#         browser = playwright.chromium.launch(channel="chrome", headless=headless)
#         try:
#             yield browser

#         finally:
#             browser.close()


# def open_page_url(page: Page, url: str, wait_until: str = "domcontentloaded") -> None:
#     response = page.goto(url, wait_until=wait_until, timeout=5000)
#     if response is not None and not response.ok:
#         raise Error(f"Page returned HTTP {response.status}")


# def write_markdown(content: str, output_path: str | Path) -> Path:
#     path = Path(output_path).expanduser()
#     path.parent.mkdir(parents=True, exist_ok=True)
#     path.write_text(content, encoding="utf-8")
#     logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Saved Markdown to %s", path)

#     return path


# def crawl_content_into_markdown(page: Page, session_id: str) -> str:
#     logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Extracting page content")
#     content = trafilatura.extract(
#         page.content(),
#         output_format="markdown",
#         include_images=False,
#         include_links=True,
#         include_tables=True,
#     ) or ""

#     if content:
#         destination = RUNTIME_DIR / session_id / "web_crawled_data" / f"{uuid.uuid4().hex}.md"
#         write_markdown(content, destination)

#     return content


# def run_web_crawling_workflow(query: str, session_id: str) -> list[dict[str, str]]:
#     logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Searching the web")
#     results = search_web(query)

#     logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: search results: {results}")
#     try:
#         with open_chrome(headless=True) as browser:
#             for result in results:
#                 page = browser.new_page()
#                 try:
#                     logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Opening search result %s", result.get("title") or "Untitled result")
#                     open_page_url(page, result["url"])
#                     content = crawl_content_into_markdown(page, session_id)
#                     result["page_excerpt"] = content[:MAX_PAGE_CONTEXT_CHARS]

#                 except Error:
#                     logger.exception("[frontier-log] ✘ ERROR: BROWSER_AGENT: Could not read a search result")

#                 finally:
#                     page.close()

#     except Error:
#         logger.exception("[frontier-log] ✘ ERROR: BROWSER_AGENT: Chrome could not finish crawling. Using the search results already collected")

#     return results
