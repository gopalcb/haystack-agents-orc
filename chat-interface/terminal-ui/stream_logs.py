import asyncio
from collections import deque
from collections.abc import Callable
from functools import lru_cache
from io import SEEK_CUR, StringIO
import logging
from pathlib import Path
import re
from threading import Event, Thread
from typing import BinaryIO

from prompt_toolkit.formatted_text import ANSI, StyleAndTextTuples, to_formatted_text
from prompt_toolkit.layout import HSplit, Window
from prompt_toolkit.layout.containers import WindowRenderInfo
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from rich.cells import chop_cells
from rich.console import Console
from rich.text import Text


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
logger = logging.getLogger("haystack.terminal_logs")


def format_log_line(raw_line: str) -> Text:
    """Format one record for display, leaving the saved log untouched."""
    line = Text.from_ansi(raw_line).plain.expandtabs()
    header = LOG_PREFIX.match(line)
    if header:
        level = header["level"]
        body = line[header.end():]
        display = Text(level)
        display.stylize(f"bold {LEVEL_COLORS[level]}")
        if body:
            display.append(" ")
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


def format_log_lines(lines: list[str]) -> Text:
    return Text("\n").join(map(format_log_line, lines))


def _read_recent_lines(stream: BinaryIO, limit: int = RECENT_LOG_LIMIT) -> list[str]:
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


async def follow_log_panel(path: Path, lines: deque[str], invalidate: Callable[[], None]) -> None:
    """Refresh the pane as lines are appended to the run log."""
    try:
        with path.open("rb") as stream:
            while True:
                new_lines = _read_recent_lines(stream, LOG_PANE_HISTORY_LIMIT)
                if new_lines:
                    lines.extend(new_lines)
                    invalidate()

                await asyncio.sleep(POLL_INTERVAL_SECONDS)

    except OSError as error:
        logger.warning("Full-screen log follow failed for %s: %s", path, error)
        lines.append(f"Could not follow the log file. {error}")
        invalidate()


class LogScrollbar(ScrollbarMargin):
    """Draw a scrollbar only while the log content exceeds the window."""

    def create_margin(self, window_render_info: WindowRenderInfo, width: int, height: int) -> StyleAndTextTuples:
        if window_render_info.content_height <= window_render_info.window_height:
            return []

        return super().create_margin(window_render_info, width, height)


def create_log_panel(
    path: Path, lines: deque[str], get_width: Callable[[], int]
) -> tuple[HSplit, Callable[[int | None], None]]:
    """Create a bottom-aligned log pane that follows the latest entry."""
    visible_bottom: int | None = None

    @lru_cache(maxsize=1)
    def log_content(width: int, records: tuple[str, ...], bottom: int | None) -> StyleAndTextTuples:
        columns = max(1, width - SCROLLBAR_WIDTH)
        rows: list[Text] = []
        for line in records or ("Waiting for log output…",):
            if line.endswith(f" | {TURN_END_MESSAGE}"):
                rows.append(Text("─" * columns, style="dim cyan"))
                continue

            record = format_log_line(line)
            offset = 0
            for chunk in chop_cells(record.plain, columns) or [""]:
                end = offset + len(chunk)
                rows.append(record[offset:end])
                offset = end

        # Anchor to a displayed row so part of a wrapped entry can scroll off the top.
        output = StringIO()
        # Prompt Toolkit applies the terminal's color policy when drawing these fragments.
        display = Console(file=output, width=columns, force_terminal=True, color_system="standard", no_color=False)
        last_row = len(rows) - 1 if bottom is None else min(bottom, len(rows) - 1)
        if last_row:
            display.print(Text("\n").join(rows[:last_row]), soft_wrap=True)

        anchor_offset = output.tell()
        display.print(Text("\n").join(rows[last_row:]), end="", soft_wrap=True)
        rendered = output.getvalue()

        return [
            *to_formatted_text(ANSI(rendered[:anchor_offset])),
            ("[SetCursorPosition]", ""),
            *to_formatted_text(ANSI(rendered[anchor_offset:])),
        ]

    body = Window(
        FormattedTextControl(lambda: log_content(get_width(), tuple(lines), visible_bottom), show_cursor=False),
        right_margins=[LogScrollbar()],
        dont_extend_height=True,
    )

    def scroll(pages: int | None) -> None:
        nonlocal visible_bottom
        if pages is None:
            visible_bottom = None
            return

        info = body.render_info
        if info is None or info.content_height <= info.window_height:
            return

        last_page = info.content_height - info.window_height
        page_step = max(1, info.window_height - 1)
        top = max(0, min(last_page, info.vertical_scroll + pages * page_step))
        body.vertical_scroll = top
        visible_bottom = None if top == last_page else top + info.window_height - 1

    pane = HSplit(
        [
            Window(
                FormattedTextControl(f" Live logs · Shift+PgUp/PgDn\n ../logs/{path.name}"),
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
