import asyncio
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import SEEK_CUR, StringIO
import json
import logging
from pathlib import Path
import re
from threading import Event, Thread
from typing import BinaryIO

from haystack.dataclasses import ChatMessage
from prompt_toolkit.formatted_text import ANSI, StyleAndTextTuples, to_formatted_text
from prompt_toolkit.layout import HSplit, Window
from prompt_toolkit.layout.containers import WindowRenderInfo
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from rich.cells import chop_cells
from rich.console import Console
from rich.text import Text

from services.chat_activity import ActivityEvent, ModelUsage


RECENT_LOG_LIMIT = 20
LOG_PANE_HISTORY_LIMIT = 200
SCROLLBAR_WIDTH = 1
POLL_INTERVAL_SECONDS = 0.2
TURN_END_MESSAGE = "Terminal chat turn ended"
LOG_PREFIX = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s*[|-]\s*)?"
    r"(?P<level>DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)\b\s*(?:[|:-]\s*)?"
)
LEVEL_COLORS = {
    "DEBUG": "blue",
    "INFO": "green",
    "WARNING": "yellow",
    "WARN": "yellow",
    "ERROR": "red",
    "CRITICAL": "red",
    "FATAL": "red",
}
HAYSTACK_SOURCE = re.compile(r"haystack(?:\.[\w-]+)*(?=[:\s|]|$)")
DIGITS = re.compile(r"\d+")
QUOTED_TEXT = re.compile(r'''"(?:\\.|[^"\\])*"|(?<!\w)'(?:\\.|[^'\\])*'(?!\w)''')
PUNCTUATION_COLORS = {"|": "bright_blue", "-": "yellow", ".": "bright_black"}
MLX_PROGRESS = re.compile(r"Prompt processing progress: (\d+)/(\d+)$")
HTTP_ACCESS = re.compile(r'^\S+ - - \[.+?\] "[^"]+" (\d{3})\b')
PROMPT_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
AGENT_LABELS = {"router": "Router", "sqlite_agent": "SQLite agent", "github_agent": "GitHub agent"}
ALERT_LEVELS = {"WARNING", "WARN", "ERROR", "CRITICAL", "FATAL"}
logger = logging.getLogger("haystack.terminal_logs")


def format_log_line(raw_line: str, preserve_timestamp: bool = False) -> Text:
    """Format one record for display, leaving the saved log untouched."""
    line = Text.from_ansi(raw_line).plain.expandtabs()
    header = LOG_PREFIX.match(line)
    if header:
        level = header["level"]
        body = line[header.end():]
        display = Text()
        if preserve_timestamp:
            display.append(line[:header.start("level")], style="dim")

        display.append(level, style=f"bold {LEVEL_COLORS[level]}")
        if body:
            separator = line[header.end("level"):header.end()] if preserve_timestamp else " "
            display.append(separator)
            start = len(display)
            display.append(body)
            source = HAYSTACK_SOURCE.match(body)
            if source:
                display.stylize("magenta", start, start + source.end())
    else:
        display = Text(line)

    for quoted in QUOTED_TEXT.finditer(display.plain):
        display.stylize("bright_green", quoted.start(), quoted.end())

    for digits in DIGITS.finditer(display.plain):
        display.stylize("cyan", digits.start(), digits.end())

    for position, character in enumerate(display.plain):
        if character in PUNCTUATION_COLORS:
            display.stylize(PUNCTUATION_COLORS[character], position, position + 1)

    return display


def format_log_lines(lines: list[str], preserve_timestamp: bool = False) -> Text:
    return Text("\n").join(format_log_line(line, preserve_timestamp) for line in lines)


def agent_label(name: str) -> str:
    return AGENT_LABELS.get(name, name.replace("_", " ").capitalize())


def format_prompt(agent: str, messages: tuple[ChatMessage, ...]) -> tuple[Text, ...]:
    rows = [Text(f"{agent_label(agent)} · {len(messages)} messages", style="bold cyan")]
    for message in messages:
        role = message.role.value.capitalize()
        if message.tool_call_results:
            role += f" · {message.tool_call_results[0].origin.tool_name}"

        rows.append(Text(role, style="bold magenta"))
        for body in message.texts:
            rows.append(Text(PROMPT_CONTROLS.sub("", body).expandtabs()))

        for call in message.tool_calls:
            rows.append(Text(f"{call.tool_name} {json.dumps(call.arguments, ensure_ascii=True, default=str)}"))

        for result in message.tool_call_results:
            body = result.result if isinstance(result.result, str) else json.dumps(result.result, default=str)
            rows.append(Text(PROMPT_CONTROLS.sub("", body).expandtabs()))

    return tuple(rows)


