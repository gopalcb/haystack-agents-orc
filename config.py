import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml


# Resolve the directory containing this config.py file
ROOT_DIR: Path = Path(__file__).resolve().parent

# Root directory paths
RUNTIME_DIR: Path = ROOT_DIR / ".runtime"
AGENTS_DIR: Path = ROOT_DIR / "agents"
DATA_DIR: Path = ROOT_DIR / "data"
DOCS_DIR: Path = ROOT_DIR / "docs"
SKILLS_DIR: Path = ROOT_DIR / "skills"
STORAGE_DIR: Path = ROOT_DIR / "logging"
TOOLS_DIR: Path = ROOT_DIR / "tools"

APP_CONFIG_PATH = ROOT_DIR / "appconfig.yaml"
KEYS_PATH = ROOT_DIR / ".keys_for_local_use"


def load_appconfig() -> dict:
    config = yaml.safe_load(APP_CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"Expected a mapping in {APP_CONFIG_PATH}")

    return config


def update_appconfig(changes: dict) -> None:
    """Replace the supplied top-level sections with one atomic write."""
    directory = os.open(APP_CONFIG_PATH.parent, os.O_RDONLY)
    pending = None
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        config = load_appconfig()
        config.update(changes)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=APP_CONFIG_PATH.parent, delete=False) as output:
            pending = Path(output.name)
            yaml.safe_dump(config, output, sort_keys=False, allow_unicode=True)

        pending.replace(APP_CONFIG_PATH)

    finally:
        os.close(directory)
        if pending is not None:
            pending.unlink(missing_ok=True)


def load_local_key(name: str) -> str | None:
    value = os.getenv(name, "").strip()
    if value:
        return value

    if KEYS_PATH.is_file():
        for line in KEYS_PATH.read_text(encoding="utf-8").splitlines():
            variable, _, value = line.strip().removeprefix("export ").partition("=")
            if variable.strip() != name:
                continue

            value = value.strip()
            if value.startswith('"') and value.endswith('"'):
                return json.loads(value) or None

            return value.removeprefix("'").removesuffix("'") or None

    return None


def resolve_config_key(value: str | None) -> str | None:
    if value and value.startswith("${") and value.endswith("}"):
        return load_local_key(value[2:-1])

    return value


def save_json(path: str | Path, data: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(data, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
