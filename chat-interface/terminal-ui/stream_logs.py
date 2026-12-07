from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import SEEK_CUR
import logging
from pathlib import Path
from threading import Event, Thread
from typing import BinaryIO

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout import HSplit, Window
from prompt_toolkit.layout.containers import WindowRenderInfo
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from rich.cells import chop_cells

LOG_PANE_HISTORY_LIMIT = 200
SCROLLBAR_WIDTH = 1
POLL_INTERVAL_SECONDS = 0.2
logger = logging.getLogger(f"haystack.{__name__}")


def _read_lines(stream: BinaryIO, stop: Event) -> list[str]:
    lines: deque[str] = deque(maxlen=LOG_PANE_HISTORY_LIMIT)
    while not stop.is_set() and (line := stream.readline()):
        if not line.endswith(b"\n"):
            # The writer may still be filling this line.
            stream.seek(-len(line), SEEK_CUR)
            break

        lines.append(line.decode("utf-8", errors="replace").rstrip("\r\n"))

    return list(lines)


@contextmanager
def follow_log_panel(path: Path, on_lines: Callable[[list[str]], None]) -> Iterator[None]:
    """Follow one run log and deliver batches from a worker thread."""
    stop = Event()

    def follow() -> None:
        try:
            with path.open("rb") as stream:
                while not stop.is_set():
                    lines = _read_lines(stream, stop)
                    if lines:
                        on_lines(lines)

                    stop.wait(POLL_INTERVAL_SECONDS)

        except OSError as error:
            logger.warning("Full-screen log follow failed for %s: %s", path, error)
            on_lines([f"ERROR Could not follow the log file. {error}"])

    worker = Thread(target=follow, name="terminal-log-follower")
    worker.start()
    try:
        yield

    finally:
        stop.set()
        worker.join()


class LogScrollbar(ScrollbarMargin):
    """Draw a scrollbar only while the log content exceeds the window."""

    def create_margin(self, window_render_info: WindowRenderInfo, width: int, height: int) -> StyleAndTextTuples:
        if window_render_info.content_height <= window_render_info.window_height:
            return []

        return super().create_margin(window_render_info, width, height)


def create_log_panel(
    path: Path, lines: deque[str], get_width: Callable[[], int]
) -> tuple[HSplit, Callable[[int], None]]:
    """Create a bottom-aligned log pane that follows the latest entry."""
    visible_bottom: int | None = None
    cached_key = None
    cached_content: StyleAndTextTuples = []

    def log_content() -> StyleAndTextTuples:
        nonlocal cached_key, cached_content
        width = get_width()
        key = tuple(lines), width, visible_bottom
        if key == cached_key:
            return cached_content

        columns = max(1, width - SCROLLBAR_WIDTH)
        rows = []
        for line in lines or ["Waiting for log output…"]:
            rows.extend(chop_cells(line, columns) or [""])

        last_row = len(rows) - 1 if visible_bottom is None else min(visible_bottom, len(rows) - 1)
        above = "\n".join([*rows[:last_row], ""])

        cached_key = key
        cached_content = [
            ("", above),
            ("[SetCursorPosition]", ""),
            ("", "\n".join(rows[last_row:])),
        ]

        return cached_content

    body = Window(
        FormattedTextControl(log_content, show_cursor=False),
        right_margins=[LogScrollbar()],
        dont_extend_height=True,
    )

    def scroll(pages: int) -> None:
        nonlocal visible_bottom
        info = body.render_info
        if info is None or info.content_height <= info.window_height:
            return

        last_page = info.content_height - info.window_height
        page_step = max(1, info.window_height - 1)
        current_top = last_page if visible_bottom is None else max(0, visible_bottom - info.window_height + 1)
        top = max(0, min(last_page, current_top + pages * page_step))
        body.vertical_scroll = top
        visible_bottom = None if top == last_page else top + info.window_height - 1

    def title() -> str:
        return f" Live logs · Shift+PgUp/PgDn\n {path.parent.name}/{path.name}"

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
