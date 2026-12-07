"""Show and refresh the terminal's working indicator."""

import asyncio
from collections.abc import Callable
from time import monotonic

from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout import ConditionalContainer, FormattedTextControl, Window
from rich.spinner import Spinner


class SpinnerComponent:
    def __init__(self) -> None:
        self.active = False
        self._spinner = Spinner("dots", text="working...")
        self.container = ConditionalContainer(
            Window(FormattedTextControl(self._working_status, show_cursor=False), height=1),
            filter=Condition(lambda: self.active),
        )

    def _working_status(self) -> StyleAndTextTuples:
        return [("ansicyan", str(self._spinner.render(monotonic())))]

    async def animate(self, invalidate: Callable[[], None]) -> None:
        while self.active:
            invalidate()
            await asyncio.sleep(self._spinner.interval / 1000)
