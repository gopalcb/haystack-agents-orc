from pathlib import Path
import json


# Resolve the directory containing this config.py file
ROOT_DIR: Path = Path(__file__).resolve().parent

# Root directory paths
RUNTIME_DIR: Path = ROOT_DIR / ".runtime"
LOGS_DIR: Path = RUNTIME_DIR / "logs"
TURN_DIR: Path = RUNTIME_DIR / "turns"
AGENTS_DIR: Path = ROOT_DIR / "agents"
DATA_DIR: Path = ROOT_DIR / "data"
DOCS_DIR: Path = ROOT_DIR / "docs"
SKILLS_DIR: Path = ROOT_DIR / "skills"
STORAGE_DIR: Path = ROOT_DIR / "storage-and-analytics"
TOOLS_DIR: Path = ROOT_DIR / "tools"

REFINED_LOGS_DIR = ROOT_DIR / "chat-interface"

# Root config file paths
CONFIG_FILE: Path = ROOT_DIR / "config.json"
SILO_PATH: Path = ROOT_DIR / "silo.json"
MODEL_CONFIG_PATH: Path = ROOT_DIR / "model-config.json"


def load_model_config() -> dict:
    with MODEL_CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_silo_config() -> dict:
    with SILO_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: str | Path, data: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(data, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
