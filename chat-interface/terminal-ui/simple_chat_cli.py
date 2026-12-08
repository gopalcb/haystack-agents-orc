"""Chat with the active model from a single terminal input box."""

import asyncio
from collections.abc import Callable
from contextlib import ExitStack
import logging
from pathlib import Path
import sys
from typing import Any
from uuid import uuid4

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from prompt_toolkit.layout import HSplit, Layout, VerticalAlign, VSplit, Window
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console, RenderableType
from rich.markdown import Markdown
from rich.text import Text

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app_logging.logger import CLI_LOGGER_NAMES, attach_cli_frontier_handler
from app_logging.silo_storage import upload_log_file_silo_bucket, upload_turn_file_silo_bucket
from components.chat_inputbox import CARET_REFRESH_INTERVAL, FRAME_BORDER_WIDTH, PROMPT_STYLE, ChatInputBox
from components.output_display import OutputDisplay, format_context_usage, format_error
from components.spinner_component import SpinnerComponent
from config import RUNTIME_DIR, load_appconfig, resolve_config_key
from program_builder import MODEL_SETUP_REQUIRED, bind_menus, ensure_model_key, show_menus
from services.agent_runtime import RuntimeWrapper, invoke_runtime


def get_active_route() -> dict[str, Any] | None:
    route = load_appconfig().get("active_llm_api") or {}
    if route.get("api_base_url") in {None, "", ".."} or route.get("model") in {None, "", ".."}:
        return None

    return route


def run_interactive(
    runtime: RuntimeWrapper,
    console: Console,
    log_path: Path,
    app_holder: dict[str, Application],
    switch_log: Callable[[Path], None],
) -> None:
    """Keep the transcript and input anchored to the bottom of the terminal."""
    pipeline_config = get_active_route()
    runtime_dir = RUNTIME_DIR.resolve()
    spinner = SpinnerComponent()
    output = OutputDisplay(console, lambda: app.output.get_size().columns - 2 * FRAME_BORDER_WIDTH)
    output.switch_session(runtime.session_id or log_path.parents[1].name)

    async def reply(message: str, route: dict[str, Any]) -> None:
        nonlocal runtime, pipeline_config
        animation = app.create_background_task(spinner.animate(app.invalidate))
        context_usage = None
        try:
            await ensure_model_key(route)
            if runtime.runtime is not None and route != pipeline_config:
                from services.agent_factory import main_agent_pipeline

                runtime.runtime.pipeline = await asyncio.to_thread(main_agent_pipeline)

            pipeline_config = route
            runtime = await asyncio.to_thread(invoke_runtime, message, runtime)

        except (EOFError, KeyboardInterrupt):
            entry = Text("OpenAI API key entry cancelled.", style="yellow")
        except Exception as error:
            entry = format_error(error, log_path)

        else:
            entry = Markdown(runtime.reply or "")
            context_usage = runtime.context_usage

        finally:
            animation.cancel()
            output.follow_latest()
            set_busy(False)

        # The worker can finish before the next redraw.
        output.drain_frontier_logs()
        output.finish_turn(entry, context_usage)

    def set_busy(value: bool) -> None:
        spinner.active = value
        app.invalidate()

    def update_command(content: RenderableType | None) -> None:
        output.update_command(content)
        app.invalidate()

    def switch_session(directory: Path) -> None:
        nonlocal log_path
        directory = directory.resolve()
        if directory.parent != runtime_dir:
            raise ValueError("Select a session folder directly inside the runtime directory.")

        next_log = directory / "logs" / "run.log"
        switch_log(next_log)
        log_path = next_log
        runtime.session_id = directory.name
        runtime.message = runtime.reply = None
        output.switch_session(runtime.session_id)

    def submit(buffer: Buffer) -> bool:
        if spinner.active or menu_visible():
            return False

        message = buffer.text
        update_command(None)
        if handle_menu_input(message) or not message.strip():
            return False

        route = get_active_route()
        if route is None:
            output.show(Text(MODEL_SETUP_REQUIRED, style="yellow"))
        else:
            output.show_prompt(message)
            set_busy(True)
            app.create_background_task(reply(message, route))

        return False

    input_box = ChatInputBox(submit, lambda: spinner.active or menu_visible())
    keys = KeyBindings()
    output.bind(keys)

    @keys.add("c-d", filter=Condition(lambda: not input_box.buffer.text))
    @keys.add("c-c")
    def exit_chat(event: KeyPressEvent) -> None:
        event.app.exit()

    transcript_area = HSplit([output.container, spinner.container])
    screen = HSplit(
        [
            VSplit([
                Window(width=FRAME_BORDER_WIDTH, height=0),
                transcript_area,
                Window(width=FRAME_BORDER_WIDTH, height=0),
            ]),
            input_box.container,
        ],
        align=VerticalAlign.BOTTOM,
    )
    app = Application(
        layout=Layout(screen, focused_element=input_box.window),
        key_bindings=keys,
        before_render=lambda _app: output.drain_frontier_logs(),
        style=PROMPT_STYLE,
        refresh_interval=CARET_REFRESH_INTERVAL,
        full_screen=True,
    )
    app_holder["app"] = app
    menu_visible, handle_menu_input = bind_menus(keys, update_command, switch_session, set_busy)

    with patch_stdout():
        app.run()

    output.print_transcript()


