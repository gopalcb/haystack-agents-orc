"""Load terminal programs and keep their model status up to date."""

import fcntl
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml


PROGRAM_MAP_PATH = Path(__file__).with_suffix(".yaml")
logger = logging.getLogger("haystack.terminal_program_map")


def load_program_map() -> dict[str, Any]:
    with PROGRAM_MAP_PATH.open(encoding="utf-8") as source:
        program = yaml.safe_load(source)

    if not isinstance(program, dict):
        raise ValueError(f"Expected a mapping in {PROGRAM_MAP_PATH}")

    cli_ui = program.get("cli_ui")
    if (not isinstance(cli_ui, dict) or not isinstance(cli_ui.get("menus"), dict)
            or not isinstance(program.get("runners"), dict)):
        raise ValueError(f"Expected cli_ui.menus and runners mappings in {PROGRAM_MAP_PATH}")

    return program


def get_model_menu(program: dict[str, Any], name: str | None = None) -> dict[str, Any]:
    label = name or "Configure or switch models"
    menu = program["cli_ui"]["menus"].get(label)
    if not isinstance(menu, dict) or not isinstance(menu.get("submenus"), dict):
        raise ValueError(f"No model picker configured for {label}")

    return menu


def update_model_state(
    runner_name: str, model_name: str, selected: bool = False, running: bool = True
) -> None:
    """Record a model observation without replacing the runtime route."""
    try:
        directory = os.open(PROGRAM_MAP_PATH.parent, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            program = load_program_map()
            runners = program["runners"]
            options = get_model_menu(program)["submenus"]
            entry = next(
                (item for item in options.values()
                 if runners[item["runner"]]["name"] == runner_name and item["model"] == model_name),
                None,
            )
            if entry is None:
                return

            changed = False
            for item in options.values():
                if selected and item.get("selected") is not (item is entry):
                    item["selected"] = item is entry
                    changed = True

                if item is entry or (running and item["runner"] == entry["runner"]):
                    is_running = running and item is entry
                    if item.get("running") is not is_running:
                        item["running"] = is_running
                        changed = True

            if changed:
                _save_program_map(program)

        finally:
            os.close(directory)

    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
        logger.exception("Could not update model status in %s", PROGRAM_MAP_PATH)


def _save_program_map(program: dict[str, Any]) -> None:
    pending = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=PROGRAM_MAP_PATH.parent, delete=False
        ) as output:
            pending = Path(output.name)
            yaml.safe_dump(program, output, sort_keys=False, allow_unicode=True)

        pending.replace(PROGRAM_MAP_PATH)

    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
