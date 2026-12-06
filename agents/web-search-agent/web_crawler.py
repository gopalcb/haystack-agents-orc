from datetime import UTC, datetime
from ipaddress import ip_address
import logging
from pathlib import Path
from socket import SOCK_STREAM, getaddrinfo
from tempfile import mkdtemp
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter
import requests
import yaml


AGENT_DIR = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)
MAX_PAGE_BYTES = 2_000_000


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


def _public_response(session: requests.Session, url: str) -> requests.Response:
    """Follow bounded redirects across public HTTP(S) destinations."""
    for _ in range(5):
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.port not in {None, 80, 443}
            or any(character.isspace() for character in url)
        ):
            raise ValueError("Expected a public HTTP(S) URL")

        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = getaddrinfo(parsed.hostname, port, type=SOCK_STREAM)
        if not addresses or any(not ip_address(entry[4][0]).is_global for entry in addresses):
            raise ValueError("Expected a public web address")

        response = session.get(url, timeout=(5, 12), stream=True, allow_redirects=False)
        if not response.is_redirect:
            return response

        with response:
            url = urljoin(url, response.headers["Location"])

    raise ValueError("Too many redirects while crawling")


def crawl_page(session: requests.Session, url: str, public_only: bool = False) -> str:
    """Fetch one page and return Markdown with its source URL."""
    response = _public_response(session, url) if public_only else session.get(url, timeout=30)
    with response:
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").lower()
        media_type = content_type.split(";", 1)[0].strip()
        if media_type not in {"", "text/html", "application/xhtml+xml"}:
            raise ValueError(f"Expected HTML, received {media_type}")

        if public_only:
            data = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                data.extend(chunk)
                if len(data) > MAX_PAGE_BYTES:
                    raise ValueError("Crawled page exceeds the size limit")

            html = bytes(data)
        else:
            html = response.content

        encoding = response.encoding if "charset=" in content_type else None
        page = BeautifulSoup(html, "html.parser", from_encoding=encoding)
        for element in reversed(page.select("script, style, nav, footer, aside, noscript")):
            element.decompose()

        content = page.select_one("article, main, [role=main]") or page.body or page
        markdown = MarkdownConverter(heading_style="ATX").convert_soup(content).strip()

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
