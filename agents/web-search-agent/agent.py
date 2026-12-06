import json
import logging
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup
from haystack import tracing
from haystack.dataclasses import ChatMessage
import requests

from services.haystack_factory import create_registered_agent, load_agent_profile


AGENT_ID = "web-search-agent"
SEARCH_LIMIT = 12
DUCKDUCKGO_HTML = "https://html.duckduckgo.com/html/"
SEARCH_GENERATION = {
    "max_tokens": 512,
    "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
}
logger = logging.getLogger(f"haystack.{__name__}")


def search_ddgs(query: str) -> list[dict[str, str]]:
    """Read hits from the optional Haystack search integration."""
    from haystack_integrations.components.websearch.ddgs import DDGSWebSearch

    documents = DDGSWebSearch(top_k=SEARCH_LIMIT).run(query=query)["documents"]

    return [
        {
            "url": document.meta.get("url", ""),
            "title": str(document.meta.get("title", "")),
            "snippet": document.content or "",
        }
        for document in documents
    ]


def search_duckduckgo(query: str) -> list[dict[str, str]]:
    """Read organic results from DuckDuckGo's HTML search page."""
    try:
        with requests.post(DUCKDUCKGO_HTML, data={"q": query}, timeout=(5, 15)) as response:
            response.raise_for_status()
            page = BeautifulSoup(response.content, "html.parser")

    except requests.RequestException as error:
        raise RuntimeError("DuckDuckGo search could not fetch results. Check your internet connection and try again.") from error

    if page.select_one("#challenge-form") is not None:
        raise RuntimeError("DuckDuckGo temporarily blocked the search request. Try again later.")

    hits = []
    for result in page.select(".result:not(.result--ad)"):
        link = result.select_one("a.result__a[href]")
        if link is None:
            continue

        url = urljoin(DUCKDUCKGO_HTML, link["href"])
        try:
            parsed = urlsplit(url)

        except ValueError:
            continue

        if parsed.hostname in {"duckduckgo.com", "html.duckduckgo.com"} and parsed.path.rstrip("/") == "/l":
            url = parse_qs(parsed.query).get("uddg", [""])[0]

        snippet = result.select_one(".result__snippet")
        hits.append({
            "url": url,
            "title": link.get_text(" ", strip=True),
            "snippet": snippet.get_text(" ", strip=True) if snippet else "",
        })

    return hits


def search_candidates(query: str) -> list[dict[str, str]]:
    """Get distinct search hits even when the optional provider is unavailable."""
    try:
        hits = search_ddgs(query)

    except ImportError:
        logger.info("DDGS integration unavailable. Using DuckDuckGo HTML search.")
        hits = []

    except Exception as error:
        logger.warning("DDGS search failed (%s). Using DuckDuckGo HTML search.", type(error).__name__)
        hits = []

    if not hits:
        hits = search_duckduckgo(query)

    seen: set[str] = set()
    candidates = []
    for hit in hits:
        url = hit["url"]
        if not isinstance(url, str) or url in seen:
            continue

        try:
            parsed = urlsplit(url)

        except ValueError:
            continue

        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue

        seen.add(url)
        candidates.append({"url": url, "title": hit["title"][:200], "snippet": hit["snippet"][:450]})
        if len(candidates) == SEARCH_LIMIT:
            break

    logger.info("Web search returned %d candidate references", len(candidates))

    return candidates


def find_reference_urls(brief: str) -> list[str]:
    """Rank real search hits and return their URLs in crawl order."""
    with tracing.tracer.trace("haystack.agent.step.tool", tags={"haystack.tool.name": "web_search_agent"}):
        searcher = create_registered_agent(AGENT_ID, load_agent_profile(AGENT_ID))
        prompt = json.dumps({"request": "search", "brief": brief}, ensure_ascii=False)
        result = searcher.run(messages=[ChatMessage.from_user(prompt)], generation_kwargs=SEARCH_GENERATION)
        query = " ".join((result["last_message"].text or "").split()).strip('"')[:300]
        if not query:
            logger.warning("The search model returned no query (%s). Using the article brief.", result.get("exit_reason"))
            query = " ".join(brief.split())[:300]

        candidates = search_candidates(query)
        if not candidates:
            return []

        numbered = {index: candidate for index, candidate in enumerate(candidates, start=1)}
        prompt = json.dumps({"request": "ranking", "brief": brief, "candidates": numbered}, ensure_ascii=False)
        result = searcher.run(messages=[ChatMessage.from_user(prompt)], generation_kwargs=SEARCH_GENERATION)
        reply = (result["last_message"].text or "").strip()
        try:
            ranking = json.loads(reply.removeprefix("```json").removeprefix("```").removesuffix("```").strip())

        except ValueError:
            logger.warning("Reference ranking was invalid. Using search result order.")
            ranking = []

        ranked_urls = []
        if isinstance(ranking, list):
            for index in ranking:
                if type(index) is int and index in numbered:
                    ranked_urls.append(numbered[index]["url"])

        return list(dict.fromkeys([*ranked_urls, *(candidate["url"] for candidate in candidates)]))
