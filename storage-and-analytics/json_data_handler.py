"""Read and atomically save JSON files."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import PROJECT_ROOT


CONFIG_DIR = PROJECT_ROOT / "config"


def read_config(path: str | Path) -> dict:
    """Read a JSON object from config/ or from an absolute path."""
    with (CONFIG_DIR / path).open(encoding="utf-8") as source:
        data = json.load(source)

    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")

    return data


def save_config(path: str | Path, data: dict) -> None:
    """Publish a complete JSON record atomically in its destination directory."""
    path = CONFIG_DIR / path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            json.dump(data, output, indent=2, default=str)
            output.write("\n")

        temporary.replace(path)

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