class ActivityTimeline:
    """Keep the display state for recent turns and the latest model request."""

    def __init__(self) -> None:
        self.rows: OrderedDict[object, Text | str] = OrderedDict()
        self.turn = 0
        self.active = False
        self.model_active = False
        self.progress: Text | None = None
        self.sqlite_calls = 0
        self.warnings = 0
        self.errors = 0
        self.model_usage: list[ModelUsage] = []
        self.router_tokens: int | None = None
        self.context_cleared = False
        self.traceback_key: object | None = None
        self.prompt: tuple[str, tuple[ChatMessage, ...]] | None = None
        self.prompt_details: tuple[Text, ...] | None = None

    def add_row(self, row: Text | str, key: object | None = None) -> None:
        self.rows[key if key is not None else object()] = row
        if len(self.rows) > LOG_PANE_HISTORY_LIMIT:
            self.rows.popitem(last=False)

    def start(self) -> None:
        self.turn += 1
        self.active = True
        self.sqlite_calls = self.warnings = self.errors = 0
        self.model_usage.clear()
        self.router_tokens = None
        self.context_cleared = False
        self.clear_prompt()
        self.add_row(Text(f"── Turn {self.turn} ──", style="bold cyan"))
        self.progress = Text("  Preparing model", style="dim cyan")

    def finish(self, elapsed: float, failed: bool, context_limit: int | None = None) -> None:
        self.active = self.model_active = False
        self.progress = None
        status = "✗ Turn failed" if failed else "✓ Reply ready"
        self.add_row(Text(f"{status} · {elapsed:.1f} s", style="bold red" if failed else "bold green"))
        calls = len(self.model_usage)
        summary = f"{calls} model call" + ("" if calls == 1 else "s")
        summary += f" · {self.sqlite_calls} SQLite call" + ("" if self.sqlite_calls == 1 else "s")
        summary += f" · {self.warnings} warning" + ("" if self.warnings == 1 else "s")
        if self.errors:
            summary += f" · {self.errors} error" + ("" if self.errors == 1 else "s")

        self.add_row(Text(f"  {summary}", style="dim"))
        self._summarize_usage(context_limit)
        self.add_row(TURN_END_MESSAGE)

    def _summarize_usage(self, context_limit: int | None) -> None:
        totals = [usage.total for usage in self.model_usage if usage.total is not None]
        tokens = "unavailable"
        if totals:
            tokens = f"{sum(totals):,} total"
            if len(totals) < len(self.model_usage):
                tokens += " (partial)"
            else:
                inputs = [usage.prompt for usage in self.model_usage if usage.prompt is not None]
                outputs = [usage.completion for usage in self.model_usage if usage.completion is not None]
                if len(inputs) == len(outputs) == len(totals):
                    tokens += f" · {sum(inputs):,} in / {sum(outputs):,} out"

        context = "unavailable"
        if self.context_cleared:
            context = "cleared"
        elif self.router_tokens is not None:
            context = f"{self.router_tokens:,} tokens"
            if context_limit:
                context = f"{self.router_tokens:,} / {context_limit:,} ({self.router_tokens / context_limit:.2%})"

        self.add_row(Text(f"  Turn tokens · {tokens}", style="cyan"))
        self.add_row(Text(f"  Router context · {context}", style="cyan"))

    def clear_prompt(self) -> None:
        self.prompt = self.prompt_details = None

    def record(self, event: ActivityEvent) -> None:
        indent = "  " * event.depth
        if event.kind == "model":
            self.model_active = True
            self.prompt = event.name, event.messages
            self.prompt_details = None
            latest = event.messages[-1] if event.messages else None
            task = "Processing prompt" if event.name == "router" else "Processing delegated task"
            if latest and latest.is_from("tool"):
                task = "Reading tool results"

            row = Text(indent)
            row.append(agent_label(event.name), style="bold magenta")
            row.append(f" · {task}")
            if latest and latest.text and latest.is_from("user"):
                preview = " ".join(PROMPT_CONTROLS.sub("", latest.text).split())
                if len(preview) > 120:
                    preview = preview[:119] + "…"

                row.append(f"\n{indent}  “{preview}”", style="bright_green")

            self.add_row(row)
            self.progress = Text("  MLX · Waiting for model…", style="dim cyan")
        elif event.kind == "model_done":
            self.model_active = False
            self.progress = None
            if self.active:
                self.model_usage.append(event.usage)
                if event.name == "router":
                    self.router_tokens = event.usage.total
        elif event.kind in {"tool_start", "tool_done"}:
            if event.kind == "tool_start" and event.name == "run_query":
                self.sqlite_calls += 1
            elif event.kind == "tool_done" and event.depth == 0 and event.name == "reset_conversation" and not event.failed:
                self.context_cleared = True

            name = "SQLite · run_query" if event.name == "run_query" else event.name
            if event.depth == 0 and event.name.endswith("_agent"):
                name = f"Router → {agent_label(event.name)}"

            row = Text(indent)
            row.append(name, style="bold magenta")
            if event.kind == "tool_start":
                row.append(" · running…", style="dim")
            else:
                elapsed = f"{event.elapsed * 1000:.0f} ms" if event.elapsed < 1 else f"{event.elapsed:.1f} s"
                detail = event.detail or ("failed" if event.failed else "")
                if detail:
                    row.append(f" · {detail}", style="red" if event.failed else "")

                row.append(f" · {elapsed}", style="cyan")

            if event.key in self.rows or event.kind == "tool_start":
                self.add_row(row, event.key)

    def read_logs(self, lines: list[str]) -> None:
        for raw in lines:
            line = Text.from_ansi(raw).plain
            header = LOG_PREFIX.match(line)
            body = line[header.end():] if header else line
            count = MLX_PROGRESS.fullmatch(body)
            access = HTTP_ACCESS.match(body)
            if header or count or access:
                self.traceback_key = None
            elif line.lstrip(" +").startswith(("Traceback (most recent call last):", "Exception Group Traceback")):
                if self.traceback_key is None:
                    self.traceback_key = object()

            if self.traceback_key is not None:
                previous = self.rows.get(self.traceback_key)
                trace = previous.copy().append("\n") if isinstance(previous, Text) else Text(style="red")
                self.add_row(trace.append(line), self.traceback_key)
                continue

            if count and self.model_active:
                done, total = map(int, count.groups())
                self.progress = Text(f"  MLX · Preparing prompt {done}/{total}", style="dim cyan") if done < total else None

            if header and header["level"] in ALERT_LEVELS:
                if HAYSTACK_SOURCE.match(body):
                    body = body.partition(" | ")[2] or body

                level = header["level"]
                self.add_row(format_log_line(f"{level} {body}"))
                if self.active:
                    if level in {"WARNING", "WARN"}:
                        self.warnings += 1
                    else:
                        self.errors += 1
            elif access and int(access[1]) >= 400:
                self.add_row(format_log_line(f"ERROR MLX HTTP {access[1]}"))
                if self.active:
                    self.errors += 1

    def records(self) -> tuple[Text | str, ...]:
        rows = tuple(self.rows.values())

        return (*rows, self.progress) if self.progress is not None else rows

    def prompt_records(self) -> tuple[Text, ...]:
        if self.prompt is None:
            return (Text("No model request to display.", style="dim"),)

        if self.prompt_details is None:
            self.prompt_details = format_prompt(*self.prompt)

        return self.prompt_details


