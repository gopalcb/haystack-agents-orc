import asyncio
from collections.abc import Callable
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml
from prompt_toolkit import PromptSession
from prompt_toolkit.application import get_app, in_terminal
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import DummyHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from rich.console import Console, RenderableType
from rich.panel import Panel
from rich.text import Text

from config import RUNTIME_DIR, load_appconfig, load_local_key, update_appconfig
from services.model_server_config import run_model_server, stop_server


MODEL_SETUP_REQUIRED = "Run /menus to configure a model runner first."
MENU_ERRORS = (OSError, ValueError, KeyError, TypeError, yaml.YAMLError)
LOCAL_MODELS = "Configure or switch local/LAN models"
OPENAI_MODELS = "Configure or switch OpenAI models"
PAID_API_KEY_NAME = "PAID_LLM_API_KEY"
PAID_API_KEY_REFERENCE = f"${{{PAID_API_KEY_NAME}}}"


YAML_DATA = load_appconfig()
CLI_UI_DATA = YAML_DATA["cli_ui"]


def get_root_options() -> dict:
    options = {}
    for label, option in CLI_UI_DATA["menus"].items():
        options[label] = option

    return options


def get_menu_panel(title: str, options: dict, selected: int = None) -> Panel:
    text = Text()
    for index, (label, option) in enumerate(options.items()):
        current = index == selected  # Check if the menu is currently selected
        text.append(f"{'› ' if current else '  '}{label}", style="bold cyan" if current else "")
        if isinstance(option, dict):
            if option.get("selected"):
                text.append(" (active)", style="dim")
            if option.get("running"):
                text.append(" (running)", style="dim")
                
        text.append("\n")

    if selected is not None:
        text.append("↑/↓ Move · Enter Select · Esc Cancel", style="dim")

    return Panel(text, title=Text(title), border_style="cyan")


def show_menus(console: Console) -> None:
    options = get_root_options()
    console.print(get_menu_panel("Menus", options))


def list_sessions(runtime_dir: Path = RUNTIME_DIR) -> dict[str, Path]:
    """List immediate session directories by name."""
    sessions = {}
    for directory in sorted(runtime_dir.iterdir()):
        if directory.is_dir():
            sessions[directory.name] = directory

    return sessions


async def ensure_model_key(route: dict[str, Any]) -> None:
    """Request a missing paid key for this process without echoing or saving it."""
    if route["api_key"] != PAID_API_KEY_REFERENCE or load_local_key(PAID_API_KEY_NAME):
        return

    async with in_terminal():
        session = PromptSession(history=DummyHistory())
        key = (await session.prompt_async("OpenAI API key: ", is_password=True)).strip()

    if not key:
        raise ValueError("An OpenAI API key is required.")

    os.environ[PAID_API_KEY_NAME] = key


def activate_local_model(option: dict[str, Any], log_path: Path) -> dict[str, str]:
    """Start and verify the selected local or LAN model, then return its API route."""
    appconfig = load_appconfig()
    runner = appconfig["runners"][option["runner"]]
    api_model = option.get("api_model", option["model"])
    local = runner["backend"] == "mlx"
    if local:
        api_model = str((Path(appconfig["models_directory"]).expanduser() / api_model).resolve())

    api_base_url = f"http://{runner['host']}:{runner['port']}/v1"
    details = {**runner, "model": option["model"], "api_base_url": api_base_url, "api_model": api_model}
    with log_path.open("a", encoding="utf-8") as output:
        run_model_server(details, output=output)

    if not local:
        stop_server()

    return {"api_base_url": api_base_url, "api_key": "mlx", "model": api_model}


