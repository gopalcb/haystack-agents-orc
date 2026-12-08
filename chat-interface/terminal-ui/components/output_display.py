"""Render the terminal transcript and manage its scroll position."""

from collections.abc import Callable
from functools import lru_cache
from io import StringIO
import logging
from pathlib import Path
from queue import Empty

from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import ConditionalContainer, FormattedTextControl, Window
from rich.console import Console, RenderableType
from rich.rule import Rule
from rich.text import Text

from app_logging.frontier_logging import frontier_queue


def format_error(error: Exception, log_path: Path) -> Text:
    return Text(f"{type(error).__name__}: {error}\nSee {log_path} for details.", style="red")


def format_context_usage(usage: str) -> Text:
    return Text(usage, style="magenta")


class OutputDisplay:
    def __init__(self, console: Console, get_width: Callable[[], int]) -> None:
        self._console = console
        self._get_width = get_width
        self._entries: list[RenderableType] = []
        self._session_id: str | None = None
        self._session_entries: dict[str, list[RenderableType]] = {}
        self._visible_bottom: int | None = None
        self._command: RenderableType | None = None
        self._render_transcript = lru_cache(maxsize=1)(self._render)
        self._window = Window(
            FormattedTextControl(self._content, get_cursor_position=self._cursor, show_cursor=False),
            dont_extend_height=True,
            wrap_lines=False,
        )
        self.container = ConditionalContainer(
            self._window, filter=Condition(lambda: bool(self._entries) or self._command is not None)
        )

    def _render(self, width: int, message_count: int) -> tuple[ANSI, int]:
        output = StringIO()
        display = Console(file=output, width=max(1, width), force_terminal=True, color_system=self._console.color_system)
        for entry in self._entries[:message_count]:
            display.print(entry)

        if self._command is not None:
            display.print(self._command)

        rendered = output.getvalue().removesuffix("\n")

        return ANSI(rendered), rendered.count("\n")

    def _content(self) -> ANSI:
        return self._render_transcript(self._get_width(), len(self._entries))[0]

    def _cursor(self) -> Point:
        _, last_line = self._render_transcript(self._get_width(), len(self._entries))
        row = last_line if self._visible_bottom is None else min(self._visible_bottom, last_line)

        return Point(x=0, y=row)

    def follow_latest(self) -> None:
        self._visible_bottom = None

    def append(self, entry: RenderableType) -> None:
        self._entries.append(entry)

    def drain_frontier_logs(self) -> None:
        while True:
            try:
                level, message = frontier_queue.get_nowait()

            except Empty:
                return

            is_error = level >= logging.ERROR or message.startswith("✘ ERROR:")
            style = "red" if is_error else "cyan"
            self.append(Text(f"{message}\n", style=style))

    def show(self, entry: RenderableType) -> None:
        self.append(entry)
        self.follow_latest()

    def show_prompt(self, message: str) -> None:
        self.show(Text.assemble(("› ", "bold cyan"), message, "\n"))

    def finish_turn(self, entry: RenderableType, context_usage: str | None = None) -> None:
        self.append(entry)
        if context_usage is not None:
            self.append(format_context_usage(context_usage))

        self.append(Rule())

    def switch_session(self, session_id: str) -> None:
        if self._session_id == session_id:
            return

        if self._session_id is not None:
            self._session_entries[self._session_id] = self._entries

        self._session_id = session_id
        self._entries = self._session_entries.pop(session_id, [])
        self.follow_latest()
        self._render_transcript.cache_clear()

    def update_command(self, content: RenderableType | None) -> None:
        self._command = content
        self.follow_latest()
        self._render_transcript.cache_clear()

    def print_transcript(self) -> None:
        for entry in self._entries:
            self._console.print(entry)

    def bind(self, keys: KeyBindings) -> None:
        @keys.add("pageup")
        @keys.add("pagedown")
        def scroll_transcript(event: KeyPressEvent) -> None:
            info = self._window.render_info
            if info is None:
                return

            direction = -1 if event.key_sequence[-1].key == Keys.PageUp else 1
            last_page = max(0, info.ui_content.line_count - info.window_height)
            page_step = max(1, info.window_height - 1)
            next_page = min(last_page, max(0, info.vertical_scroll + direction * page_step))
            self._window.vertical_scroll = next_page
            self._visible_bottom = None if next_page == last_page else next_page + info.window_height - 1
