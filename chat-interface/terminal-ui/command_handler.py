import asyncio
from collections.abc import Callable, Coroutine
import logging
from pathlib import Path
from typing import Any, Literal

from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from model_config import ModelPicker, activate_config, configure_inline, get_context_window
from services.agent_runtime import RuntimeWrapper


COMMAND_HELP = "/models  ·  /context  ·  /clear"
MODEL_SETUP_REQUIRED = "Run /models to configure a model runner first."
logger = logging.getLogger(f"haystack.{__name__}")


def handle_command(
    message: str,
    runtime: RuntimeWrapper,
    picker: ModelPicker,
    show: Callable[[Text], None],
    open_models: Callable[[], None],
    clear_view: Callable[[], None]
) -> Literal["quit", "handled", "prompt"]:
    """Dispatch a terminal command or identify a message to send to the model."""
    command = message.strip().lower()
    if command in {"exit", "quit"}:
        return "quit"

    if command == "/models":
        open_models()
    elif command == "/clear":
        clear_view()
        if runtime.runtime is not None and runtime.session_id is not None:
            runtime.runtime.clear_session(runtime.session_id)

        show(Text("Conversation cleared."))
    elif command == "/context":
        show(context_summary(runtime, picker))
    elif command:
        return "prompt"

    return "handled"


def context_summary(runtime: RuntimeWrapper, picker: ModelPicker) -> Text:
    config = picker.config or {}
    model_key = config.get("model", "unconfigured")
    limit = get_context_window(config)
    used = None
    if runtime.runtime is not None and runtime.session_id is not None:
        for message in reversed(runtime.runtime.get_history(runtime.session_id)):
            if message.is_from("assistant"):
                usage = message.meta.get("usage") or {}
                used = usage.get("total_tokens")
                if used is None and "prompt_tokens" in usage and "completion_tokens" in usage:
                    used = usage["prompt_tokens"] + usage["completion_tokens"]

                break

    window = f"{limit:,} tokens" if limit is not None else "unknown"
    usage = f"{used:,} tokens" if used is not None else "unavailable"

    return Text(f"Context window for {model_key}\nModel limit: {window}\nLast model request: {usage}")


def open_inline_models(console: Console, log_path: Path, picker: ModelPicker, use_setup: bool) -> None:
    """Show the catalog or run the numbered picker when input is interactive."""
    if not use_setup:
        console.print(picker.open(interactive=False))
        return

    try:
        config = configure_inline(console)
        if config is None:
            return

        with console.status(f"Starting {config['model']} on {config['name']}…"):
            activate_config(config, log_path)

    except (EOFError, KeyboardInterrupt):
        return

    except Exception as error:
        logger.exception("Inline model setup failed")
        console.print(Text(f"Model setup failed: {error}\nUse /models to retry.", style="red"))

    else:
        picker.apply_config(config)
        console.print(Text(f"Model ready: {config['model']} · {config['api_base_url']}", style="green"))


def bind_model_picker(
    keys: KeyBindings,
    log_path: Path,
    picker: ModelPicker,
    update_panel: Callable[[Panel | None], None],
    set_busy: Callable[[bool], None],
    start_task: Callable[[Coroutine], asyncio.Task]
) -> None:
    """Bind picker controls and start model activation without blocking the terminal."""
    async def activate_selection(config: dict[str, Any]) -> None:
        try:
            await asyncio.to_thread(activate_config, config, log_path)

        except Exception as error:
            logger.exception("Could not activate %s on %s", config['model'], config['name'])
            update_panel(Panel(Text(f"{config['model']}\n{error}\nUse /models to retry."),
                               title="Model setup failed", border_style="red"))

        else:
            picker.apply_config(config)
            text = Text(
                f"{config['model']} · {config['name']}\n{config['api_base_url']}\nReasoning: {config['reasoning']}"
            )
            update_panel(Panel(text, title="Model ready", title_align="left", border_style="cyan"))

        finally:
            set_busy(False)

    def start_selection(config: dict[str, Any]) -> None:
        set_busy(True)
        update_panel(Panel(Text(config['model']), title="Starting model", border_style="cyan"))
        start_task(activate_selection(config))

    picker.bind(keys, update_panel, start_selection)
