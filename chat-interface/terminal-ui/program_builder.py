import asyncio
from collections.abc import Callable
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml
from prompt_toolkit.application import get_app
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from rich.console import Console, RenderableType
from rich.panel import Panel
from rich.text import Text

from config import RUNTIME_DIR
from model_config import ModelPicker, activate_config
from terminal_program_map import load_program_map


MODEL_SETUP_REQUIRED = "Run /menus to configure a model runner first."
logger = logging.getLogger(f"haystack.{__name__}")
MENU_ERRORS = (OSError, ValueError, KeyError, TypeError, yaml.YAMLError)


YAML_DATA = load_program_map()
CLI_UI_DATA = YAML_DATA["cli_ui"]


def get_root_options() -> dict:
    options = {}
    for label, option in CLI_UI_DATA["menus"].items():
        options[label] = option

    return options


def get_menu_panel(title: str, options: dict, selected: int = None) -> Panel:
    text = Text()
    for index, label in enumerate(options):
        current = index == selected  # Check if the menu is currently selected
        text.append(
            f"{'› ' if current else '  '}{label}\n", style="bold cyan" if current else ""
        )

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


def bind_menus(
    keys: KeyBindings,
    picker: ModelPicker,
    get_log_path: Callable[[], Path],
    show: Callable[[RenderableType | None], None],
    switch_session: Callable[[Path], None],
    set_busy: Callable[[bool], None]
) -> tuple[Callable[[], bool], Callable[[str], bool]]:
    """Bind interactive menu controls and return the visibility and input callbacks."""
    runtime_dir = get_log_path().parent.parent.resolve()
    options: dict[str, Any] = {}
    title = "Menus"
    index = 0
    placeholder: str | None = None

    def menu_visible() -> bool:
        return bool(options) or picker.visible

    def show_choices(menu_title: str, choices: dict[str, Any]) -> None:
        nonlocal title, options, index
        title, options, index = menu_title, choices, 0
        show(get_menu_panel(title, options, 0 if options else None))

    def show_error(error: Exception) -> None:
        show(Text(f"Terminal menu error: {error}", style="red"))

    def open_menu() -> None:
        nonlocal placeholder, options
        placeholder, options = None, {}
        picker.visible = False
        show_choices("Menus", get_root_options())

    def activate_session(directory: Path) -> None:
        switch_session(directory)
        show(Text(f"Session active: {directory.name}", style="green"))

    def submit_session_name(name: str) -> None:
        nonlocal placeholder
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
            submit_session_name(message)
            return True

        return False

    async def activate_selection(config: dict[str, Any], log_path: Path) -> None:
        await asyncio.to_thread(activate_config, config, log_path)
        picker.apply_config(config)

        summary = Text(
            f"{config['model']} · {config['name']}\n{config['api_base_url']}\nReasoning: {config['reasoning']}"
        )
        show(Panel(summary, title="Model ready", title_align="left", border_style="cyan"))
        set_busy(False)

    def activate_model(config: dict[str, Any]) -> None:
        try:
            log_path = get_log_path()
            show(Panel(Text(config["model"]), title="Starting model", border_style="cyan"))
            set_busy(True)
            get_app().create_background_task(activate_selection(config, log_path))

        except MENU_ERRORS as error:
            set_busy(False)
            show_error(error)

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
            if title == "Use existing session":
                activate_session(option)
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
            elif label == "Configure or switch models":
                show(picker.open(menu_name=label))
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

    picker.bind(keys, show, activate_model)

    return menu_visible, handle_input
