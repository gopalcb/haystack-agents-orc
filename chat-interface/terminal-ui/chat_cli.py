import asyncio
from collections import deque
from importlib import import_module
import logging
import sys
from functools import lru_cache
from io import StringIO
from pathlib import Path
from time import monotonic
from types import ModuleType
from typing import TYPE_CHECKING

from openai import APIConnectionError, APIError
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
from prompt_toolkit.layout.containers import ConditionalContainer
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

from stream_logs import (
    LOG_PANE_HISTORY_LIMIT,
    TURN_END_MESSAGE,
    create_log_panel,
    follow_log_panel,
    format_log_lines,
    start_log_stream,
)

if TYPE_CHECKING:
    from services.chat_session import ChatSessionFunctions

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.sqlite_tool import get_latest_username

COMMANDS = ("/models", "/context", "/clear", "/logs")
COMMAND_HELP = "  ·  ".join(COMMANDS)
CHAT_WIDTH_PERCENT = 60
LOG_DIVIDER_WIDTH = 1
WORKING_TEXT = "working..."
console = Console()
logger = logging.getLogger("haystack.chat_cli")


@lru_cache(maxsize=1)
def get_router_agent() -> ModuleType:
    return import_module("agents.router-agent.agent")


@lru_cache(maxsize=1)
def get_session() -> "ChatSessionFunctions":
    from services.chat_session import create_chat_session

    return create_chat_session(get_router_agent().pipeline)


def chat(message: str) -> str:
    chat_turn, _, _ = get_session()

    return chat_turn(message)


def run_command(command: str) -> Text:
    """Handle a local slash command without sending it to the model."""
    from services.haystack_factory import MODELS, get_model_context_window

    model_key = get_router_agent().MODEL_KEY
    logger.debug("Running terminal command %s", command)

    if command == "/models":
        models = []
        for name in MODELS:
            models.append(f"{name} (active)" if name == model_key else name)

        return Text("Configured models\n" + "\n".join(models))

    if command == "/context":
        limit = get_model_context_window(model_key)
        _, _, get_context_tokens_used = get_session()
        used = get_context_tokens_used()
        window = f"{limit:,} tokens" if limit is not None else "unknown"
        usage = f"{used:,} tokens" if used is not None else "unavailable"

        return Text(
            f"Context window for {model_key}\n"
            f"Model limit: {window}\nLast model request: {usage}"
        )

    if command == "/clear":
        _, reset, _ = get_session()
        reset()

        return Text("Conversation cleared.")

    raise ValueError(f"Unknown command: {command}")


def response_panel(response: str) -> Panel:
    return Panel(
        Markdown(response),
        title="[bold cyan]AI Agent[/bold cyan]",
        title_align="left",
        border_style="cyan",
        padding=(1, 2),
    )


def chat_response(message: str) -> Panel | Text:
    """Connect to MLX and render the result for either terminal mode."""
    from services.local_model_runner import BASE_URL, ensure_model_server
    from services.logger import run_file

    model_key = get_router_agent().MODEL_KEY
    try:
        with run_file.open("a", encoding="utf-8") as output:
            ensure_model_server(model_key, output=output)

    except (OSError, RuntimeError) as error:
        logger.error("MLX startup failed for %s at %s: %s", model_key, BASE_URL, error)

        return Text(f"Could not start {model_key} at {BASE_URL}. {error}\nSee /logs for details.", style="red")

    try:
        response = chat(message)

    except APIConnectionError as error:
        return Text(f"Model request to {BASE_URL} failed. {error}\nSee /logs for details.", style="red")

    except APIError as error:
        return Text(f"Model request failed: {error}", style="red")

    return response_panel(response)


