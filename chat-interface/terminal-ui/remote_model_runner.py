"""Start and verify the local MLX server and the ASUS llama.cpp router."""

import errno
import http.client
import json
import logging
from pathlib import Path
import shlex
import socket
import subprocess
import sys
from threading import RLock
from time import monotonic, sleep
from typing import Any, TextIO
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from terminal_program_map import load_program_map, update_model_state

logger = logging.getLogger(f"[model_runner]")

STARTUP_TIMEOUT = 120
SSH_STARTUP_TIMEOUT = 35
SSH_OPTIONS = (
    "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "IgnoreUnknown=UseKeychain",
    "-o", "UseKeychain=yes"
)

_catalog = load_program_map()
_local_runner = _catalog["runners"]["local"]
_remote_server = _catalog["remote_server"]

MODELS_DIR = Path(_catalog["models_directory"]).expanduser()
HOST = _local_runner["host"]
PORT = _local_runner["port"]
BASE_URL = f"http://{HOST}:{PORT}/v1"

_lock = RLock()
_process: subprocess.Popen | None = None
_model: Path | None = None

START_ROUTER = """
    set -eu
    host=$1
    port=$2
    url="http://$host:$port/v1/models"
    command -v curl >/dev/null || { echo "curl is required to check llama.cpp on the ASUS" >&2; exit 1; }
    if curl --noproxy '*' -fsS --max-time 2 "$url" >/dev/null 2>&1; then
        echo "Existing llama.cpp router is responding"
        exit 0
    fi
    bin=$4
    models_dir=$5
    log="$HOME/llama-$port.log"
    nohup flock -n "$HOME/.llama-$port.lock" "$bin" \\
        --models-dir "$models_dir" --models-max 1 --jinja \\
        --host "$host" --port "$port" --threads -1 --threads-batch "$(nproc)" \\
        --n-gpu-layers auto --fit on --ctx-size "$3" --batch-size 512 --ubatch-size 128 \\
        --flash-attn auto --parallel 1 >>"$log" 2>&1 </dev/null &
    pid=$!
    deadline=$((SECONDS + 20))
    while (( SECONDS < deadline )); do
        if curl --noproxy '*' -fsS --max-time 2 "$url" >/dev/null 2>&1; then
            echo "Started llama.cpp router"
            exit 0
        fi
        if ! kill -0 "$pid" 2>/dev/null; then
            break
        fi
        sleep 1
    done
    echo "llama.cpp did not respond on the ASUS at $url. See $log." >&2
    tail -n 12 "$log" >&2
    exit 1
"""


def request_json(url: str, timeout: float, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    logger.info("[frontier-log] Loading remote model json")
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
            if not isinstance(result, dict):
                logger.exception(f"[frontier-log] Unexpected json response from '{url}'")
                raise ValueError(f"Unexpected JSON response from {url}")

            return result

    except HTTPError as error:
        with error:
            logger.exception(f"[frontier-log] {url} returned HTTP {error.code}: {error.read(1000).decode(errors='replace')}")
            raise RuntimeError(f"{url} returned HTTP {error.code}: {error.read(1000).decode(errors='replace')}") from error


def run_ssh(runner: dict[str, Any], command: str, script: str) -> str:
    """Run a remote command with the Mac's existing OpenSSH authentication."""
    target = runner["ssh_target"]
    logger.info(f"[frontier-log] Running SSH command on '{target}'")
    try:
        result = subprocess.run(
            ["ssh", *SSH_OPTIONS, target, command],
            input=script,
            capture_output=True, text=True, timeout=SSH_STARTUP_TIMEOUT
        )

    except subprocess.TimeoutExpired as error:
        logger.exception(f"[frontier-log] SSH command on {target} timed out")
        raise TimeoutError(f"SSH command on {target} timed out.") from error

    if result.returncode:
        logger.exception(f"[frontier-log] SSH command on {target} failed: {result.stderr.strip()}")
        raise RuntimeError(f"SSH command on {target} failed: {result.stderr.strip()}")

    return result.stdout


def run_selected_model_if_not_running(runner: dict[str, Any]) -> None:
    """Reuse a reachable router or start it on the ASUS over SSH."""
    url = f"{runner['api_base_url']}/models"
    try:
        request_json(url, 4)
        return
    except (URLError, ConnectionError, TimeoutError):
        logger.info("Starting llama.cpp if needed on %s", runner['name'])

    command = shlex.join([
        "bash", "-s", "--", runner["host"], str(runner["port"]), str(runner["context_window"]),
        _remote_server["binary"], _remote_server["models_directory"],
    ])

    logger.info("%s on %s", run_ssh(runner, command, START_ROUTER).strip(), runner['name'])
    try:
        request_json(url, 4)

    except (URLError, ConnectionError, TimeoutError) as error:
        raise RuntimeError(f"llama.cpp is running on {runner['name']}, but {url} is unreachable from this machine") from error


def verify_model_running(config: dict[str, Any]) -> None:
    """Verify that the selected API model returns a completion."""
    result = request_json(
        f"{config['api_base_url']}/chat/completions", STARTUP_TIMEOUT,
        {"model": config["api_model"], "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1}
    )

    if not result.get("choices"):
        raise RuntimeError(f"{config['name']} did not return a completion for {config['model']}")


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
    model_path = MODELS_DIR / model
    target = model_path.resolve()
    model_id = str(model_path)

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
                json.dumps({"model": model_id, "messages": [{"role": "user", "content": "Hi"}],
                            "max_tokens": 1}),
                {"Content-Type": "application/json"}
            )
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f"The server at {BASE_URL} could not load {model} (HTTP {response.status}).")

            result = json.loads(response.read())
            if result.get("model") != model_id or not result.get("choices"):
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
    with _lock:
        if _process is not None and _process.poll() is None:
            if _model == model_path:
                logger.debug("Reusing managed MLX model %s", model_path.name)

                return _process

            if not terminate_existing:
                raise RuntimeError(f"Model {_model} is already running on {BASE_URL}")

            stop_model()

        logger.info("Starting MLX model %s at %s", model_path.name, BASE_URL)
        # An existing listener could answer the new server's health check.
        with socket.socket() as port_check:
            port_check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            port_check.bind((HOST, PORT))

        executable = [sys.executable, "-u", "-m", "mlx_lm.server", "--model", str(model_path), "--host", HOST, "--port", str(PORT)]
        _process = subprocess.Popen(
            executable,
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
        update_model_state(_local_runner["name"], model_path.name)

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

        if _model is not None:
            update_model_state(_local_runner["name"], _model.name, running=False)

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
    except:
        return False
    finally:
        connection.close()
