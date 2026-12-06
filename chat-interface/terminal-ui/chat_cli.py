import asyncio
from collections import deque
from importlib import import_module
import logging
import sys
from functools import lru_cache, partial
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

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stream_logs import (
    ActivityTimeline,
    LOG_PANE_HISTORY_LIMIT,
    TURN_END_MESSAGE,
    create_log_panel,
    follow_log_panel,
    format_log_lines,
    open_log_tail,
    start_log_stream,
)
from services.chat_activity import ActivityEvent, ActivityTracer, observe_activity
from tools.sqlite_tool import get_latest_username

if TYPE_CHECKING:
    from services.chat_session import ChatSessionFunctions

COMMANDS = ("/models", "/context", "/clear", "/logs", "/logs raw", "/prompt")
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
        logger.exception("MLX startup failed for %s at %s: %s", model_key, BASE_URL, error)

        return Text(f"Could not start {model_key} at {BASE_URL}. {error}\nSee /logs for details.", style="red")

    try:
        response = chat(message)

    except APIConnectionError as error:
        logger.exception("Model request to %s failed", BASE_URL)

        return Text(f"Model request to {BASE_URL} failed. {error}\nSee /logs for details.", style="red")

    except APIError as error:
        logger.exception("Model request failed")

        return Text(f"Model request failed: {error}\nSee /logs for details.", style="red")

    except Exception as error:
        logger.exception("Chat turn failed")

        return Text(f"{type(error).__name__}: {error}\nSee /logs for details.", style="red")

    return response_panel(response)


