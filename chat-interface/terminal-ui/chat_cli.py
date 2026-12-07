import asyncio
from collections import deque
from contextlib import ExitStack
import json
import logging
import sys
from functools import lru_cache, partial
from io import StringIO
from pathlib import Path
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
from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Frame, TextArea
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.rule import Rule
from rich.spinner import Spinner
from rich.text import Text

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from command_handler import (
    COMMAND_HELP,
    MODEL_SETUP_REQUIRED,
    bind_model_picker,
    handle_command,
    open_inline_models,
)
import model_config
from remote_model_runner import ensure_model_server, stop_model
from stream_logs import LOG_PANE_HISTORY_LIMIT, create_log_panel, follow_log_panel
from config import CONFIG_FILE, RUNTIME_DIR
from services.agent_runtime import RuntimeWrapper, invoke_runtime

CHAT_WIDTH_PERCENT = 60
LOG_DIVIDER_WIDTH = 1
WORKING_TEXT = "working..."
console = Console()
logger = logging.getLogger("haystack.chat_cli")


def submit_prompt(
    message: str, runtime: RuntimeWrapper, log_path: Path, config: dict
) -> RuntimeWrapper:
    if config["backend"] == "mlx":
        try:
            with log_path.open("a", encoding="utf-8") as output:
                ensure_model_server(config["model"], output=output)

        except Exception:
            logger.exception("Could not prepare the saved MLX runner at %s", config["api_base_url"])
            raise

    return invoke_runtime(message, runtime)


