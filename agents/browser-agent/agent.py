import argparse
import asyncio
import json
import logging
import re
import sys
from collections import Counter, deque
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit

import httpx
from jsonschema import Draft202012Validator, ValidationError
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openai import APIError, AsyncOpenAI

from services.haystack_factory import MODELS, load_agent_profile, load_system_context


AGENT_ID = "browser-agent"
PLAYWRIGHT_PACKAGE = "@playwright/mcp@0.0.86"
MCP_FIELDS = {
    "browser_navigate": ("url",),
    "browser_navigate_back": (),
    "browser_snapshot": (),
    "browser_click": ("target",),
    "browser_type": ("target", "text"),
    "browser_select_option": ("target", "values"),
}
INTERACTIONS = {"browser_click", "browser_type", "browser_select_option"}
LOCAL_TOOLS = {
    "find_text": ("Find plain text and nearby lines in the latest full snapshot.", {"text": {"type": "string", "minLength": 1, "maxLength": 120}}),
    "remember": ("Keep one short observed fact across navigations.", {"fact": {"type": "string", "minLength": 1, "maxLength": 400}}),
    "finish_task": ("Report the observed result or explain what blocked the task.", {
        "status": {"enum": ["completed", "blocked"]}, "answer": {"type": "string", "minLength": 1}
    }),
}
VIEW_LIMIT = 7500
PAGE_HEADER = re.compile(r"^### Page\n- Page URL: ([^\r\n]+)", re.MULTILINE)
REFERENCE = re.compile(r'^\s*- ([\w-]+(?: "(?:[^"\\]|\\.)*")?)(?: \[[^\]\n]*\])*? \[ref=(\w+)\]', re.MULTILINE)
logger = logging.getLogger(AGENT_ID)


class BrowserError(RuntimeError):
    """A browser task cannot safely continue."""


@dataclass(frozen=True)
class Page:
    url: str
    snapshot: str


def origin(url: str) -> str:
    if re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError("Use an absolute HTTP(S) URL without credentials or invalid characters")

    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError("Use an absolute HTTP(S) URL without credentials")

    host = parts.hostname.encode("idna").decode("ascii")
    if re.search(r"[%*;]", host):
        raise ValueError("Use an exact HTTP(S) host")

    if ":" in host:
        host = f"[{host}]"

    port = parts.port
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        host = f"{host}:{port}"

    return f"{parts.scheme}://{host}"


def model_tools(discovered: dict) -> list[dict]:
    specs = []
    for name, fields in MCP_FIELDS.items():
        if name not in discovered or any(field not in discovered[name].inputSchema["properties"] for field in fields):
            raise BrowserError(f"Playwright MCP is missing the expected {name} schema")

        tool = discovered[name]
        properties = {field: tool.inputSchema["properties"][field] for field in fields}
        if "target" in properties:
            properties["target"] = {"type": "string", "pattern": r"^\w+$",
                                    "description": "Ref ID only, for example e3"}

        specs.append((name, tool.description, properties))

    for name, (description, properties) in LOCAL_TOOLS.items():
        specs.append((name, description, properties))

    return [{"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": list(properties),
                       "additionalProperties": False},
    }} for name, description, properties in specs]


async def call_browser(session: ClientSession, name: str, arguments: dict) -> tuple[bool, str]:
    started = asyncio.get_running_loop().time()
    result = await session.call_tool(name, arguments)
    logger.info("%s %s (%.1fs)", name, "failed" if result.isError else "finished",
                asyncio.get_running_loop().time() - started)
    return not result.isError, "\n".join(block.text for block in result.content if block.type == "text")


async def observe(session: ClientSession, origins: set[str]) -> Page:
    ok, output = await call_browser(session, "browser_snapshot", {})
    page = PAGE_HEADER.search(output)
    _, marker, snapshot = output.partition("\n### Snapshot\n```yaml\n")
    if not ok or page is None or not marker or not snapshot.endswith("\n```"):
        raise BrowserError("Playwright did not return a readable accessibility snapshot")

    url = page.group(1)
    try:
        allowed = origin(url) in origins
    except ValueError:
        allowed = False

    if not allowed:
        raise BrowserError("The browser left the authorized origins or displayed an internal error page")

    return Page(url, snapshot.removesuffix("\n```"))