def run_interactive() -> None:
    from services.logger import run_file

    transcript: list[Panel | Rule | Text] = []
    visible_bottom: int | None = None
    busy = False
    loader = Spinner("dots", text=WORKING_TEXT)
    log_lines: deque[str] = deque(maxlen=LOG_PANE_HISTORY_LIMIT)
    activity = ActivityTimeline()
    log_mode = "Activity"

    def chat_width() -> int:
        columns = app.output.get_size().columns
        if log_mode == "Hidden":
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

    def record_activity(event: ActivityEvent) -> None:
        if not activity.active:
            return

        read_updates()
        activity.record(event)
        if event.kind == "model" and log_mode == "Model prompt":
            scroll_logs(None)

        app.invalidate()

    def dispatch_activity(loop: asyncio.AbstractEventLoop, event: ActivityEvent) -> None:
        try:
            loop.call_soon_threadsafe(record_activity, event)

        except RuntimeError:
            if not loop.is_closed():
                raise

    async def reply(message: str) -> None:
        nonlocal busy, visible_bottom
        animation = app.create_background_task(animate_loader())
        loop = asyncio.get_running_loop()
        read_updates()
        activity.start()
        started = monotonic()
        failed = True
        try:
            with observe_activity(partial(dispatch_activity, loop)):
                result = await asyncio.to_thread(chat_response, message)

            transcript.append(result)
            failed = not isinstance(result, Panel)

        except Exception as error:
            logger.exception("Terminal turn failed")
            transcript.append(Text(f"{type(error).__name__}: {error}\nSee /logs for details.", style="red"))

        finally:
            read_updates()
            activity.finish(monotonic() - started, failed)
            logger.info(TURN_END_MESSAGE)
            animation.cancel()
            visible_bottom = None
            busy = False
            app.invalidate()

    def collect_logs(lines: list[str]) -> None:
        log_lines.extend(lines)
        activity.read_logs(lines)

    def log_view() -> tuple[str, tuple[Text | str, ...]]:
        if log_mode == "Raw logs":
            return log_mode, tuple(log_lines)

        if log_mode == "Model prompt":
            return log_mode, activity.prompt_records()

        return log_mode, activity.records()

    def select_log_mode(mode: str) -> None:
        nonlocal log_mode, visible_bottom
        log_mode = mode
        scroll_logs(None)
        visible_bottom = None

    def submit(buffer: Buffer) -> bool:
        nonlocal busy, visible_bottom
        message = buffer.text
        command = message.strip().lower()

        if command in {"exit", "quit"}:
            app.exit()
        elif command == "/logs":
            select_log_mode("Hidden" if log_mode == "Activity" else "Activity")
        elif command == "/logs raw":
            select_log_mode("Activity" if log_mode == "Raw logs" else "Raw logs")
        elif command == "/prompt":
            select_log_mode("Activity" if log_mode == "Model prompt" else "Model prompt")
        elif command in COMMANDS:
            if command == "/clear":
                transcript.clear()
                render_transcript.cache_clear()
                activity.rows.clear()
                activity.clear_prompt()
                scroll_logs(None)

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
            return [("class:thinking", f" {loader.render(monotonic())}  ·  F2 model prompt")]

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

    @keys.add("f2")
    def toggle_model_prompt(event: KeyPressEvent) -> None:
        select_log_mode("Activity" if log_mode == "Model prompt" else "Model prompt")

    @keys.add("s-pageup", filter=Condition(lambda: log_mode != "Hidden"))
    @keys.add("s-pagedown", filter=Condition(lambda: log_mode != "Hidden"))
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
        lambda: app.output.get_size().columns - chat_width() - LOG_DIVIDER_WIDTH,
        log_view
    )
    log_pane = ConditionalContainer(
        VSplit(
            [
                Window(width=LOG_DIVIDER_WIDTH, char="│", style="class:frame.border"),
                log_panel,
            ]
        ),
        filter=Condition(lambda: log_mode != "Hidden"),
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
    def start_log_follow() -> None:
        app.create_background_task(follow_log_panel(read_updates, app.invalidate))

    with open_log_tail(run_file, collect_logs) as read_updates, patch_stdout():
        try:
            app.run(pre_run=start_log_follow)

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
    activity = ActivityTimeline()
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
            if command in {"/logs", "/logs raw"}:
                if stop_logs is None:
                    console.print(Text(f"Live logs · /logs to hide\nFile: {run_file}"))
                    show_raw = command == "/logs raw"
                    stop_logs = start_log_stream(
                        run_file, lambda lines: console.print(format_log_lines(lines, show_raw))
                    )
                else:
                    stop_logs()
                    stop_logs = None

                continue

            if command == "/prompt":
                console.print(Text("\n").join(activity.prompt_records()))
                continue

            if command in COMMANDS:
                if command == "/clear":
                    activity.clear_prompt()
                    if console.is_terminal:
                        console.clear()

                console.print(run_command(command))
                continue

            with (
                console.status(f"[bold cyan]{WORKING_TEXT}[/bold cyan]", spinner="dots"),
                observe_activity(activity.record)
            ):
                response = chat_response(user_input)

            console.print(response)

    finally:
        if stop_logs is not None:
            stop_logs()


def main() -> None:
    from services.local_model_runner import stop_model
    from services.logger import attach_haystack_logging, logger

    haystack_logger = attach_haystack_logging(
        logger, enable_content_tracing=False, include_console=False, tracer=ActivityTracer()
    )
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal
    inline_errors = None
    if not interactive:
        inline_errors = logging.StreamHandler()
        inline_errors.setLevel(logging.ERROR)
        inline_errors.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        haystack_logger.addHandler(inline_errors)

    try:
        model_key = get_router_agent().MODEL_KEY
        haystack_logger.info("Router chat started with %s", model_key)
        if interactive:
            run_interactive()
        else:
            run_inline()

    except Exception:
        haystack_logger.exception("Terminal chat failed unexpectedly")
        raise

    finally:
        if inline_errors is not None:
            haystack_logger.removeHandler(inline_errors)
            inline_errors.close()

        stop_model()
        haystack_logger.info("Terminal chat closed")

    console.print("[yellow]Goodbye![/yellow]")


if __name__ == "__main__":
    main()
