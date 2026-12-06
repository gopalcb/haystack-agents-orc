import http.client
import socket
import subprocess
import sys
from pathlib import Path
from threading import RLock
from time import monotonic, sleep


PORT = 8080
python_executable: Path = Path(sys.executable)

MODELS_DIR = Path("/Users/gb/models")
HOST = "127.0.0.1"
BASE_URL = f"http://{HOST}:{PORT}/v1"
STARTUP_TIMEOUT = 120

_lock = RLock()
_process: subprocess.Popen | None = None
_model: Path | None = None


def run_model(model: str | Path, terminate_existing: bool = False) -> subprocess.Popen:
    """Start or reuse a local MLX model. Replacing it requires terminate_existing."""
    global _process, _model

    model_path = (MODELS_DIR / Path(model).expanduser()).resolve()
    if not (model_path / "config.json").is_file():
        raise FileNotFoundError(f"No MLX model config found in {model_path}")

    with _lock:
        if _process is not None and _process.poll() is None:
            if _model == model_path:
                return _process
            
            if not terminate_existing:
                raise RuntimeError(f"Model {_model} is already running on {BASE_URL}")
            
            stop_model()

        # An existing listener could answer the new server's health check.
        with socket.socket() as port_check:
            port_check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            port_check.bind((HOST, PORT))

        _process = subprocess.Popen(
            [
                str(python_executable),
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
        )
        _model = model_path

        try:
            _wait_until_ready(_process, model_path)
        except BaseException:
            stop_model()
            raise

        return _process


def stop_model() -> None:
    """Stop the MLX server started by run_model and wait for it to exit."""
    global _process, _model

    with _lock:
        if _process is not None and _process.poll() is None:
            _process.terminate()
            try:
                _process.wait(timeout=5)
            except subprocess.TimeoutExpired:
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

        connection = http.client.HTTPConnection(HOST, PORT, timeout=min(1, remaining))
        
        try:
            connection.request("GET", "/health")
            if connection.getresponse().status == 200 and process.poll() is None:
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        sleep(min(0.1, max(0, deadline - monotonic())))

    raise TimeoutError(f"MLX server for {model} did not become ready at {BASE_URL}")
