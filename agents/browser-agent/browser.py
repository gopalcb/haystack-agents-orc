from playwright.sync_api import Browser, Page, sync_playwright
import trafilatura
from pathlib import Path
import uuid
import time
import logging
from ddgs import DDGS
from config import RUNTIME_DIR

logger = logging.getLogger("[agent_runtime]")

MAX_WEB_SEARCH_RESULTS = 5


def search_web(query: str, max_results: int = MAX_WEB_SEARCH_RESULTS) -> list:
    with DDGS() as ddgs:
        results = list(ddgs.text(query, max_results=max_results))

    return [{
            "title": r.get("title", ""),
            "url": r.get("href", ""),
            "snippet": r.get("body", ""),
        }
        for r in results if r.get("href")
    ]


def open_chrome(headless: bool = False) -> tuple[object, Browser]:
    logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Opening playwright-chrome browser")
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(channel="chrome", headless=headless)
    return playwright, browser


def open_page_url(browser: Browser, url: str, wait_until: str = "load") -> tuple:
    logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Opening page url: {url}")
    page = browser.new_page()
    page.goto(url, wait_until=wait_until)
    time.sleep(1)
    logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Page loading complete")
    return page


def write_markdown(content: str, output_path: str | Path) -> Path:
    path = Path(output_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def crawl_content_into_markdown(page: Page, title: str, session_id: str) -> Path:
    logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Crawling page content and converting to markdown content")
    html = page.content()
    content = trafilatura.extract(
        html,
        output_format="markdown",
        include_images=False,
        include_links=True,
        include_tables=True,
    ) or ""
    
    web_crawled_md_file = RUNTIME_DIR / session_id / "web_crawled_data" / f"{title}_{str(uuid.uuid4())}.md"
    logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Writing markdown content to: {str(web_crawled_md_file)}")
    md_file_path = write_markdown(web_crawled_md_file, content)
    return md_file_path, content


def run_web_crawling_workflow(query: str, session_id: str) -> dict:
    try:
        logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Searching web - search query: '{query}', session_id: {session_id}")
        search_results = search_web(query)
        logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Search results: {search_results}")

        playwright, browser = open_chrome()

        web_search_content = []
        for result in search_results:
            title, url, snippet = result

            logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Crawling web page: {url}, page_title: {title}")
            page = open_page_url(url)

            try:
                md_file_path, content = crawl_content_into_markdown(page, title, session_id)
                web_search_content.append({
                    "md_file_path": md_file_path,
                    "markdown_content": content
                })
                logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Markdown file saved successfully")

            except Exception as e:
                logger.info(f"[frontier-log] ✘ ERROR: Running workflow - session_id: {session_id}, error: {e}")
                return None

        browser.close()
        playwright.stop()

        return web_search_content

    except Exception as e:
        logger.info(f"[frontier-log] ✘ ERROR: Running workflow - session_id: {session_id}, error: {e}")
        browser.close()
        playwright.stop()
        return None
