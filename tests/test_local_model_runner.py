from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from config import load_appconfig
from services.model_server_config import run_local_model_server, run_model_server, stop_server, verify_model_server


def test_model_lifecycle() -> None:
    config = load_appconfig()
    runner = config["runners"]["local"]
    models_dir = Path(config["models_directory"]).expanduser()
    first = {**runner, "model": "Phi-4-mini-instruct-4bit", "api_model": str(models_dir / "Phi-4-mini-instruct-4bit")}
    second = {**runner, "model": "Qwen3.5-4B-MLX-4bit", "api_model": str(models_dir / "Qwen3.5-4B-MLX-4bit")}

    with TemporaryDirectory() as directory, (Path(directory) / "mlx.log").open("a") as output:
        try:
            first_process = run_local_model_server(first, output)
            assert first_process.poll() is None
            assert verify_model_server(first, check_model=True, timeout=120)

            run_model_server(second, output)
            assert first_process.poll() is not None
            second_process = run_local_model_server(second, output)
            assert second_process.poll() is None
            assert verify_model_server(second, check_model=True, timeout=120)

            run_model_server(second, output)
            assert run_local_model_server(second, output) is second_process

        finally:
            stop_server()

        assert second_process.poll() is not None


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([unittest.FunctionTestCase(test_model_lifecycle)])