def run_interactive(
    runtime: RuntimeWrapper, model_picker: model_config.ModelPicker, username: str, log_path: Path
) -> None:
    transcript: list[Panel | Rule | Text] = []
    visible_bottom: int | None = None
    busy = False
    loader = Spinner("dots", text=WORKING_TEXT)
    log_lines: deque[str] = deque(maxlen=LOG_PANE_HISTORY_LIMIT)

    def chat_width() -> int:
        columns = app.output.get_size().columns
        return max(1, (columns - LOG_DIVIDER_WIDTH) * CHAT_WIDTH_PERCENT // 100)

    @lru_cache(maxsize=1)
    def render_transcript(columns: int, message_count: int) -> tuple[ANSI, int]:
        output = StringIO()
        display = Console(
            file=output,
            width=columns,
            force_terminal=True,
            color_system=console.color_system,
        )
        for message in transcript[:message_count]:
            display.print(message)
        rendered = output.getvalue().rstrip("\n")

        return ANSI(rendered), rendered.count("\n")

    def transcript_cursor() -> Point:
        _, last_line = render_transcript(chat_width(), len(transcript))
        line = last_line if visible_bottom is None else min(last_line, visible_bottom)

        return Point(x=0, y=line)

    async def animate_loader() -> None:
        while busy:
            app.invalidate()
            await asyncio.sleep(loader.interval / 1000)

    def display(message: Panel | Rule | Text) -> None:
        nonlocal visible_bottom
        transcript.append(message)
        visible_bottom = None

    def clear_transcript() -> None:
        transcript.clear()
        render_transcript.cache_clear()

    def set_busy(value: bool) -> None:
        nonlocal busy
        busy = value
        app.invalidate()

    def open_models() -> None:
        display(model_picker.open())

    async def reply(message: str) -> None:
        nonlocal runtime
        animation = app.create_background_task(animate_loader())
        try:
            runtime = await asyncio.to_thread(submit_prompt, message, runtime, log_path, model_picker.config)

        except Exception as error:
            display(format_reply(error))

        else:
            display(format_reply(runtime.reply or ""))

        finally:
            animation.cancel()
            set_busy(False)

    def submit(buffer: Buffer) -> bool:
        if busy:
            return False

        message = buffer.text
        outcome = handle_command(
            message, runtime, model_picker, display, open_models, clear_transcript
        )
        if outcome == "quit":
            app.exit()
        elif outcome == "prompt" and model_picker.config is None:
            open_models()
        elif outcome == "prompt":
            transcript.append(Rule(style="dim cyan"))
            display(Panel(Text(message), title=Text(username), title_align="left", border_style="green"))
            set_busy(True)
            app.create_background_task(reply(message))

        return False

    def status() -> list[tuple[str, str]]:
        if busy:
            return [("class:thinking", f" {loader.render(monotonic())}")]

        return [("class:help", f" {COMMAND_HELP}  ·  PgUp/PgDn to scroll  ·  Ctrl+C to exit")]

    input_box = TextArea(
        height=1,
        multiline=False,
        wrap_lines=False,
        prompt=" › ",
        history=InMemoryHistory(),
        accept_handler=submit,
        read_only=Condition(lambda: busy or model_picker.visible),
    )
    transcript_window = Window(
        FormattedTextControl(
            lambda: render_transcript(chat_width(), len(transcript))[0],
            get_cursor_position=transcript_cursor,
            show_cursor=False,
        ),
        dont_extend_height=True,
    )

    keys = KeyBindings()

    def update_model_panel(panel: Panel | None) -> None:
        nonlocal visible_bottom
        transcript.pop()
        if panel is not None:
            transcript.append(panel)

        render_transcript.cache_clear()
        visible_bottom = None
        app.invalidate()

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

    @keys.add("s-pageup")
    @keys.add("s-pagedown")
    def scroll_log_pane(event: KeyPressEvent) -> None:
        scroll_logs(-1 if event.key_sequence[-1].key == Keys.ShiftPageUp else 1)

    chat_pane = HSplit(
        [
            Window(height=Dimension(min=0, preferred=0)),
            transcript_window,
            Window(FormattedTextControl(status), wrap_lines=True, dont_extend_height=True),
            Frame(input_box, title="Your prompt", height=3),
        ],
        width=lambda: Dimension.exact(chat_width()),
    )
    log_panel, scroll_logs = create_log_panel(
        log_path,
        log_lines,
        lambda: app.output.get_size().columns - chat_width() - LOG_DIVIDER_WIDTH
    )
    app = Application(
        layout=Layout(
            HSplit(
                [
                    Window(
                        FormattedTextControl(" AI Agent CLI"), height=1, style="class:header"
                    ),
                    VSplit([
                        chat_pane,
                        Window(width=LOG_DIVIDER_WIDTH, char="│", style="class:frame.border"),
                        log_panel,
                    ]),
                ]
            ),
            focused_element=input_box,
        ),
        key_bindings=keys,
        style=Style.from_dict(
            {
                "header": "ansicyan bold",
                "frame.border": "ansicyan",
                "frame.label": "ansicyan bold",
                "text-area.prompt": "ansicyan bold",
                "thinking": "ansicyan",
                "help": "dim",
            }
        ),
        full_screen=True,
    )

    def append_log_lines(lines: list[str]) -> None:
        log_lines.extend(lines)
        app.invalidate()

    async def run_with_logs() -> None:
        loop = asyncio.get_running_loop()
        with follow_log_panel(log_path, partial(loop.call_soon_threadsafe, append_log_lines)):
            await app.run_async()

    bind_model_picker(keys, log_path, model_picker, update_model_panel, set_busy, app.create_background_task)
    if model_picker.config is None:
        open_models()

    with patch_stdout():
        try:
            asyncio.run(run_with_logs())

        except (EOFError, KeyboardInterrupt):
            logger.debug("Full-screen terminal input ended")


def run_inline(runtime: RuntimeWrapper, model_picker: model_config.ModelPicker, username: str, log_path: Path) -> None:
    console.clear()
    console.print(
        Panel.fit(
            f"[bold cyan]AI Agent CLI[/bold cyan]\n[dim]{COMMAND_HELP}  ·  quit[/dim]",
            border_style="cyan",
        )
    )

    use_setup = sys.stdin.isatty()
    open_models = partial(open_inline_models, console, log_path, model_picker, use_setup)
    if use_setup and model_picker.config is None:
        open_models()

    def clear_view() -> None:
        if console.is_terminal:
            console.clear()

    while True:
        try:
            user_input = Prompt.ask(Text(f"\n{username}", style="bold green"), console=console)

        except (EOFError, KeyboardInterrupt):
            logger.debug("Inline terminal input ended")
            break

        outcome = handle_command(
            user_input, runtime, model_picker, console.print, open_models, clear_view
        )
        if outcome == "quit":
            break
        if outcome == "handled":
            continue
        if model_picker.config is None:
            console.print(Text(MODEL_SETUP_REQUIRED, style="yellow"))
            continue

        status = console.status(f"[bold cyan]{WORKING_TEXT}[/bold cyan]", spinner="dots")

        with status:
            try:
                runtime = submit_prompt(user_input, runtime, log_path, model_picker.config)

            except Exception as error:
                response = error

            else:
                response = runtime.reply or ""

        console.print(format_reply(response, log_path))


def format_reply(response: str | Exception, log_path: Path | None = None) -> Panel | Text:
    if isinstance(response, Exception):
        details = str(log_path) if log_path else "the live log pane"

        return Text(f"{type(response).__name__}: {response}\nSee {details} for details.", style="red")

    return Panel(
        Markdown(response),
        title="[bold cyan]AI Agent[/bold cyan]",
        title_align="left",
        border_style="cyan",
        padding=(1, 2),
    )


def create_session() -> Path:
    session_dir = RUNTIME_DIR / str(uuid4())
    session_dir.mkdir(mode=0o700, parents=True)

    return session_dir


def main() -> None:
    username = "You"
    if CONFIG_FILE.is_file():
        username = json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("username") or username

    session_dir = create_session()
    log_path = session_dir / "run.log"
    runtime = RuntimeWrapper(session_id=session_dir.name)
    with ExitStack() as cleanup:
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        cleanup.callback(handler.close)
        for name in ("app.agent_runtime", "haystack"):
            session_logger = logging.getLogger(name)
            cleanup.callback(session_logger.setLevel, session_logger.level)
            session_logger.setLevel(logging.INFO)
            session_logger.addHandler(handler)
            cleanup.callback(session_logger.removeHandler, handler)

        try:
            model_picker = model_config.ModelPicker()
            try:
                model_picker.apply_config(model_config.load_model_config())

            except FileNotFoundError:
                logger.info("No saved model route. Use /models to select one.")

            if sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal:
                run_interactive(runtime, model_picker, username, log_path)
            else:
                run_inline(runtime, model_picker, username, log_path)

        finally:
            stop_model()

    console.print("[yellow]Goodbye![/yellow]")


if __name__ == "__main__":
    main()