def bind_menus(
    keys: KeyBindings,
    get_log_path: Callable[[], Path],
    show: Callable[[RenderableType | None], None],
    switch_session: Callable[[Path], None],
    set_busy: Callable[[bool], None],
) -> tuple[Callable[[], bool], Callable[[str], bool]]:
    """Bind interactive menu controls and return the visibility and input callbacks."""
    runtime_dir = RUNTIME_DIR.resolve()
    options: dict[str, Any] = {}
    title = "Menus"
    menu_key = "Menus"
    index = 0
    placeholder: str | None = None

    def menu_visible() -> bool:
        return bool(options)

    def show_choices(label: str, choices: dict[str, Any], menu_title: str | None = None) -> None:
        nonlocal title, options, index, menu_key
        menu_key, title, options = label, menu_title or label, choices
        index = next(
            (i for i, option in enumerate(choices.values()) if isinstance(option, dict) and option.get("selected")),
            0,
        )
        show(get_menu_panel(title, options, index if options else None))

    def show_error(error: Exception) -> None:
        show(Text(f"Terminal menu error: {error}", style="red"))

    def open_menu() -> None:
        nonlocal placeholder
        placeholder = None
        show_choices("Menus", get_root_options())

    def activate_session(directory: Path) -> None:
        switch_session(directory)
        show(Text(f"Session active: {directory.name}", style="green"))

    def submit_session_name(name: str) -> None:
        nonlocal placeholder
        if name in {".", ".."} or Path(name).name != name:
            raise ValueError("Enter a session name without path separators.")
        directory = runtime_dir / (name or str(uuid4()))
        directory.mkdir(mode=0o700)
        placeholder = None
        activate_session(directory)

    def handle_input(message: str) -> bool:
        message = message.strip()
        if message.lower() == "/menus":
            open_menu()
            return True

        if placeholder is not None:
            try:
                submit_session_name(message)
            except MENU_ERRORS as error:
                show_error(error)
            return True

        return False

    async def activate_selection(selection_menu: str, label: str, option: dict[str, Any]) -> None:
        try:
            if selection_menu == LOCAL_MODELS:
                route = await asyncio.to_thread(activate_local_model, option, get_log_path())
            else:
                menu = CLI_UI_DATA["menus"][OPENAI_MODELS]
                route = {"api_base_url": menu["api_base_url"], "api_key": menu["api_key"], "model": option["model"]}
                await ensure_model_key(route)

            cli_ui = load_appconfig()["cli_ui"]
            rows = cli_ui["menus"][LOCAL_MODELS]["submenus"]
            for model_label, row in rows.items():
                row["selected"] = selection_menu == LOCAL_MODELS and model_label == label
                if row["selected"]:
                    row["running"] = True
                elif selection_menu == LOCAL_MODELS and (row["runner"] == option["runner"] or option["runner"] == "remote"):
                    row["running"] = False

            update_appconfig({"active_llm_api": route, "cli_ui": cli_ui})
            CLI_UI_DATA["menus"][LOCAL_MODELS]["submenus"] = rows
            heading = "Model selected" if selection_menu == OPENAI_MODELS else "Model ready"
            summary = Text(f"{label}\n{route['api_base_url']}")
            show(Panel(summary, title=heading, title_align="left", border_style="cyan"))

        except (EOFError, KeyboardInterrupt):
            show(Text("Model selection cancelled.", style="yellow"))
        except Exception as error:
            show_error(error)
        finally:
            set_busy(False)

    choosing = Condition(lambda: bool(options))
    naming = Condition(lambda: placeholder is not None)

    @keys.add("up", filter=choosing, eager=True)
    @keys.add("down", filter=choosing, eager=True)
    def move(event: KeyPressEvent) -> None:
        nonlocal index
        direction = -1 if event.key_sequence[-1].key == "up" else 1
        index = (index + direction) % len(options)
        show(get_menu_panel(title, options, index))

    @keys.add("enter", filter=choosing, eager=True)
    def choose(event: KeyPressEvent) -> None:
        nonlocal options, placeholder
        label, option = list(options.items())[index]
        options = {}
        try:
            if menu_key == "Use existing session":
                activate_session(option)
            elif menu_key in {LOCAL_MODELS, OPENAI_MODELS}:
                show(Panel(Text(label), title="Selecting model", border_style="cyan"))
                set_busy(True)
                event.app.create_background_task(activate_selection(menu_key, label, option))
            elif label == "Create new session":
                prompt = option["elements"]["text_input"]["placeholder"]
                if not isinstance(prompt, str):
                    raise ValueError(f"Expected text for the {label} placeholder")

                placeholder = prompt
                show(Panel(Text(placeholder), title=Text(label), border_style="cyan"))
            elif label == "Use existing session":
                sessions = list_sessions(runtime_dir)
                if sessions:
                    show_choices(label, sessions)
                else:
                    show(Panel(Text("No sessions found."), title=Text(label), border_style="cyan"))
            elif label in {LOCAL_MODELS, OPENAI_MODELS}:
                option = load_appconfig()["cli_ui"]["menus"][label]
                show_choices(label, option["submenus"], option.get("title"))
            else:
                raise ValueError(f"No action configured for {label}")

        except MENU_ERRORS as error:
            show_error(error)

    @keys.add("escape", filter=choosing | naming, eager=True)
    def cancel(event: KeyPressEvent) -> None:
        nonlocal options
        options = {}
        if placeholder is not None:
            event.app.current_buffer.reset()
            open_menu()
        else:
            show(None)

    return menu_visible, handle_input