def _read_recent_lines(stream: BinaryIO, limit: int | None = RECENT_LOG_LIMIT) -> list[str]:
    lines: deque[str] = deque(maxlen=limit)
    while line := stream.readline():
        if not line.endswith(b"\n"):
            # The writer may still be filling this line.
            stream.seek(-len(line), SEEK_CUR)
            break

        lines.append(line.decode("utf-8", errors="replace").rstrip("\r\n"))

    return list(lines)


def _follow_log(stream: BinaryIO, stopped: Event, on_lines: Callable[[list[str]], None]) -> None:
    with stream:
        try:
            while True:
                stopped.wait(POLL_INTERVAL_SECONDS)
                lines = _read_recent_lines(stream)
                if lines:
                    on_lines(lines)

                if stopped.is_set():
                    break

        except OSError as error:
            logger.warning("Inline log follow failed: %s", error)
            on_lines([f"Could not follow the log file. {error}"])


def start_log_stream(path: Path, on_lines: Callable[[list[str]], None]) -> Callable[[], None] | None:
    """Show recent lines and follow file appends until the returned callback is called."""
    try:
        stream = path.open("rb")

    except OSError as error:
        logger.warning("Could not open terminal log stream at %s: %s", path, error)
        on_lines([f"Could not open the log file. {error}"])

        return None

    try:
        on_lines(_read_recent_lines(stream))
        stopped = Event()
        follower = Thread(target=_follow_log, args=(stream, stopped, on_lines), daemon=True)
        follower.start()
        logger.debug("Inline log stream opened")

    except BaseException:
        stream.close()
        logger.exception("Could not start streaming %s", path)
        raise

    def stop() -> None:
        stopped.set()
        follower.join()
        logger.debug("Inline log stream closed")

    return stop


@contextmanager
def open_log_tail(path: Path, on_lines: Callable[[list[str]], None]) -> Iterator[Callable[[], bool]]:
    """Share one file cursor between polling and activity events on the UI thread."""
    try:
        stream = path.open("rb")

    except OSError as error:
        logger.warning("Full-screen log follow failed for %s: %s", path, error)
        on_lines([f"ERROR Could not follow the log file. {error}"])
        yield lambda: False
        return

    def read_updates() -> bool:
        if stream.closed:
            return False

        try:
            lines = _read_recent_lines(stream, limit=None)

        except OSError as error:
            logger.warning("Full-screen log read failed for %s: %s", path, error)
            lines = [f"ERROR Could not read the log file. {error}"]
            stream.close()

        if lines:
            on_lines(lines)

        return bool(lines)

    with stream:
        yield read_updates


