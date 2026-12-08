import asyncio
from pathlib import Path
from urllib.parse import urlparse, urlsplit
from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator
from ddgs import DDGS
from config import ROOT_DIR
import logging
import re

logger = logging.getLogger("[tool_crawl_web_page]")

MAX_WEB_SEARCH_RESULTS = 5
MAX_PAGE_CONTEXT_CHARS = 2000

CRAWLED_DATA_DIR = ROOT_DIR / "web-crawled-data"


def search_web(query: str, max_results: int = MAX_WEB_SEARCH_RESULTS) -> list[dict[str, str]]:
    """Search the web and return titles, URLs, and snippets for relevant results."""
    logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Searching web for related page links")
    logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Search query: {query}")

    with DDGS() as ddgs:
        results = list(ddgs.text(query, max_results=max_results))
    
    sources = []
    for result in results:
        url = result.get("href") or ""
        if urlsplit(url).scheme in {"http", "https"}:
            sources.append({
                "title": result.get("title") or "",
                "url": url,
                "snippet": result.get("body") or "",
                "page_excerpt": "",
            })

    logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Search results: {sources}")
    return sources


def url_path_to_filename(url: str, max_len: int = 32) -> str:
    parsed = urlparse(url)
    # Strip leading/trailing slashes; fall back to "index" for root URLs ("/")
    raw_path = parsed.path.strip("/") or "index"

    # Replace slashes and unsafe filename characters with underscores
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_path)
    safe_name = safe_name.strip("._") or "index"

    extension = ".md"
    return f"{safe_name[:max_len]}{extension}"


async def crawl_web_page(url: str, partition_name: str) -> dict[str, str]:
    browser_conf = BrowserConfig(headless=True)

    # Exclude images during Markdown generation
    md_generator = DefaultMarkdownGenerator(
        options={
            "ignore_images": True,
        }
    )

    run_conf = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        exclude_all_images=True,
        markdown_generator=md_generator,
    )

    async with AsyncWebCrawler(config=browser_conf) as crawler:
        result = await crawler.arun(url=url, config=run_conf)

        if not result.success:
            raise RuntimeError(f"Failed to crawl {url}: {result.error_message}")

        filename = url_path_to_filename(url)
        logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Generated filename: {str(filename)}")
        target = Path(CRAWLED_DATA_DIR / partition_name / filename)
        target.parent.mkdir(parents=True, exist_ok=True)

        markdown_text = (
            result.markdown.raw_markdown
            if hasattr(result.markdown, "raw_markdown")
            else str(result.markdown)
        )

        target.write_text(markdown_text, encoding="utf-8")
        logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Crawled data saved into markdown file: {str(target)}")
        return {"markdown_text": markdown_text[:MAX_PAGE_CONTEXT_CHARS], "stored_file_path": str(target)}


def crawl_web_pages(urls: list[str], partition_name: str) -> dict[str, list[dict[str, str]] | list[str]]:
    """Return excerpts from the provided page URLs and save their full Markdown in the named source folder."""
    logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Tool 'crawl_web_pages' is called with the following urls: {urls}")

    crawling_results, crawling_errors = [], []

    for url in urls:
        logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Crawling page url: {url}")
        try:
            crawling_output = asyncio.run(crawl_web_page(url, partition_name))
            crawling_results.append(crawling_output)
            logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Crawling done for: {url}")

        except Exception as e:
            logger.error(f"[frontier-log] ✘ ERROR: BROWSER_AGENT: Failed crawling page url: {url}, error: {str(e)}")
            crawling_errors.append(str(e))

    logger.info(f"[frontier-log] ▪︎ BROWSER_AGENT: Crawling complete for all provided urls")
    return {"crawling_results": crawling_results, "crawling_errors": crawling_errors}
