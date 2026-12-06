import asyncio
import logging
import sys
from functools import lru_cache
from io import StringIO
from pathlib import Path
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
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Frame, TextArea
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

if TYPE_CHECKING:
    from services.chat_session import ChatSessionFunctions

COMMANDS = ("/models", "/context", "/clear", "/logs")
COMMAND_HELP = "  ·  ".join(COMMANDS)
RECENT_LOG_LIMIT = 20
console = Console()
logger = logging.getLogger("haystack.chat_cli")


@lru_cache(maxsize=1)
def get_session() -> "ChatSessionFunctions":
    from agent import pipeline
    from services.chat_session import create_chat_session

    return create_chat_session(pipeline)


def chat(message: str) -> str:
    chat_turn, _, _ = get_session()

    return chat_turn(message)


def run_command(command: str) -> Text:
    """Handle a local slash command without sending it to the model."""
    import agent as sqlite_agent
    from services.haystack_factory import MODELS, get_model_context_window

    if command == "/models":
        models = []
        for name in MODELS:
            models.append(f"{name} (active)" if name == sqlite_agent.MODEL_KEY else name)

        return Text("Configured models\n" + "\n".join(models))

    if command == "/context":
        limit = get_model_context_window(sqlite_agent.MODEL_KEY)
        _, _, get_context_tokens_used = get_session()
        used = get_context_tokens_used()
        window = f"{limit:,} tokens" if limit is not None else "unknown"
        usage = f"{used:,} tokens" if used is not None else "unavailable"

        return Text(
            f"Context window for {sqlite_agent.MODEL_KEY}\n"
            f"Model limit: {window}\nLast model request: {usage}"
        )

    if command == "/clear":
        _, reset, _ = get_session()
        reset()

        return Text("Conversation cleared.")

    if command == "/logs":
        from services.logger import log_handler, run_file

        recent = log_handler.recent(RECENT_LOG_LIMIT)
        entries = "\n".join(recent) or "No log entries yet."

        return Text(f"Recent logs\nFile: {run_file.resolve()}\n{entries}")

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
    from agent import MODEL_KEY
    from services.local_model_runner import BASE_URL, ensure_model_server
    from services.logger import run_file

    try:
        with run_file.open("a", encoding="utf-8") as output:
            ensure_model_server(MODEL_KEY, output=output)

    except (OSError, RuntimeError) as error:
        logger.error("MLX startup failed for %s at %s: %s", MODEL_KEY, BASE_URL, error)

        return Text(f"Could not start {MODEL_KEY} at {BASE_URL}. {error}\nSee /logs for details.", style="red")

    try:
        response = chat(message)

    except APIConnectionError as error:
        return Text(f"Model request to {BASE_URL} failed. {error}\nSee /logs for details.", style="red")

    except APIError as error:
        return Text(f"Model request failed: {error}", style="red")

    return response_panel(response)


def run_interactive() -> None:
    transcript: list[Panel | Text] = []
    visible_bottom: int | None = None
    busy = False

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
        columns = app.output.get_size().columns
        _, last_line = render_transcript(columns, len(transcript))
        line = last_line if visible_bottom is None else min(last_line, visible_bottom)

        return Point(x=0, y=line)

    async def reply(message: str) -> None:
        nonlocal busy, visible_bottom
        try:
            transcript.append(await asyncio.to_thread(chat_response, message))

        except Exception as error:
            app.exit(exception=error)

        finally:
            visible_bottom = None
            busy = False
            app.invalidate()

    def submit(buffer: Buffer) -> bool:
        nonlocal busy, visible_bottom
        message = buffer.text
        command = message.strip().lower()

        if command in {"exit", "quit"}:
            app.exit()
        elif command in COMMANDS:
            if command == "/clear":
                transcript.clear()
                render_transcript.cache_clear()

            transcript.append(run_command(command))
            visible_bottom = None
        elif command and not busy:
            transcript.append(
                Panel(Text(message), title="You", title_align="left", border_style="green")
            )
            visible_bottom = None
            busy = True
            app.create_background_task(reply(message))

        return False

    def status() -> list[tuple[str, str]]:
        if busy:
            return [("class:thinking", " Waiting for model…")]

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
            lambda: render_transcript(app.output.get_size().columns, len(transcript))[0],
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

    app = Application(
        layout=Layout(
            HSplit(
                [
                    Window(
                        FormattedTextControl(" AI Agent CLI"), height=1, style="class:header"
                    ),
                    Window(height=Dimension(min=0, preferred=0)),
                    transcript_window,
                    Window(FormattedTextControl(status), height=1),
                    Frame(input_box, title="Your prompt", height=3),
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
            app.run()

        except (EOFError, KeyboardInterrupt):
            pass


def run_inline() -> None:
    console.clear()
    console.print(
        Panel.fit(
            f"[bold cyan]AI Agent CLI[/bold cyan]\n[dim]{COMMAND_HELP}  ·  quit[/dim]",
            border_style="cyan",
        )
    )

    while True:
        try:
            user_input = Prompt.ask("\n[bold green]You[/bold green]")

        except (EOFError, KeyboardInterrupt):
            break

        command = user_input.strip().lower()
        if command in {"exit", "quit"}:
            break
        if not command:
            continue
        if command in COMMANDS:
            if command == "/clear" and console.is_terminal:
                console.clear()
            console.print(run_command(command))
            continue

        with console.status("[bold cyan]Waiting for model...[/bold cyan]", spinner="dots"):
            response = chat_response(user_input)

        console.print(response)


def main() -> None:
    from agent import MODEL_KEY
    from services.local_model_runner import stop_model
    from services.logger import attach_haystack_logging, logger

    haystack_logger = attach_haystack_logging(logger, enable_content_tracing=False, include_console=False)
    haystack_logger.info("SQLite chat started with %s", MODEL_KEY)
    try:
        if sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal:
            run_interactive()
        else:
            run_inline()

    finally:
        stop_model()

    console.print("[yellow]Goodbye![/yellow]")


if __name__ == "__main__":
    # Direct script execution only adds sqlite-agents/ to the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
