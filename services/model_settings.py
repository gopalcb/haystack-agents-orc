"""Store the active model route in SQLite and publish its API configuration."""

from contextlib import closing
from dataclasses import asdict, dataclass
import json
import logging
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from .local_model_runner import HOST, MODELS_DIR, PORT
from .sqlite_paths import DATA_DIR


logger = logging.getLogger(f"haystack.{__name__}")
DB_PATH = DATA_DIR / "models.db"
CONFIG_PATH = DATA_DIR.parent / "model-config.json"
ASUS_FORWARD_PORT = 16669


@dataclass(frozen=True)
class ModelRunner:
    name: str
    backend: str
    host: str
    port: int
    ssh_target: str | None = None
    context_window: int | None = None

    @property
    def api_base_url(self) -> str:
        if self.ssh_target:
            return f"http://127.0.0.1:{ASUS_FORWARD_PORT}/v1"

        return f"http://{self.host}:{self.port}/v1"


LOCAL_RUNNER = ModelRunner("gb-macbook-air-16gb", "mlx", HOST, PORT)
REMOTE_RUNNER = ModelRunner("asus-rog-16gb", "llama.cpp", "192.168.68.50", 6669, "gb@192.168.68.50", 4096)
RUNNERS = {runner.name: runner for runner in (LOCAL_RUNNER, REMOTE_RUNNER)}


@dataclass(frozen=True)
class ModelConfig:
    runner: ModelRunner
    model: str
    reasoning: str
    models: tuple[str, ...]
    served_model: str | None = None

    @property
    def api_model(self) -> str:
        if self.runner.backend == "mlx":
            return str(MODELS_DIR / self.model)

        return self.served_model or self.model


def save_config(config: ModelConfig) -> None:
    """Commit the active selection and export the database record atomically to JSON."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with closing(sqlite3.connect(DB_PATH)) as database, database:
            database.execute("BEGIN IMMEDIATE")
            database.execute("""
                CREATE TABLE IF NOT EXISTS model_runners (
                    name TEXT PRIMARY KEY, backend TEXT, host TEXT, port INTEGER,
                    ssh_target TEXT, context_window INTEGER
                )
            """)
            database.execute("""
                CREATE TABLE IF NOT EXISTS active_model (
                    id INTEGER PRIMARY KEY CHECK (id = 1), runner TEXT REFERENCES model_runners(name),
                    model TEXT, reasoning TEXT, models TEXT, served_model TEXT
                )
            """)
            if "served_model" not in {column[1] for column in database.execute("PRAGMA table_info(active_model)")}:
                database.execute("ALTER TABLE active_model ADD COLUMN served_model TEXT")

            database.executemany("""
                INSERT OR IGNORE INTO model_runners VALUES
                    (:name, :backend, :host, :port, :ssh_target, :context_window)
            """, [asdict(runner) for runner in RUNNERS.values()])
            database.execute(
                "INSERT OR REPLACE INTO active_model VALUES (1, ?, ?, ?, ?, ?)",
                (config.runner.name, config.model, config.reasoning, json.dumps(config.models), config.served_model)
            )
            database.row_factory = sqlite3.Row
            row = dict(database.execute("""
                SELECT r.*, a.model, a.reasoning, a.models, a.served_model FROM active_model a
                JOIN model_runners r ON a.runner = r.name WHERE a.id = 1
            """).fetchone())
            runner = config.runner
            row.update(models=json.loads(row["models"]), api_base_url=runner.api_base_url,
                       chat_completions_url=f"{runner.api_base_url}/chat/completions", api_model=config.api_model)
            if runner.ssh_target:
                row["forward_port"] = ASUS_FORWARD_PORT

            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=CONFIG_PATH.parent, delete=False) as output:
                temporary = Path(output.name)
                json.dump(row, output, indent=2)
                output.write("\n")

        temporary.replace(CONFIG_PATH)
        logger.info("Saved model %s on %s", config.model, config.runner.name)

    except (OSError, sqlite3.Error):
        logger.exception("Could not save model runner configuration")
        raise

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_config() -> ModelConfig | None:
    """Read the exported route, returning None when terminal setup is needed."""
    try:
        record = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        runner = RUNNERS[record["name"]]
        if record["api_base_url"] != runner.api_base_url:
            raise ValueError("Model API URL does not match the runner")

        model = record["model"]
        reasoning = record["reasoning"]
        models = record["models"]
        if (not isinstance(models, list) or not all(isinstance(item, str) for item in models)
                or model not in models or reasoning not in {"Default", "On", "Off"}):
            raise ValueError("Invalid model selection")

        served_model = record.get("served_model")
        if served_model is not None and (not isinstance(served_model, str) or not served_model):
            raise ValueError("Invalid served model ID")

        return ModelConfig(runner, model, reasoning, tuple(models), served_model)

    except FileNotFoundError:
        return None

    except (OSError, KeyError, TypeError, ValueError) as error:
        logger.warning("Model configuration needs setup (%s)", error)

        return None
