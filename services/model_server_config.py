"""Start, verify, and stop local MLX and LAN llama.cpp model servers."""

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
from urllib.request import ProxyHandler, Request, build_opener

import yaml

from config import ROOT_DIR


logger = logging.getLogger(__name__)
_STARTUP_TIMEOUT = 120
_SSH_OPTIONS = (
    "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
    "-o", "IgnoreUnknown=UseKeychain", "-o", "UseKeychain=yes",
)
_PROGRAM_MAP_PATH = ROOT_DIR / "chat-interface" / "terminal-ui" / "terminal_program_map.yaml"
_http = build_opener(ProxyHandler({}))
_lock = RLock()
_local_process: subprocess.Popen | None = None
_local_target: tuple[str, int, Path] | None = None

_START_LAN_SERVER = """
set -eu
host=$1
port=$2
url="http://$host:$port/v1/models"
command -v curl >/dev/null || { echo "curl is required to check the LAN model server" >&2; exit 1; }
if curl --noproxy '*' -fsS --max-time 2 "$url" >/dev/null 2>&1; then
    exit 0
fi

log="$HOME/llama-$port.log"
nohup flock -n "$HOME/.llama-$port.lock" "$4" \
    --models-dir "$5" --models-max 1 --jinja \
    --host "$host" --port "$port" --threads -1 --threads-batch "$(nproc)" \
    --n-gpu-layers auto --fit on --ctx-size "$3" --batch-size 512 --ubatch-size 128 \
    --flash-attn auto --parallel 1 >>"$log" 2>&1 </dev/null &
deadline=$((SECONDS + 20))
while (( SECONDS < deadline )); do
    if curl --noproxy '*' -fsS --max-time 2 "$url" >/dev/null 2>&1; then
        exit 0
    fi
    sleep 1
done
echo "llama.cpp did not respond at $url. See $log." >&2
exit 1
"""


def run_local_model_server(model_details: dict, output: any = None) -> subprocess.Popen:
    """Start the requested MLX listener and wait for it to respond."""
    global _local_process, _local_target

    host, port = model_details["host"], int(model_details["port"])
    model = Path(model_details.get("api_model") or model_details["model"]).expanduser()
    models_dir = Path(model_details.get("models_directory", "~/models")).expanduser()
    model = (models_dir / model).resolve()
    target = (host, port, model)

    with _lock:
        if _local_process is not None and _local_process.poll() is None:
            if _local_target == target:
                return _local_process

            raise RuntimeError("A different local model server is already managed. Stop it before starting another.")

        # A listener on the port must not satisfy this new process's readiness check.
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((host, port))

        logger.info("Starting local MLX server for %s on %s:%s", model.name, host, port)
        process = subprocess.Popen(
            [sys.executable, "-u", "-m", "mlx_lm.server", "--model", str(model), "--host", host, "--port", str(port)],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT if output is not None else None,
        )
        _local_process, _local_target = process, target
        deadline = monotonic() + _STARTUP_TIMEOUT
        try:
            while (remaining := deadline - monotonic()) > 0:
                status = process.poll()
                if status is not None:
                    raise RuntimeError(f"Local MLX server exited with status {status}.")

                if verify_model_server(model_details, timeout=min(1, remaining)) and process.poll() is None:
                    return process

                sleep(min(0.1, remaining))

            raise TimeoutError(f"Local MLX server did not respond at {host}:{port}.")

        except BaseException:
            stop_server()
            raise


def run_lan_model_server(model_details: dict[str, Any]) -> None:
    """Start the configured llama.cpp server over SSH."""
    server = model_details.get("remote_server") or model_details
    if "binary" not in server or "models_directory" not in server:
        with _PROGRAM_MAP_PATH.open(encoding="utf-8") as source:
            defaults = yaml.safe_load(source)["remote_server"]

        server = {**defaults, **server}

    host = model_details["host"]
    port = str(int(model_details["port"]))
    target = model_details["ssh_target"]
    command = shlex.join([
        "bash", "-s", "--", host, port, str(model_details.get("context_window", 4096)),
        server["binary"], server["models_directory"],
    ])
    logger.info("Starting LAN llama.cpp server on %s:%s", host, port)
    try:
        subprocess.run(
            ["ssh", *_SSH_OPTIONS, "--", target, command],
            input=_START_LAN_SERVER, text=True, capture_output=True, timeout=35, check=True
        )

    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        raise RuntimeError(f"Could not start the LAN model server on {target}: {detail}") from error

    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"SSH startup timed out on {target}.") from error


def stop_server() -> None:
    """Stop the local server owned by this process."""
    global _local_process, _local_target

    with _lock:
        if _local_process is not None and _local_process.poll() is None:
            _local_process.terminate()
            try:
                _local_process.wait(timeout=5)

            except subprocess.TimeoutExpired:
                _local_process.kill()
                _local_process.wait()

        _local_process = _local_target = None


def verify_model_server(model_details: dict[str, Any], timeout: float = 4, check_model: bool = False) -> bool:
    """Check the listener, optionally by requesting a one-token model completion."""
    base_url = model_details.get("api_base_url")
    if not base_url:
        host = model_details["host"]
        address = f"[{host}]" if ":" in host else host
        base_url = f"http://{address}:{model_details['port']}/v1"

    base_url = base_url.rstrip("/")
    is_local = model_details.get("backend") == "mlx"
    url = f"{base_url.removesuffix('/v1')}/health" if is_local else f"{base_url}/models"
    body = None
    if check_model:
        model = model_details.get("api_model") or model_details["model"]
        url = f"{base_url}/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": "Hi"}],
            "max_tokens": 1,
        }).encode("utf-8")

    try:
        request = Request(url, data=body, headers={"Content-Type": "application/json"})
        with _http.open(request, timeout=timeout) as response:
            result = json.load(response)

    except (OSError, ValueError, http.client.HTTPException):
        return False

    if not isinstance(result, dict):
        return False

    if check_model:
        return bool(result.get("choices"))

    if is_local:
        return result.get("status") == "ok"

    return isinstance(result.get("data"), list)


def run_model_server(model_details: dict[str, Any], output: TextIO | None = None) -> None:
    """Reuse a running endpoint or start its backend, then verify the requested model."""
    backend = model_details["backend"]
    if backend not in {"mlx", "llama.cpp"}:
        raise ValueError(f"Unsupported model server backend: {backend}")

    with _lock:
        previous_process = _local_process
        if not verify_model_server(model_details):
            if backend == "mlx":
                try:
                    run_local_model_server(model_details, output)

                except OSError as error:
                    # Another process may have started the endpoint after the probe.
                    if error.errno != errno.EADDRINUSE or not verify_model_server(model_details):
                        raise
            else:
                run_lan_model_server(model_details)

        verified = False
        try:
            verified = verify_model_server(model_details, timeout=_STARTUP_TIMEOUT, check_model=True)

        finally:
            if not verified and _local_process is not previous_process:
                stop_server()

        if verified:
            return

        raise RuntimeError(f"Model server did not verify a completion for {model_details['model']}.")
