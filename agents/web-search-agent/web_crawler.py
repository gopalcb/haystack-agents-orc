from datetime import UTC, datetime
import logging
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import urlsplit

from markdownify import markdownify
import requests
import yaml


AGENT_DIR = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)


def load_target_urls(config_path: Path) -> list[str]:
    """Read and validate the configured HTTP(S) targets."""
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    urls = config.get("target_urls") if isinstance(config, dict) else None
    if not isinstance(urls, list):
        raise ValueError("target_urls must be a YAML list")

    for index, url in enumerate(urls, start=1):
        if isinstance(url, str):
            parsed = urlsplit(url)
            if parsed.scheme in {"http", "https"} and parsed.hostname:
                continue

        raise ValueError(f"target_urls entry {index} must be an HTTP(S) URL")

    return urls


def crawl_page(session: requests.Session, url: str) -> str:
    """Fetch one page and return Markdown with its source URL."""
    response = session.get(url, timeout=30)
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "").lower()
    media_type = content_type.split(";", 1)[0].strip()
    if media_type not in {"", "text/html", "application/xhtml+xml"}:
        raise ValueError(f"Expected HTML, received {media_type}")

    html = response.text if "charset=" in content_type else response.content
    markdown = markdownify(html, heading_style="ATX").strip()

    return f"Source: <{response.url}>\n\n{markdown}\n"


def main() -> int:
    """Save the configured pages in a new crawl session directory."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    config_path = AGENT_DIR / "target_urls.yaml"
    try:
        urls = load_target_urls(config_path)

    except (OSError, ValueError, yaml.YAMLError) as error:
        logger.error("Could not read %s: %s", config_path, error)
        return 1

    if not urls:
        logger.info("Add URLs to %s to start a crawl", config_path)
        return 0

    output_dir = AGENT_DIR / "web-data"
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    try:
        output_dir.mkdir(exist_ok=True)
        session_dir = Path(mkdtemp(prefix=f"{timestamp}-", dir=output_dir))

    except OSError as error:
        logger.error("Could not create a crawl session under %s: %s", output_dir, error)
        return 1

    logger.info("Crawling %d page(s) into %s", len(urls), session_dir)
    saved = 0
    with requests.Session() as session:
        for index, url in enumerate(urls, start=1):
            try:
                markdown = crawl_page(session, url)
                page_path = session_dir / f"{index:03d}.md"
                pending_path = page_path.with_suffix(".tmp")
                pending_path.write_text(markdown, encoding="utf-8")
                pending_path.replace(page_path)

            except (requests.RequestException, OSError, ValueError) as error:
                logger.error("Could not save target_urls entry %d: %s", index, type(error).__name__)
                continue

            saved += 1

    logger.info("Saved %d of %d page(s) in %s", saved, len(urls), session_dir)

    return int(saved != len(urls))


if __name__ == "__main__":
    raise SystemExit(main())
