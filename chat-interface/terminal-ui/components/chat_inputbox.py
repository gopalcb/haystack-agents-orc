"""Build the padded chat prompt and draw its terminal caret."""

from collections.abc import Callable
from time import monotonic

from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples, fragment_list_to_text
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.layout import BufferControl, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import UIContent
from prompt_toolkit.layout.screen import Char
from prompt_toolkit.layout.utils import explode_text_fragments
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import Frame

FRAME_BORDER_WIDTH = 1
CARET_REFRESH_INTERVAL = 0.1
PROMPT_STYLE = Style.from_dict({
    "frame.border": "ansicyan",
    "frame.label": "ansicyan bold",
    "prompt.caret": "#ffbf47",
    "prompt.caret.text": "bg:#ffbf47 #000000 underline",
})


class _PromptContent(UIContent):
    def get_height_for_line(self, lineno, width, get_line_prefix, slice_stop=None) -> int:
        if width <= 0:
            return super().get_height_for_line(lineno, width, get_line_prefix, slice_stop)

        # Include the caret cell when the window measures how far to scroll.
        line = fragment_list_to_text(self.get_line(lineno))
        if slice_stop is not None:
            line = line[:slice_stop + 1]

        rows, column = 1, 0
        for character in line:
            cells = get_cwidth(Char.display_mappings.get(character, character))
            if column + cells > width:
                rows += 1
                column = 0

            column += cells

        return rows


class _PromptControl(BufferControl):
    def create_content(self, width: int, height: int, preview_search: bool = False) -> UIContent:
        content = super().create_content(width, height, preview_search)
        caret = content.cursor_position
        caret_visible = monotonic() % 1 < 0.5

        def draw_line(row: int) -> StyleAndTextTuples:
            fragments = content.get_line(row)
            if row != caret.y or not caret_visible:
                return fragments

            cells = explode_text_fragments(fragments)
            style, character, *rest = cells[caret.x]
            if character == " ":
                cells[caret.x] = (f"{style} class:prompt.caret", "▂", *rest)
            else:
                cells[caret.x] = (f"{style} class:prompt.caret.text", character, *rest)

            return cells

        return _PromptContent(draw_line, content.line_count, caret, content.menu_position, show_cursor=False)


class ChatInputBox:
    def __init__(self, submit: Callable[[Buffer], bool], read_only: Callable[[], bool]) -> None:
        self.buffer = Buffer(
            multiline=False,
            history=InMemoryHistory(),
            accept_handler=submit,
            read_only=Condition(read_only),
        )
        self.window = Window(_PromptControl(self.buffer), height=2, wrap_lines=True, style="class:text-area")
        input_padding = 2
        input_area = HSplit(
            [
                Window(height=1),
                VSplit([Window(width=input_padding), self.window, Window(width=input_padding)]),
            ]
        )
        self.container = Frame(input_area, title="Submit your request", height=5)