async def follow_log_panel(read_updates: Callable[[], bool], invalidate: Callable[[], None]) -> None:
    """Refresh the pane as lines are appended to the run log."""
    while True:
        if read_updates():
            invalidate()

        await asyncio.sleep(POLL_INTERVAL_SECONDS)


class LogScrollbar(ScrollbarMargin):
    """Draw a scrollbar only while the log content exceeds the window."""

    def create_margin(self, window_render_info: WindowRenderInfo, width: int, height: int) -> StyleAndTextTuples:
        if window_render_info.content_height <= window_render_info.window_height:
            return []

        return super().create_margin(window_render_info, width, height)


def create_log_panel(
    path: Path, lines: deque[str], get_width: Callable[[], int],
    get_view: Callable[[], tuple[str, tuple[Text | str, ...]]] | None = None
) -> tuple[HSplit, Callable[[int | None], None]]:
    """Create a bottom-aligned log pane that follows the latest entry."""
    visible_bottom: int | None = None
    cached_key = None
    cached_content: StyleAndTextTuples = []

    def log_content() -> StyleAndTextTuples:
        nonlocal cached_key, cached_content
        mode, records = get_view() if get_view else ("Live logs", tuple(lines))
        width = get_width()
        key = mode, records, width, visible_bottom
        if key == cached_key:
            return cached_content

        columns = max(1, width - SCROLLBAR_WIDTH)
        output = StringIO()
        # Prompt Toolkit applies the terminal's color policy when drawing these fragments.
        display = Console(file=output, width=columns, force_terminal=True, color_system="standard", no_color=False)
        rows: list[Text] = []
        empty = "Send a message to see activity." if mode == "Activity" else "Waiting for log output…"
        for line in records or (Text(empty, style="dim"),):
            if isinstance(line, Text):
                rows.extend(line.wrap(display, columns, overflow="fold"))
                continue

            if mode != "Raw logs" and (line == TURN_END_MESSAGE or line.endswith(f" | {TURN_END_MESSAGE}")):
                rows.append(Text("─" * columns, style="dim cyan"))
                continue

            record = format_log_line(line, preserve_timestamp=mode == "Raw logs")
            offset = 0
            for chunk in chop_cells(record.plain, columns) or [""]:
                end = offset + len(chunk)
                rows.append(record[offset:end])
                offset = end

        # Anchor to a displayed row so part of a wrapped entry can scroll off the top.
        last_row = len(rows) - 1 if visible_bottom is None else min(visible_bottom, len(rows) - 1)
        if last_row:
            display.print(Text("\n").join(rows[:last_row]), soft_wrap=True)

        anchor_offset = output.tell()
        display.print(Text("\n").join(rows[last_row:]), end="", soft_wrap=True)
        rendered = output.getvalue()

        cached_key = key
        cached_content = [
            *to_formatted_text(ANSI(rendered[:anchor_offset])),
            ("[SetCursorPosition]", ""),
            *to_formatted_text(ANSI(rendered[anchor_offset:])),
        ]

        return cached_content

    body = Window(
        FormattedTextControl(log_content, show_cursor=False),
        right_margins=[LogScrollbar()],
        dont_extend_height=True,
    )

    def scroll(pages: int | None) -> None:
        nonlocal visible_bottom
        if pages is None:
            visible_bottom = 0 if get_view and get_view()[0] == "Model prompt" else None
            body.vertical_scroll = 0
            return

        info = body.render_info
        if info is None or info.content_height <= info.window_height:
            return

        last_page = info.content_height - info.window_height
        page_step = max(1, info.window_height - 1)
        current_top = last_page if visible_bottom is None else max(0, visible_bottom - info.window_height + 1)
        top = max(0, min(last_page, current_top + pages * page_step))
        body.vertical_scroll = top
        follow_bottom = top == last_page and (not get_view or get_view()[0] != "Model prompt")
        visible_bottom = None if follow_bottom else top + info.window_height - 1

    def title() -> str:
        mode = get_view()[0] if get_view else "Live logs"

        return f" {mode} · Shift+PgUp/PgDn\n ../logs/{path.name}"

    pane = HSplit(
        [
            Window(
                FormattedTextControl(title),
                height=Dimension(min=2),
                wrap_lines=True,
                dont_extend_height=True,
            ),
            Window(height=1, char="─", style="class:frame.border"),
            Window(height=Dimension(min=0, preferred=0)),
            body,
        ]
    )

    return pane, scroll
