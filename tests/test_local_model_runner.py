import json
import sys
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "chat-interface" / "terminal-ui"))

from remote_model_runner import BASE_URL, MODELS_DIR, run_model, stop_model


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
    first_model = MODELS_DIR / "Phi-4-mini-instruct-4bit"
    second_model = MODELS_DIR / "Qwen3.5-4B-MLX-4bit"

    try:
        first_process = run_model(first_model.name)
        assert first_process.poll() is None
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
        _complete(second_model)

        assert run_model(second_model, True) is second_process
        assert second_process.poll() is None
    finally:
        stop_model()


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([unittest.FunctionTestCase(test_model_lifecycle)])
