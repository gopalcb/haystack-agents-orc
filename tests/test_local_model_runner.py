import os
from pathlib import Path
import socket
from subprocess import Popen
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from config import load_appconfig
from services import model_server_config as server


def test_model_lifecycle() -> None:
    config = load_appconfig()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    runner = {
        **config["runners"]["local"], "runner": "local", "host": "127.0.0.1", "port": port,
        "api_base_url": f"http://127.0.0.1:{port}/v1",
    }
    models_dir = Path(config["models_directory"]).expanduser()
    first = {**runner, "model": "Phi-4-mini-instruct-4bit", "api_model": str(models_dir / "Phi-4-mini-instruct-4bit")}
    second = {**runner, "model": "Qwen3.5-4B-MLX-4bit", "api_model": str(models_dir / "Qwen3.5-4B-MLX-4bit")}

    processes = []

    def capture_process(*args, **kwargs):
        process = Popen(*args, **kwargs)
        processes.append(process)
        return process

    with TemporaryDirectory() as cache, patch.dict(os.environ, {"HF_HUB_CACHE": cache}):
        with patch.object(server.subprocess, "Popen", side_effect=capture_process):
            try:
                server.run_model_server(first)
                assert server.verify_model_server(first)
                server.run_model_server(second)
                assert len(processes) == 1

            finally:
                for process in processes:
                    process.terminate()
                    process.wait(timeout=5)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([unittest.FunctionTestCase(test_model_lifecycle)])
