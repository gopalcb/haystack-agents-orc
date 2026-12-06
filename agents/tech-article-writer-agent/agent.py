from datetime import UTC, datetime
from importlib import import_module
import json
import logging
from pathlib import Path
import re
from tempfile import mkdtemp
from typing import Any

from haystack import component
from haystack.core.errors import PipelineRuntimeError
from haystack.dataclasses import ChatMessage
import requests

from services.chat_activity import set_tool_outcome
from services.haystack_factory import create_pipeline, create_registered_agent


AGENT_ID = "tech-article-writer-agent"
ARTICLES_DIR = Path(__file__).resolve().parent / "generated-articles"
SOURCE_LIMIT = 4
SOURCE_CHAR_LIMIT = 9_000
logger = logging.getLogger(f"haystack.{__name__}")


@component
class ResearchReferences:
    """Search for and crawl technical references before drafting."""

    @component.output_types(brief=str, sources=list[dict])
    def run(self, brief: str) -> dict[str, Any]:
        search_agent = import_module("agents.web-search-agent.agent")
        crawler = import_module("agents.web-search-agent.web_crawler")
        urls = search_agent.find_reference_urls(brief)
        sources = []
        seen: set[str] = set()
        with requests.Session() as session:
            session.trust_env = False
            for url in urls:
                try:
                    page = crawler.crawl_page(session, url, public_only=True)

                except (requests.RequestException, OSError, ValueError) as error:
                    logger.warning("Could not crawl a technical reference (%s)", type(error).__name__)
                    continue

                marker, _, text = page.partition("\n\n")
                source_url = marker.removeprefix("Source: <").removesuffix(">")
                text = text.strip()
                if source_url in seen or len(text) < 100:
                    continue

                seen.add(source_url)
                sources.append({"number": len(sources) + 1, "url": source_url, "text": text[:SOURCE_CHAR_LIMIT]})
                if len(sources) == SOURCE_LIMIT:
                    break

        if not sources:
            raise ValueError("No readable technical references were found. Try a more specific topic.")

        logger.info("Crawled %d technical references", len(sources))

        return {"brief": brief, "sources": sources}


def save_article(article: str, sources: list[dict]) -> Path:
    """Validate a draft and save its Markdown and reference links together."""
    markdown = article.strip()
    if markdown.startswith("```markdown\n") and markdown.endswith("\n```"):
        markdown = markdown[len("```markdown\n"):-len("\n```")].strip()

    heading = re.match(r"# (\S[^\n]*)", markdown)
    if heading is None:
        raise ValueError("The model did not return a Markdown article with a title.")

    prose = re.sub(r"^```[^\n]*\n[\s\S]*?^```[^\n]*$", "", markdown, flags=re.MULTILINE)
    citations = {int(number) for number in re.findall(r"(?<![\w!])\[(\d+)\](?!\()", prose)}
    if not citations or not citations.issubset(range(1, len(sources) + 1)):
        raise ValueError("The draft did not cite the crawled references correctly.")

    references = "\n".join(f"{source['number']}. <{source['url']}>" for source in sources)
    slug = re.sub(r"[^a-z0-9]+", "-", heading[1].casefold())[:55].strip("-") or "article"
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(prefix=f"{timestamp}-{slug}-", dir=ARTICLES_DIR))
    path = folder / "article.md"
    pending = folder / "article.tmp"
    try:
        pending.write_text(f"{markdown}\n\n## References\n\n{references}\n", encoding="utf-8")
        pending.replace(path)

    except OSError:
        logger.exception("Could not save the technical article")
        pending.unlink(missing_ok=True)
        folder.rmdir()
        raise

    return path


@component
class WriteArticle:
    """Generate and save an article using the writer's configured model."""

    def __init__(self, profile: dict[str, Any]) -> None:
        self.profile = profile

    @component.output_types(path=Path)
    def run(self, brief: str, sources: list[dict]) -> dict[str, Path]:
        writer = create_registered_agent(AGENT_ID, self.profile)
        material = json.dumps({"brief": brief, "sources": sources}, ensure_ascii=False)
        result = writer.run(messages=[ChatMessage.from_user(material)], generation_kwargs={"max_tokens": 8192})
        if result.get("exit_reason") == "length":
            raise ValueError("The model reached its output limit before finishing the article.")

        path = save_article(result["last_message"].text or "", sources)
        logger.info("Saved a technical article with %d references", len(sources))

        return {"path": path}


def run_workflow(brief: str, profile: dict[str, Any]) -> dict[str, Any]:
    """Run the research and writing stages and report the saved path to the router."""
    pipeline = create_pipeline(
        components={"research": ResearchReferences(), "write": WriteArticle(profile)},
        connections=[("research.brief", "write.brief"), ("research.sources", "write.sources")]
    )
    try:
        path = pipeline.run(data={"research": {"brief": brief}})["write"]["path"]

    except PipelineRuntimeError as error:
        cause = error.__cause__ or error
        logger.exception("Technical article workflow failed in %s", error.component_name or "the pipeline")
        set_tool_outcome("article generation failed", failed=True)
        detail = f"{type(cause).__name__}: {cause}"

        return {"last_message": ChatMessage.from_assistant(f"Could not save a technical article. {detail}"), "exit_reason": "error"}

    set_tool_outcome("article saved")

    return {"last_message": ChatMessage.from_assistant(f"Article saved to `{path}`."), "exit_reason": "text"}
