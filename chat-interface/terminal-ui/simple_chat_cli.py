"""Chat with the active model from a single terminal input box."""

import asyncio
from contextlib import ExitStack
from functools import lru_cache, partial
from io import StringIO
import logging
from pathlib import Path
import queue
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
from rich.panel import Panel
from rich.spinner import Spinner
from rich.text import Text

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from command_handler import MODEL_SETUP_REQUIRED, bind_model_picker, handle_command, open_inline_models
from config import RUNTIME_DIR, load_model_config
from frontier_logging import frontier_queue, latest_frontier_line
from logger import attach_cli_frontier_handler
from model_config import ModelPicker
from remote_model_runner import stop_model
from services.agent_runtime import RuntimeWrapper, invoke_runtime


def format_error(error: Exception, log_path: Path) -> Text:
    return Text(f"{type(error).__name__}: {error}\nSee {log_path} for details.", style="red")


def run_interactive(
    runtime: RuntimeWrapper,
    console: Console,
    log_path: Path,
    picker: ModelPicker,
    app_holder: dict[str, Application],
) -> None:
    """Keep the transcript and input anchored to the bottom of the terminal."""
    transcript: list[Text | Markdown] = []
    visible_bottom: int | None = None
    model_panel: Panel | None = None
    pipeline_config = picker.config
    busy = False
    spinner = Spinner("dots", text="working...")

    @lru_cache(maxsize=1)
    def render_transcript(width: int, message_count: int) -> tuple[ANSI, int]:
        output = StringIO()
        display = Console(file=output, width=width, force_terminal=True, color_system=console.color_system)
        for entry in transcript[:message_count]:
            display.print(entry)

        if model_panel is not None:
            display.print(model_panel)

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
        global latest_frontier_line
        nonlocal runtime, busy, visible_bottom, pipeline_config
        animation = app.create_background_task(animate())
        try:
            if runtime.runtime is not None and picker.config != pipeline_config:
                from services.haystack_factory import main_agent_pipeline

                runtime.runtime.pipeline = await asyncio.to_thread(main_agent_pipeline)

            pipeline_config = picker.config
            runtime = await asyncio.to_thread(invoke_runtime, message, runtime)

        except Exception as error:
            transcript.append(format_error(error, log_path))

        else:
            transcript.append(Markdown(runtime.reply or ""))

        finally:
            animation.cancel()
            latest_frontier_line = ""
            visible_bottom = None
            busy = False
            app.invalidate()

    def show(entry: Text) -> None:
        nonlocal visible_bottom
        transcript.append(entry)
        visible_bottom = None

    def clear_view() -> None:
        transcript.clear()
        render_transcript.cache_clear()

    def set_busy(value: bool) -> None:
        nonlocal busy
        busy = value
        app.invalidate()

    def update_model_panel(panel: Panel | None) -> None:
        nonlocal model_panel, visible_bottom
        model_panel = panel
        visible_bottom = None
        render_transcript.cache_clear()
        app.invalidate()

    def open_models() -> None:
        update_model_panel(picker.open())

    def submit(buffer: Buffer) -> bool:
        if busy or picker.visible:
            return False

        message = buffer.text
        update_model_panel(None)
        outcome = handle_command(message, runtime, picker, show, open_models, clear_view)
        if outcome == "quit":
            app.exit()
        elif outcome == "prompt":
            if picker.config is None:
                show(Text(MODEL_SETUP_REQUIRED, style="yellow"))
            else:
                show(Text.assemble(("› ", "bold cyan"), message))
                set_busy(True)
                app.create_background_task(reply(message))

        return False

    def working_status() -> list[tuple[str, str]]:
        global latest_frontier_line
        while not frontier_queue.empty():
            try:
                latest_frontier_line = frontier_queue.get_nowait()
            except queue.Empty:
                break

        status_text = f" {spinner.render(monotonic())}"
        if latest_frontier_line:
            status_text = f"{status_text}  {latest_frontier_line}"
        return [("ansicyan", status_text)]

    input_box = TextArea(
        multiline=False,
        wrap_lines=False,
        height=1,
        prompt=" › ",
        history=InMemoryHistory(),
        accept_handler=submit,
        read_only=Condition(lambda: busy or picker.visible),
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
            ConditionalContainer(transcript_window, filter=Condition(lambda: bool(transcript) or model_panel is not None)),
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
    app_holder["app"] = app
    bind_model_picker(keys, log_path, picker, update_model_panel, set_busy, app.create_background_task)

    with patch_stdout():
        app.run()

    for entry in transcript:
        console.print(entry)


def run_piped(runtime: RuntimeWrapper, console: Console, log_path: Path, picker: ModelPicker) -> None:
    """Send each line from standard input through the same chat session."""
    open_models = partial(open_inline_models, console, log_path, picker, False)

    def clear_view() -> None:
        if console.is_terminal:
            console.clear()

    while True:
        message = input()
        outcome = handle_command(message, runtime, picker, console.print, open_models, clear_view)
        if outcome == "quit":
            return
        if outcome == "handled":
            continue
        if picker.config is None:
            console.print(Text(MODEL_SETUP_REQUIRED, style="yellow"))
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
    session_dir = RUNTIME_DIR / str(uuid4())
    session_dir.mkdir(mode=0o700, parents=True)
    log_path = session_dir / "run.log"
    runtime = RuntimeWrapper(session_id=session_dir.name)
    console = Console()
    picker = ModelPicker()
    try:
        picker.apply_config(load_model_config())

    except FileNotFoundError:
        pass

    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal
    app_holder: dict[str, Application] = {}

    with ExitStack() as cleanup:
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        cleanup.callback(handler.close)
        for name in ("app.agent_runtime", "haystack"):
            target_logger = logging.getLogger(name)
            cleanup.callback(target_logger.setLevel, target_logger.level)
            target_logger.setLevel(logging.INFO)
            target_logger.addHandler(handler)
            cleanup.callback(target_logger.removeHandler, handler)

        if interactive:
            frontier_handler = attach_cli_frontier_handler(app_holder)
            cleanup.callback(frontier_handler.close)
            for name in ("app.agent_runtime", "haystack"):
                cleanup.callback(logging.getLogger(name).removeHandler, frontier_handler)

        cleanup.callback(stop_model)
        try:
            if interactive:
                run_interactive(runtime, console, log_path, picker, app_holder)
            else:
                run_piped(runtime, console, log_path, picker)

        except (EOFError, KeyboardInterrupt):
            return


if __name__ == "__main__":
    main()