def run_piped(runtime: RuntimeWrapper, console: Console, log_path: Path) -> None:
    """Send each line from standard input through the same chat session."""
    pipeline_config = None
    while True:
        message = input()
        command = message.strip()
        if command.lower() == "/menus":
            show_menus(console)
            continue

        if command.startswith("/") and len(command.split()) == 1:
            console.print(Text(f"Unknown command {command}. Use /menus to open the menu.", style="yellow"))
            continue

        if not command:
            continue

        if (route := get_active_route()) is None:
            console.print(Text(MODEL_SETUP_REQUIRED, style="yellow"))
            continue

        if not resolve_config_key(route["api_key"]):
            console.print(Text("Set PAID_LLM_API_KEY or enter it in an interactive chat.", style="yellow"))
            continue

        try:
            with console.status("[bold cyan]working...[/bold cyan]", spinner="dots"):
                if runtime.runtime is not None and route != pipeline_config:
                    from services.agent_factory import main_agent_pipeline
                    runtime.runtime.pipeline = main_agent_pipeline()

                pipeline_config = route
                runtime = invoke_runtime(message, runtime)
        except Exception as error:
            console.print(format_error(error, log_path))
        else:
            console.print(Markdown(runtime.reply or ""))
            if runtime.context_usage is not None:
                console.print(format_context_usage(runtime.context_usage))


def main() -> None:
    """Run chat and archive each session when it closes."""
    session_dir = RUNTIME_DIR / str(uuid4())
    session_dir.mkdir(mode=0o700, parents=True)
    log_path = session_dir / "logs" / "run.log"
    runtime = RuntimeWrapper(session_id=session_dir.name)
    console = Console()
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not console.is_dumb_terminal
    app_holder: dict[str, Application] = {}

    with ExitStack() as cleanup:
        session_logging = cleanup.enter_context(ExitStack())
        active_log: Path | None = None
        for name in CLI_LOGGER_NAMES:
            target_logger = logging.getLogger(name)
            cleanup.callback(target_logger.setLevel, target_logger.level)
            target_logger.setLevel(logging.INFO)

        def close_session() -> None:
            nonlocal active_log
            path, active_log = active_log, None
            session_logging.close()
            if path is None:
                return

            session = path.parents[1]
            for file in (path, *sorted((session / "turns").glob("*.json"))):
                if file.is_symlink() or not file.is_file():
                    continue

                try:
                    if file == path:
                        upload_log_file_silo_bucket(file, f"{session.name}/{file.name}")
                    else:
                        upload_turn_file_silo_bucket(file)

                except Exception as error:
                    console.print(Text(f"Could not upload {file} to the silo: {error}", style="red"))

        def switch_log(path: Path) -> None:
            nonlocal active_log
            if path == active_log:
                return

            turns = path.parents[1] / "turns"
            for location in (path.parent, turns, path):
                if location.is_symlink():
                    raise ValueError(f"Session paths cannot be symbolic links: {location}")

            path.parent.mkdir(mode=0o700, exist_ok=True)
            turns.mkdir(mode=0o700, exist_ok=True)
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
            close_session()
            session_logging.callback(handler.close)
            for name in CLI_LOGGER_NAMES:
                target_logger = logging.getLogger(name)
                target_logger.addHandler(handler)
                session_logging.callback(target_logger.removeHandler, handler)

            active_log = path

        switch_log(log_path)

        if interactive:
            frontier_handler = attach_cli_frontier_handler(app_holder)
            cleanup.callback(frontier_handler.close)
            for name in CLI_LOGGER_NAMES:
                cleanup.callback(logging.getLogger(name).removeHandler, frontier_handler)

        cleanup.callback(close_session)
        try:
            if interactive:
                run_interactive(runtime, console, log_path, app_holder, switch_log)
            else:
                run_piped(runtime, console, log_path)

        except (EOFError, KeyboardInterrupt):
            return


if __name__ == "__main__":
    main()