def run_interactive() -> None:
    from services.logger import run_file

    transcript: list[Panel | Rule | Text] = []
    visible_bottom: int | None = None
    busy = False
    loader = Spinner("dots", text=WORKING_TEXT)
    log_lines: deque[str] = deque(maxlen=LOG_PANE_HISTORY_LIMIT)
    log_task = None

    def chat_width() -> int:
        columns = app.output.get_size().columns
        if log_task is None:
            return columns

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

    async def reply(message: str) -> None:
        nonlocal busy, visible_bottom
        animation = app.create_background_task(animate_loader())
        try:
            transcript.append(await asyncio.to_thread(chat_response, message))
            logger.info(TURN_END_MESSAGE)

        except Exception as error:
            app.exit(exception=error)

        finally:
            animation.cancel()
            visible_bottom = None
            busy = False
            app.invalidate()

    def show_live_logs() -> None:
        nonlocal log_task

        log_lines.clear()
        scroll_logs(None)
        log_task = app.create_background_task(follow_log_panel(run_file, log_lines, app.invalidate))

    def submit(buffer: Buffer) -> bool:
        nonlocal busy, visible_bottom, log_task
        message = buffer.text
        command = message.strip().lower()

        if command in {"exit", "quit"}:
            app.exit()
        elif command == "/logs":
            if log_task is None:
                show_live_logs()
            else:
                log_task.cancel()
                log_task = None
                logger.debug("Live log pane hidden")

            visible_bottom = None
        elif command in COMMANDS:
            if command == "/clear":
                transcript.clear()
                render_transcript.cache_clear()

            transcript.append(run_command(command))
            visible_bottom = None
        elif command and not busy:
            username = get_latest_username() or "You"
            transcript.append(Rule(style="dim cyan"))
            transcript.append(
                Panel(Text(message), title=Text(username), title_align="left", border_style="green")
            )
            visible_bottom = None
            busy = True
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
        read_only=Condition(lambda: busy),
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

    @keys.add("s-pageup", filter=Condition(lambda: log_task is not None))
    @keys.add("s-pagedown", filter=Condition(lambda: log_task is not None))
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
        run_file,
        log_lines,
        lambda: app.output.get_size().columns - chat_width() - LOG_DIVIDER_WIDTH
    )
    log_pane = ConditionalContainer(
        VSplit(
            [
                Window(width=LOG_DIVIDER_WIDTH, char="│", style="class:frame.border"),
                log_panel,
            ]
        ),
        filter=Condition(lambda: log_task is not None),
    )
    app = Application(
        layout=Layout(
            HSplit(
                [
                    Window(
                        FormattedTextControl(" AI Agent CLI"), height=1, style="class:header"
                    ),
                    VSplit([chat_pane, log_pane]),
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
    with patch_stdout():
        try:
            app.run(pre_run=show_live_logs)

        except (EOFError, KeyboardInterrupt):
            logger.debug("Full-screen terminal input ended")


def run_inline() -> None:
    from services.logger import run_file

    console.clear()
    console.print(
        Panel.fit(
            f"[bold cyan]AI Agent CLI[/bold cyan]\n[dim]{COMMAND_HELP}  ·  quit[/dim]",
            border_style="cyan",
        )
    )

    stop_logs = None
    try:
        while True:
            try:
                username = get_latest_username() or "You"
                user_input = Prompt.ask(Text(f"\n{username}", style="bold green"))

            except (EOFError, KeyboardInterrupt):
                logger.debug("Inline terminal input ended")
                break

            command = user_input.strip().lower()
            if command in {"exit", "quit"}:
                break
            if not command:
                continue
            if command == "/logs":
                if stop_logs is None:
                    console.print(Text(f"Live logs · /logs to hide\nFile: {run_file}"))
                    stop_logs = start_log_stream(run_file, lambda lines: console.print(format_log_lines(lines)))
                else:
                    stop_logs()
                    stop_logs = None

                continue

            if command in COMMANDS:
                if command == "/clear" and console.is_terminal:
                    console.clear()

                console.print(run_command(command))
                continue

            with console.status(f"[bold cyan]{WORKING_TEXT}[/bold cyan]", spinner="dots"):
                response = chat_response(user_input)

            console.print(response)

    finally:
        if stop_logs is not None:
            stop_logs()


def main() -> None:
    from services.local_model_runner import stop_model
    from services.logger import attach_haystack_logging, logger

    haystack_logger = attach_haystack_logging(logger, enable_content_tracing=False, include_console=False)
    try:
        model_key = get_router_agent().MODEL_KEY
        haystack_logger.info("Router chat started with %s", model_key)
        if sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal:
            run_interactive()
        else:
            run_inline()

    except Exception:
        haystack_logger.exception("Terminal chat failed unexpectedly")
        raise

    finally:
        stop_model()
        haystack_logger.info("Terminal chat closed")

    console.print("[yellow]Goodbye![/yellow]")


if __name__ == "__main__":
    main()
