from collections.abc import Callable
from dataclasses import replace
import logging

from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from remote_model_runner import activate_remote_model, discover_remote_models
from services.local_model_runner import MODELS_DIR, activate_model, stop_model
from services.model_settings import LOCAL_RUNNER, RUNNERS, ModelConfig, ModelRunner, save_config


CONFIGURE_RUNNER = "Configure model runner machine"
logger = logging.getLogger(f"haystack.{__name__}")


def discover_models(runner: ModelRunner) -> tuple[str, ...]:
    if runner.backend == "llama.cpp":
        return discover_remote_models(runner)

    return tuple(sorted(path.parent.name for path in MODELS_DIR.glob("*/config.json")))


def activate_config(config: ModelConfig) -> ModelConfig:
    from services.logger import run_file

    if config.runner.backend == "llama.cpp":
        served_model = activate_remote_model(config.runner, config.model)
        config = replace(config, served_model=served_model)
    else:
        with run_file.open("a", encoding="utf-8") as output:
            activate_model(config.model, output=output)

    save_config(config)
    if config.runner.backend == "llama.cpp":
        try:
            stop_model()

        except OSError:
            logger.exception("ASUS is active, but the local MLX process could not be stopped")

    return config


def choose_inline(console: Console, title: str, options: tuple[str, ...]) -> str | None:
    text = Text("\n".join(f"{index}. {option}" for index, option in enumerate(options, 1)))
    console.print(Panel(text, title=title))
    choices = [str(index) for index in range(1, len(options) + 1)]
    choice = Prompt.ask("Select a number or q to cancel", choices=[*choices, "q"], console=console)

    return None if choice == "q" else options[int(choice) - 1]


def configure_inline(console: Console, picker: "ModelPicker", configure_runner: bool = False) -> ModelConfig | None:
    runner = picker.config.runner if picker.config else LOCAL_RUNNER
    models = ()
    model = CONFIGURE_RUNNER
    if not configure_runner:
        models = picker.available_models(runner)
        model = choose_inline(console, "Select model", (*models, CONFIGURE_RUNNER))

    if model == CONFIGURE_RUNNER:
        name = choose_inline(console, CONFIGURE_RUNNER, tuple(RUNNERS))
        if name is None:
            return None

        runner = RUNNERS[name]
        with console.status(f"Checking {name}…"):
            models = discover_models(runner)

        if not models:
            raise RuntimeError(f"No models found on {name}")

        model = choose_inline(console, f"Select model · {name}", models)

    if model is None:
        return None

    reasoning = choose_inline(console, f"Reasoning · {model}", reasoning_options(model, runner))

    return ModelConfig(runner, model, reasoning, models) if reasoning else None


def reasoning_options(model: str, runner: ModelRunner = LOCAL_RUNNER) -> tuple[str, ...]:
    if runner.backend == "llama.cpp":
        return ("Default",)

    directory = MODELS_DIR / model
    for filename in ("chat_template.jinja", "tokenizer_config.json"):
        try:
            if "enable_thinking" in (directory / filename).read_text(encoding="utf-8"):
                return ("Off", "On")

        except OSError:
            continue

    return ("Default",)


class ModelPicker:
    def __init__(self) -> None:
        self.config: ModelConfig | None = None
        self.runner = LOCAL_RUNNER
        self.choosing_runner = False
        self.selection: tuple[str, str] | None = None
        self.visible = False
        self.models: tuple[str, ...] = ()
        self.levels: tuple[str, ...] = ()
        self.pending: str | None = None
        self.index = 0
        self.active = ""

    def apply_config(self, config: ModelConfig) -> None:
        self.config = config
        self.selection = (config.model, config.reasoning)

    def available_models(self, runner: ModelRunner) -> tuple[str, ...]:
        if runner.backend == "llama.cpp":
            return self.config.models if self.config and self.config.runner == runner else ()

        return discover_models(runner)

    def open(self, active: str, interactive: bool = True, runner: ModelRunner | None = None,
             models: tuple[str, ...] | None = None) -> Panel:
        self.runner = runner or (self.config.runner if self.config else LOCAL_RUNNER)
        if models is None:
            models = self.available_models(self.runner)

        self.models = tuple(sorted(set(models) | ({active} if active else set())))
        self.active = active
        self.pending = None
        self.choosing_runner = False
        self.index = self.models.index(active) if active else 0
        self.visible = interactive

        return self.panel()

    def open_runners(self) -> Panel:
        self.pending = None
        self.choosing_runner = True
        self.visible = True
        self.index = tuple(RUNNERS).index(self.config.runner.name) if self.config else 0

        return self.panel()

    def options(self) -> tuple[str, ...]:
        if self.choosing_runner:
            return tuple(RUNNERS)
        if self.pending is not None:
            return self.levels
        if self.visible:
            return (*self.models, CONFIGURE_RUNNER)

        return self.models

    def panel(self) -> Panel:
        options = self.options()
        title = f"Select model · {self.runner.name}"
        if self.choosing_runner:
            title = CONFIGURE_RUNNER
        elif self.pending is not None:
            title = f"Reasoning · {self.pending}"

        text = Text()
        for index, option in enumerate(options):
            selected = self.visible and index == self.index
            indicator = "› " if selected else "  "
            active = self.config.runner.name if self.choosing_runner and self.config else self.active
            suffix = " (active)" if option == active else ""
            text.append(f"{indicator}{option}{suffix}\n", style="bold cyan" if selected else "")

        if self.pending is not None and options == ("Default",):
            text.append("This model has no adjustable reasoning level.\n", style="dim")

        if self.visible:
            text.append("↑/↓ Move · Enter Select · Esc Cancel", style="dim")

        text.rstrip()

        return Panel(text, title=title,
                     title_align="left", border_style="cyan", padding=(0, 2))

    def bind(self, keys: KeyBindings, update: Callable[[Panel | None], None],
             activate: Callable[[tuple[str, str]], None],
             discover: Callable[[ModelRunner], None] | None = None) -> None:
        open_menu = Condition(lambda: self.visible)

        @keys.add("up", filter=open_menu, eager=True)
        @keys.add("down", filter=open_menu, eager=True)
        def move(event: KeyPressEvent) -> None:
            direction = -1 if event.key_sequence[-1].key == "up" else 1
            options = self.options()
            self.index = (self.index + direction) % len(options)
            update(self.panel())

        @keys.add("enter", filter=open_menu, eager=True)
        def choose(event: KeyPressEvent) -> None:
            option = self.options()[self.index]
            if self.choosing_runner:
                self.visible = False
                if discover is not None:
                    discover(RUNNERS[option])

                return

            if option == CONFIGURE_RUNNER and self.pending is None:
                update(self.open_runners())
                return

            if self.pending is None:
                self.pending = option
                self.levels = reasoning_options(self.pending, self.runner)
                current = self.selection[1] if self.selection and self.selection[0] == self.pending else None
                self.index = self.levels.index(current) if current in self.levels else 0
                update(self.panel())
                return

            reasoning = self.levels[self.index]
            self.visible = False
            activate((self.pending, reasoning))

        @keys.add("escape", filter=open_menu, eager=True)
        def cancel(event: KeyPressEvent) -> None:
            self.visible = False
            update(None)
