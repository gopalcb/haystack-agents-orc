import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "chat-interface" / "terminal-ui"))

from remote_model_runner import BASE_URL, MODELS_DIR, run_model, stop_model
import terminal_program_map


def _complete(model: Path) -> None:
    request = Request(
        f"{BASE_URL}/completions",
        data=json.dumps({"model": str(model), "prompt": "Hello", "max_tokens": 1}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=120) as response:
        result = json.load(response)

    assert result["model"] == str(model)
    assert result["choices"]


def test_model_lifecycle() -> None:
    with TemporaryDirectory() as directory:
        program_map = Path(directory) / "terminal_program_map.yaml"
        program_map.write_bytes(terminal_program_map.PROGRAM_MAP_PATH.read_bytes())
        with patch.object(terminal_program_map, "PROGRAM_MAP_PATH", program_map):
            _verify_lifecycle()


def _running_local_models() -> list[str]:
    program = terminal_program_map.load_program_map()
    options = terminal_program_map.get_model_menu(program)["submenus"].values()
    return [option["model"] for option in options if option["runner"] == "local" and option["running"]]


def _verify_lifecycle() -> None:
    first_model = MODELS_DIR / "Phi-4-mini-instruct-4bit"
    second_model = MODELS_DIR / "Qwen3.5-4B-MLX-4bit"

    try:
        first_process = run_model(first_model.name)
        assert first_process.poll() is None
        assert _running_local_models() == [first_model.name]
        _complete(first_model)

        try:
            run_model(second_model.name, False)
        except RuntimeError as error:
            assert "already running" in str(error)
        else:
            raise AssertionError("Expected the running model to block replacement")
        
        assert first_process.poll() is None
        _complete(first_model)

        second_process = run_model(second_model.name, True)
        assert first_process.poll() is not None
        assert second_process.poll() is None
        assert _running_local_models() == [second_model.name]
        _complete(second_model)

        assert run_model(second_model, True) is second_process
        assert second_process.poll() is None
    finally:
        stop_model()

    assert _running_local_models() == []


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([unittest.FunctionTestCase(test_model_lifecycle)])