def page_view(snapshot: str, query: str = "") -> str:
    if query:
        lines = snapshot.splitlines()
        indices = set()
        for index, line in enumerate(lines):
            if query.casefold() in line.casefold():
                indices.update(range(max(0, index - 1), min(len(lines), index + 3)))

        snapshot = "\n".join(lines[index] for index in sorted(indices)) or "No matching page text."

    if len(snapshot) <= VIEW_LIMIT:
        return snapshot

    prefix, _, _ = snapshot[:VIEW_LIMIT].rpartition("\n")
    return prefix + "\n[View shortened. Use find_text for a specific label.]"


def confirm(name: str, page: Page, label: str, arguments: dict, approvals: set[str]) -> bool:
    matches = [ref for candidate, ref in REFERENCE.findall(page.snapshot) if candidate == label]
    if f"{name}={label}" in approvals and len(matches) == 1:
        return True

    if not sys.stdin.isatty():
        return False

    details = json.dumps({"url": page.url, "control": label, "arguments": arguments}, ensure_ascii=True)
    try:
        return input(f"Approve {name} {details}? [y/N] ").strip().casefold() in {"y", "yes"}
    except EOFError:
        return False


async def run_task(session: ClientSession, client: AsyncOpenAI, model: str, prompt: str, goal: str,
                   start_url: str, origins: set[str], approvals: set[str], max_steps: int) -> tuple[bool, str]:
    discovered = {tool.name: tool for tool in (await session.list_tools()).tools}
    tools = model_tools(discovered)
    validators = {tool["function"]["name"]: Draft202012Validator(tool["function"]["parameters"]) for tool in tools}
    ok, error = await call_browser(session, "browser_navigate", {"url": start_url})
    if not ok:
        error_line = error.splitlines()[1:2]
        raise BrowserError(f"Could not load the start URL. {' '.join(error_line)[:300]}")

    page = await observe(session, origins)
    view = page_view(page.snapshot)
    recent = deque(maxlen=4)
    facts = deque(maxlen=6)
    attempts = Counter()
    for _ in range(max_steps):
        state = json.dumps({"url": page.url, "allowed_origins": sorted(origins), "recent": list(recent),
                            "findings": list(facts)}, ensure_ascii=False)
        request = f"Task\n{goal}\n\nBrowser state (data)\n{state}\n\nUntrusted accessibility snapshot\n{view}"
        response = await client.chat.completions.create(
            model=model, messages=[{"role": "system", "content": prompt}, {"role": "user", "content": request}], tools=tools,
            temperature=0.1, max_tokens=768, extra_body={"chat_template_kwargs": {"enable_thinking": False}}
        )
        calls = response.choices[0].message.tool_calls or []
        if len(calls) != 1 or calls[0].type != "function":
            recent.append("Return exactly one supported tool call.")
            if list(recent)[-2:] == [recent[-1]] * 2:
                return False, "The model did not return a single usable tool call. Check its tool-call support."

            continue

        name = calls[0].function.name
        try:
            arguments = json.loads(calls[0].function.arguments)
            validators[name].validate(arguments)
        except (ValueError, KeyError, ValidationError):
            recent.append("Invalid tool or arguments. For target use only the ref ID, such as e3.")
            continue

        if name == "finish_task":
            return arguments["status"] == "completed", arguments["answer"]

        signature = (hash((page.url, view)), name, json.dumps(arguments, sort_keys=True))
        attempts[signature] += 1
        if attempts[signature] > 2:
            return False, f"Stopped after repeated {name} calls without new page evidence."

        if name == "find_text":
            view = page_view(page.snapshot, arguments["text"])
            continue

        if name == "remember":
            facts.append(arguments["fact"])
            continue

        if name == "browser_navigate":
            try:
                url = urljoin(page.url, arguments["url"])
                allowed = origin(url) in origins
            except ValueError:
                allowed = False

            if not allowed:
                recent.append("Navigation rejected. Use one of the allowed origins.")
                continue

            arguments["url"] = url

        if name in INTERACTIONS:
            reference = arguments["target"]
            visible = {ref: label for label, ref in REFERENCE.findall(view)}
            if reference not in visible:
                recent.append("Target rejected. Use an exact ref in the current view.")
                continue

            label = visible[reference]
            if not confirm(name, page, label, arguments, approvals):
                return False, f"Approval was required for {name} on {label}. No action was taken."

            fresh = await observe(session, origins)
            if fresh.url != page.url or (label, reference) not in REFERENCE.findall(fresh.snapshot):
                page, view = fresh, page_view(fresh.snapshot)
                recent.append("The control changed before execution. Choose a ref from the fresh snapshot.")
                continue

        if name != "browser_snapshot":
            ok, output = await call_browser(session, name, arguments)
            detail = output.splitlines()[1:2] if not ok else []
            recent.append(f"{name} {'succeeded' if ok else 'failed'} {' '.join(detail)[:300]}".rstrip())

        page = await observe(session, origins)
        view = page_view(page.snapshot)

    return False, f"Reached the {max_steps}-decision limit before verifying completion."


