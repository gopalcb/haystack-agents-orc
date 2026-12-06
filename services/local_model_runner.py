import errno
import http.client
import json
import logging
import socket
import subprocess
import sys
from pathlib import Path
from threading import RLock
from time import monotonic, sleep
from typing import TextIO


PORT = 8080
python_executable: Path = Path(sys.executable)

MODELS_DIR = Path("/Users/gb/models")
HOST = "127.0.0.1"
BASE_URL = f"http://{HOST}:{PORT}/v1"
STARTUP_TIMEOUT = 120
logger = logging.getLogger(f"haystack.{__name__}")

_lock = RLock()
_process: subprocess.Popen | None = None
_model: Path | None = None


def ensure_model_server(model: str | Path, output: TextIO | None = None) -> None:
    """Reuse a healthy MLX endpoint or start the requested model."""
    if _server_is_healthy(timeout=1):
        logger.debug("Reusing healthy MLX server at %s", BASE_URL)

        return

    try:
        run_model(model, output=output)

    except OSError as error:
        # A server from another terminal may have started after the health check.
        if error.errno != errno.EADDRINUSE or not _server_is_healthy(timeout=1):
            logger.debug("Could not start an MLX server at %s (errno=%s)", BASE_URL, error.errno)
            raise

        logger.info("Reusing the MLX server that became ready at %s", BASE_URL)


def activate_model(model: str, output: TextIO | None = None) -> None:
    """Start or switch the managed server, or verify the model on an external server."""
    target = (MODELS_DIR / model).resolve()
    with _lock:
        previous_process = _process
        if _process is not None and _process.poll() is None and _model != target:
            run_model(model, terminate_existing=True, output=output)
        else:
            ensure_model_server(model, output=output)

        # Health only checks the generator thread. Inference confirms the weights are ready.
        connection = http.client.HTTPConnection(HOST, PORT, timeout=STARTUP_TIMEOUT)
        try:
            connection.request(
                "POST", "/v1/chat/completions",
                json.dumps({"model": str(MODELS_DIR / model), "messages": [{"role": "user", "content": "Hi"}],
                            "max_tokens": 1}),
                {"Content-Type": "application/json"}
            )
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f"The server at {BASE_URL} could not load {model} (HTTP {response.status}).")

            result = json.loads(response.read())
            if result.get("model") != str(MODELS_DIR / model) or not result.get("choices"):
                raise RuntimeError(f"The server at {BASE_URL} did not confirm that it can serve {model}.")

        except (OSError, RuntimeError, ValueError, http.client.HTTPException):
            logger.debug("MLX readiness probe failed for %s", model)
            if _process is not previous_process:
                stop_model()

            raise

        finally:
            connection.close()


def run_model(
    model: str | Path, terminate_existing: bool = False, output: TextIO | None = None
) -> subprocess.Popen:
    """Start or reuse a local MLX model. Replacing it requires terminate_existing."""
    global _process, _model

    model_path = (MODELS_DIR / Path(model).expanduser()).resolve()
    if not (model_path / "config.json").is_file():
        logger.error("MLX model configuration is missing for %s", model_path.name)
        raise FileNotFoundError(f"No MLX model config found in {model_path}")

    with _lock:
        if _process is not None and _process.poll() is None:
            if _model == model_path:
                logger.debug("Reusing managed MLX model %s", model_path.name)

                return _process

            if not terminate_existing:
                logger.warning("MLX server already has a different managed model")
                raise RuntimeError(f"Model {_model} is already running on {BASE_URL}")

            stop_model()

        logger.info("Starting MLX model %s at %s", model_path.name, BASE_URL)
        # An existing listener could answer the new server's health check.
        with socket.socket() as port_check:
            port_check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            port_check.bind((HOST, PORT))

        _process = subprocess.Popen(
            [
                str(python_executable),
                "-u",
                "-m",
                "mlx_lm.server",
                "--model",
                str(model_path),
                "--host",
                HOST,
                "--port",
                str(PORT),
            ],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT if output is not None else None,
        )
        _model = model_path

        try:
            _wait_until_ready(_process, model_path)

        except BaseException:
            logger.exception("MLX model %s did not start", model_path.name)
            stop_model()
            raise

        logger.info("MLX model %s is ready", model_path.name)

        return _process


def stop_model() -> None:
    """Stop the MLX server started by run_model and wait for it to exit."""
    global _process, _model

    with _lock:
        if _process is not None and _process.poll() is None:
            logger.info("Stopping managed MLX server")
            _process.terminate()
            try:
                _process.wait(timeout=5)

            except subprocess.TimeoutExpired:
                logger.warning("MLX server did not stop in time; terminating it")
                _process.kill()
                _process.wait()

        _process = None
        _model = None


def _wait_until_ready(process: subprocess.Popen, model: Path) -> None:
    deadline = monotonic() + STARTUP_TIMEOUT
    while (remaining := deadline - monotonic()) > 0:
        return_code = process.poll()
        if return_code is not None:
            raise RuntimeError(f"MLX server for {model} exited with status {return_code}")

        if _server_is_healthy(timeout=min(1, remaining)) and process.poll() is None:

            return
        sleep(min(0.1, max(0, deadline - monotonic())))

    raise TimeoutError(f"MLX server for {model} did not become ready at {BASE_URL}")


def _server_is_healthy(timeout: float) -> bool:
    connection = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        connection.request("GET", "/health")

        return connection.getresponse().status == 200

    except (OSError, http.client.HTTPException) as error:
        logger.debug("MLX health probe did not succeed (%s)", type(error).__name__)

        return False

    finally:
        connection.close()
