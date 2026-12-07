from collections.abc import Callable
import json
import logging
from pathlib import Path
from typing import Any

from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from remote_model_runner import (
    activate_model,
    run_selected_model_if_not_running,
    stop_model,
    verify_model_running,
)
import config as project_config
from config import load_model_config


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


def get_context_window(config: dict[str, Any]) -> int | None:
    limit = config.get("context_window")
    if limit is not None or config.get("backend") != "mlx":
        return limit

    config_path = Path(config["api_model"]) / "config.json"
    try:
        metadata = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    for section in (metadata.get("text_config"), metadata):
        limit = section.get("max_position_embeddings")
        if type(limit) is int and limit > 0:
            return limit

    return None


def save_model_config(config: dict[str, Any]) -> None:
    project_config.save_json(project_config.MODEL_CONFIG_PATH, config)
    logger.info("Saved model %s on %s", config["model"], config["name"])


def load_models() -> list[dict[str, Any]]:
    """Read selectable models from the catalog."""
    logger.info("[frontier-log] Loading models")
    catalog = json.loads(Path(__file__).with_name("model_data.json").read_text(encoding="utf-8"))
    models_dir = Path(catalog["models_directory"]).expanduser()
    models = []
    for data in catalog["machines"].values():
        runner = data["runner"]
        names = list(data["models"])
        for name, model in data["models"].items():
            models.append(_model_config(runner, name, model["reasoning"], names, models_dir, model.get("api_model")))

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
    if not is_local:
        try:
            logger.info(f"[frontier-log] Stopping model")
            stop_model()
        except OSError:
            logger.exception("[frontier-log] ASUS is active, but the local MLX process could not be stopped")


def configure_inline(console: Console) -> dict[str, Any] | None:
    models = load_models()
    text = Text("\n".join(f"{index}. {model['name']} · {model['model']}" for index, model in enumerate(models, 1)))
    console.print(Panel(text, title="Select model", border_style="cyan"))
    choices = [str(index) for index in range(1, len(models) + 1)]
    choice = Prompt.ask("Select a number or q to cancel", choices=[*choices, "q"], console=console)

    return None if choice == "q" else models[int(choice) - 1]


class ModelPicker:
    def __init__(self) -> None:
        self.config: dict[str, Any] | None = None
        self.visible = False
        self.models: list[dict[str, Any]] = []
        self.index = 0

    def apply_config(self, config: dict[str, Any]) -> None:
        self.config = config

    def open(self, interactive: bool = True) -> Panel:
        self.models = load_models()
        self.index = 0
        for index, model in enumerate(self.models):
            if self._is_active(model):
                self.index = index
                break

        self.visible = interactive
        return self.panel()

    def panel(self) -> Panel:
        text = Text()
        for index, model in enumerate(self.models):
            selected = self.visible and index == self.index
            active = self._is_active(model)
            label = f"{model['name']} · {model['model']}"
            text.append(
                f"{'› ' if selected else '  '}{label}{' (active)' if active else ''}\n",
                style="bold cyan" if selected else ""
            )

        if self.visible:
            text.append("↑/↓ Move · Enter Select · Esc Cancel", style="dim")

        return Panel(text, title="Select model", border_style="cyan")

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