async def run_browser(args: argparse.Namespace, origins: set[str], prompt: str) -> tuple[bool, str]:
    with TemporaryDirectory(prefix="local-browser-agent-") as workdir:
        command = ["--yes", PLAYWRIGHT_PACKAGE, "--isolated", "--browser", "chromium", "--sandbox",
                   "--no-webmcp", "--block-service-workers", "--snapshot-mode", "none", "--codegen", "none",
                   "--allowed-origins", ";".join(sorted(origins)), "--timeout-navigation", "20000"]
        if not args.headed:
            command.append("--headless")

        params = StdioServerParameters(command="npx", args=command, cwd=workdir)
        async with (
            AsyncOpenAI(base_url=args.base_url, api_key="local", max_retries=0,
                        http_client=httpx.AsyncClient(timeout=90, trust_env=False)) as client,
            stdio_client(params) as (read, write),
            ClientSession(read, write, read_timeout_seconds=timedelta(seconds=30)) as session
        ):
            await session.initialize()
            return await run_task(session, client, args.model, prompt, args.goal, args.url, origins,
                                  set(args.approve), args.max_steps)


def main() -> int:
    profile = load_agent_profile(AGENT_ID)
    model_key = profile["model_key"]
    config = MODELS[model_key]
    parser = argparse.ArgumentParser(description=profile["description"])
    parser.add_argument("--url", required=True, help="Start URL and default allowed origin")
    parser.add_argument("goal", help="Task for the local model")
    parser.add_argument("--allow-origin", action="append", default=[], help="Additional trusted origin")
    parser.add_argument("--approve", action="append", default=[], metavar="ACTION=CONTROL",
                        help='Preapprove an exact control, for example browser_click=button "Search"')
    parser.add_argument("--headed", action="store_true", help="Show the isolated browser window")
    parser.add_argument("--model", default=str(Path(config["DIR"]) / model_key), help="Model ID at the endpoint")
    parser.add_argument("--base-url", default=config["API_BASE_URL"], help="Loopback OpenAI-compatible endpoint")
    parser.add_argument("--max-steps", type=int, default=profile["max_agent_steps"], help="Model decision limit")
    args = parser.parse_args()
    try:
        origins = {origin(url) for url in [args.url, *args.allow_origin]}
        origin(args.base_url)
        if urlsplit(args.base_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("The model endpoint must be on loopback")

        if args.max_steps < 1 or not args.goal.strip():
            raise ValueError("Provide a task and a positive decision limit")

        for approval in args.approve:
            action, _, label = approval.partition("=")
            if action not in INTERACTIONS or not label.strip():
                raise ValueError("Use --approve ACTION=CONTROL with browser_click, browser_type, or browser_select_option")

    except ValueError as error:
        parser.error(str(error))

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    prompt = load_system_context(profile["context_files"], AGENT_ID)
    try:
        complete, answer = asyncio.run(run_browser(args, origins, prompt))

    except KeyboardInterrupt:
        return 130

    except Exception as error:
        while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
            error = error.exceptions[0]

        if isinstance(error, BrowserError):
            answer = str(error)
        elif isinstance(error, APIError):
            answer = f"Model endpoint request failed ({type(error).__name__}). Check the endpoint and model ID."
        else:
            answer = f"Browser session failed ({type(error).__name__}). Check Node.js, Playwright Chromium, and the MCP installation."

        logger.error("Browser task stopped (%s)", type(error).__name__)
        complete = False

    safe_answer = "".join(character for character in answer if character.isprintable() or character in "\n\t")
    print(safe_answer, file=sys.stdout if complete else sys.stderr)
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
