import asyncio
import sys
from functools import lru_cache
from io import StringIO
from pathlib import Path

from openai import APIError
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
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Frame, TextArea
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

console = Console()


def chat(message: str) -> str:
    # Initialize the agent's logging after the terminal output is protected.
    from agent import chat as agent_chat

    return agent_chat(message)


def response_panel(response: str) -> Panel:
    return Panel(
        Markdown(response),
        title="[bold cyan]AI Agent[/bold cyan]",
        title_align="left",
        border_style="cyan",
        padding=(1, 2),
    )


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

    def transcript_content() -> tuple[ANSI, int]:
        return render_transcript(app.output.get_size().columns, len(transcript))

    def transcript_cursor() -> Point:
        _, last_line = transcript_content()
        line = last_line if visible_bottom is None else min(last_line, visible_bottom)
        return Point(x=0, y=line)

    async def reply(message: str) -> None:
        nonlocal busy
        try:
            response = await asyncio.to_thread(chat, message)
        except APIError as error:
            transcript.append(Text(f"Model request failed: {error}", style="red"))
        except Exception as error:
            app.exit(exception=error)
        else:
            transcript.append(response_panel(response))
        finally:
            busy = False
            app.invalidate()

    def submit(buffer: Buffer) -> bool:
        nonlocal busy, visible_bottom
        message = buffer.text
        command = message.strip().lower()
        if command in {"exit", "quit"}:
            app.exit()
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
            return [("class:thinking", " Agent is thinking…")]
        return [("class:help", " Enter to send  ·  PgUp/PgDn to scroll  ·  Ctrl+C to exit")]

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
            lambda: transcript_content()[0],
            get_cursor_position=transcript_cursor,
            show_cursor=False,
        )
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
            "[bold cyan]AI Agent CLI[/bold cyan]\n[dim]Type 'exit' or 'quit' to"
            " end the session.[/dim]",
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

        try:
            with console.status(
                "[bold cyan]Agent is thinking...[/bold cyan]", spinner="dots"
            ):
                response = chat(user_input)
        except APIError as error:
            console.print(f"Model request failed: {error}", style="red", markup=False)
        else:
            console.print(response_panel(response))


def main() -> None:
    if sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal:
        run_interactive()
    else:
        run_inline()
    console.print("[yellow]Goodbye![/yellow]")


if __name__ == "__main__":
    # Direct script execution only adds sqlite-agents/ to the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
