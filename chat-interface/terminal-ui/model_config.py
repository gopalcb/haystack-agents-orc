from collections.abc import Callable
import logging
from pathlib import Path
from typing import Any

from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from rich.panel import Panel
from rich.text import Text

from remote_model_runner import (
    activate_model,
    run_selected_model_if_not_running,
    stop_model,
    verify_model_running,
)
import config as project_config
from config import load_model_config
from terminal_program_map import get_model_menu, load_program_map, update_model_state


logger = logging.getLogger(f"[model_config]")


def _model_config(
    runner: dict[str, Any], model: str, reasoning: str, models: list[str], models_dir: Path, served_model: str | None
) -> dict[str, Any]:
    api_base_url = f"http://{runner['host']}:{runner['port']}/v1"
    api_model = str(models_dir / model) if runner["backend"] == "mlx" else served_model or model

    return {
        **runner,
        "model": model,
        "reasoning": reasoning,
        "models": models.copy(),
        "served_model": served_model,
        "api_base_url": api_base_url,
        "chat_completions_url": f"{api_base_url}/chat/completions",
        "api_model": api_model,
    }


def save_model_config(config: dict[str, Any]) -> None:
    project_config.save_json(project_config.MODEL_CONFIG_PATH, config)
    logger.info("Saved model %s on %s", config["model"], config["name"])


def load_models(menu_name: str | None = None, program: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Read selectable models from the catalog."""
    logger.info("[frontier-log] Loading models")
    if program is None:
        program = load_program_map()

    options = get_model_menu(program, menu_name)["submenus"].values()
    models_dir = Path(program["models_directory"]).expanduser()
    names_by_runner: dict[str, list[str]] = {}
    for option in options:
        names_by_runner.setdefault(option["runner"], []).append(option["model"])

    models = []
    for option in options:
        runner_key = option["runner"]
        models.append(_model_config(
            program["runners"][runner_key], option["model"], option["reasoning"][0],
            names_by_runner[runner_key], models_dir, option.get("api_model")
        ))

    return models


def activate_config(config: dict[str, Any], log_path: Path) -> None:
    """Start the selected server if needed, verify the model, and save its route."""
    is_local = config["backend"] == "mlx"
    if is_local:
        with log_path.open("a", encoding="utf-8") as output:
            logger.info(f"[frontier-log] Activating model: {config['model']}")
            activate_model(config["model"], output=output)
    else:
        logger.info(f"[frontier-log] Running selected model if not already running: {config['model']}")
        run_selected_model_if_not_running(config)

        logger.info(f"[frontier-log] Verifying selected model running: {config['model']}")
        verify_model_running(config)

    logger.info(f"[frontier-log] Saving config for selected model: {config['model']}")
    save_model_config(config)
    update_model_state(config["name"], config["model"], selected=True)
    if not is_local:
        try:
            logger.info(f"[frontier-log] Stopping model")
            stop_model()
        except OSError:
            logger.exception("[frontier-log] ASUS is active, but the local MLX process could not be stopped")


class ModelPicker:
    def __init__(self) -> None:
        self.config: dict[str, Any] | None = None
        self.visible = False
        self.models: list[dict[str, Any]] = []
        self.menu: dict[str, Any] = {}
        self.index = 0

    def apply_config(self, config: dict[str, Any]) -> None:
        self.config = config

    def open(self, interactive: bool = True, menu_name: str | None = None) -> Panel:
        program = load_program_map()
        self.menu = get_model_menu(program, menu_name)
        self.models = load_models(menu_name, program)
        self.index = 0
        for index, model in enumerate(self.models):
            if self._is_active(model):
                self.index = index
                break

        self.visible = interactive and bool(self.models)
        return self.panel()

    def panel(self) -> Panel:
        text = Text()
        options = self.menu.get("submenus", {})
        for index, (label, option) in enumerate(options.items()):
            selected = self.visible and index == self.index
            active = self._is_active(self.models[index])
            status = " (active)" if active else ""
            if option.get("running"):
                status += " (running)"

            text.append(
                f"{'› ' if selected else '  '}{label}{status}\n",
                style="bold cyan" if selected else ""
            )

        if self.visible:
            text.append("↑/↓ Move · Enter Select · Esc Cancel", style="dim")

        return Panel(text, title=self.menu.get("title", "Select model"), border_style="cyan")

    def _is_active(self, model: dict[str, Any]) -> bool:
        return (
            self.config is not None
            and model["name"] == self.config["name"]
            and model["model"] == self.config["model"]
        )

    def bind(
        self,
        keys: KeyBindings,
        update: Callable[[Panel | None], None],
        activate: Callable[[dict[str, Any]], None]
    ) -> None:
        open_menu = Condition(lambda: self.visible)

        @keys.add("up", filter=open_menu, eager=True)
        @keys.add("down", filter=open_menu, eager=True)
        def move(event: KeyPressEvent) -> None:
            direction = -1 if event.key_sequence[-1].key == "up" else 1
            self.index = (self.index + direction) % len(self.models)
            update(self.panel())

        @keys.add("enter", filter=open_menu, eager=True)
        def choose(event: KeyPressEvent) -> None:
            self.visible = False
            activate(self.models[self.index])

        @keys.add("escape", filter=open_menu, eager=True)
        def cancel(event: KeyPressEvent) -> None:
            self.visible = False
            update(None)
