"""Chat with the active model from a single terminal input box."""

import asyncio
from contextlib import ExitStack
from functools import lru_cache
from io import StringIO
import logging
from pathlib import Path
import sys
from time import monotonic
from uuid import uuid4

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import ConditionalContainer, FormattedTextControl, HSplit, Layout, VerticalAlign, Window
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Frame, TextArea
from rich.console import Console
from rich.markdown import Markdown
from rich.spinner import Spinner
from rich.text import Text

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services import PROJECT_ROOT
from services.agent_runtime import RuntimeWrapper, invoke_runtime


def format_error(error: Exception, log_path: Path) -> Text:
    return Text(f"{type(error).__name__}: {error}\nSee {log_path} for details.", style="red")


def run_interactive(runtime: RuntimeWrapper, console: Console, log_path: Path) -> None:
    """Keep the transcript and input anchored to the bottom of the terminal."""
    transcript: list[Text | Markdown] = []
    visible_bottom: int | None = None
    busy = False
    spinner = Spinner("dots", text="working...")

    @lru_cache(maxsize=1)
    def render_transcript(width: int, message_count: int) -> tuple[ANSI, int]:
        output = StringIO()
        display = Console(file=output, width=width, force_terminal=True, color_system=console.color_system)
        for entry in transcript[:message_count]:
            display.print(entry)

        rendered = output.getvalue().rstrip("\n")

        return ANSI(rendered), rendered.count("\n")

    def transcript_cursor() -> Point:
        _, last_line = render_transcript(app.output.get_size().columns, len(transcript))
        row = last_line if visible_bottom is None else min(visible_bottom, last_line)

        return Point(x=0, y=row)

    async def animate() -> None:
        while busy:
            app.invalidate()
            await asyncio.sleep(spinner.interval / 1000)

    async def reply(message: str) -> None:
        nonlocal runtime, busy, visible_bottom
        animation = app.create_background_task(animate())
        try:
            runtime = await asyncio.to_thread(invoke_runtime, message, runtime)

        except Exception as error:
            transcript.append(format_error(error, log_path))

        else:
            transcript.append(Markdown(runtime.reply or ""))

        finally:
            animation.cancel()
            visible_bottom = None
            busy = False
            app.invalidate()

    def submit(buffer: Buffer) -> bool:
        nonlocal busy, visible_bottom
        message = buffer.text
        if not busy and message.strip():
            transcript.append(Text.assemble(("› ", "bold cyan"), message))
            visible_bottom = None
            busy = True
            app.create_background_task(reply(message))

        return False

    def working_status() -> list[tuple[str, str]]:
        return [("ansicyan", f" {spinner.render(monotonic())}")]

    input_box = TextArea(
        multiline=False,
        wrap_lines=False,
        height=1,
        prompt=" › ",
        history=InMemoryHistory(),
        accept_handler=submit,
        read_only=Condition(lambda: busy),
    )
    transcript_window = Window(
        FormattedTextControl(
            lambda: render_transcript(app.output.get_size().columns, len(transcript))[0],
            get_cursor_position=transcript_cursor,
            show_cursor=False,
        ),
        dont_extend_height=True,
        wrap_lines=False,
    )
    keys = KeyBindings()

    @keys.add("c-d", filter=Condition(lambda: not input_box.text))
    @keys.add("c-c")
    def exit_chat(event: KeyPressEvent) -> None:
        event.app.exit()

    @keys.add("pageup")
    @keys.add("pagedown")
    def scroll_transcript(event: KeyPressEvent) -> None:
        nonlocal visible_bottom
        info = transcript_window.render_info
        if info is None:
            return

        direction = -1 if event.key_sequence[-1].key == Keys.PageUp else 1
        last_page = max(0, info.ui_content.line_count - info.window_height)
        page_step = max(1, info.window_height - 1)
        next_page = min(last_page, max(0, info.vertical_scroll + direction * page_step))
        transcript_window.vertical_scroll = next_page
        visible_bottom = None if next_page == last_page else next_page + info.window_height - 1

    screen = HSplit(
        [
            ConditionalContainer(transcript_window, filter=Condition(lambda: bool(transcript))),
            ConditionalContainer(
                Window(FormattedTextControl(working_status, show_cursor=False), height=1),
                filter=Condition(lambda: busy),
            ),
            Frame(input_box, title="Your prompt", height=3),
        ],
        align=VerticalAlign.BOTTOM,
    )
    app = Application(
        layout=Layout(screen, focused_element=input_box),
        key_bindings=keys,
        style=Style.from_dict({
            "frame.border": "ansicyan",
            "frame.label": "ansicyan bold",
            "text-area.prompt": "ansicyan bold",
        }),
        full_screen=True,
    )

    with patch_stdout():
        app.run()

    for entry in transcript:
        console.print(entry)


def run_piped(runtime: RuntimeWrapper, console: Console, log_path: Path) -> None:
    """Send each line from standard input through the same chat session."""
    while True:
        message = input()
        if not message.strip():
            continue

        try:
            with console.status("[bold cyan]working...[/bold cyan]", spinner="dots"):
                runtime = invoke_runtime(message, runtime)

        except Exception as error:
            console.print(format_error(error, log_path))

        else:
            console.print(Markdown(runtime.reply or ""))


def main() -> None:
    """Run one chat session and record runtime diagnostics locally."""
    session_dir = PROJECT_ROOT / ".runtime" / str(uuid4())
    session_dir.mkdir(mode=0o700, parents=True)
    log_path = session_dir / "run.log"
    runtime = RuntimeWrapper(session_id=session_dir.name)
    console = Console()
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal

    with ExitStack() as cleanup:
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        cleanup.callback(handler.close)
        for name in ("agent_runtime", "haystack"):
            logger = logging.getLogger(name)
            cleanup.callback(logger.setLevel, logger.level)
            logger.setLevel(logging.INFO)
            logger.addHandler(handler)
            cleanup.callback(logger.removeHandler, handler)

        try:
            if interactive:
                run_interactive(runtime, console, log_path)
            else:
                run_piped(runtime, console, log_path)

        except (EOFError, KeyboardInterrupt):
            return


if __name__ == "__main__":
    main()
