"""Discover and start the ASUS llama.cpp router over SSH."""

import json
import logging
from pathlib import PurePosixPath
import shlex
import subprocess
from tempfile import TemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from services.model_settings import ASUS_FORWARD_PORT, ModelRunner
from services.sqlite_paths import DATA_DIR


logger = logging.getLogger(f"haystack.{__name__}")
STARTUP_TIMEOUT = 120
SSH_STARTUP_TIMEOUT = 35
CONTROL_SOCKET = DATA_DIR / ".asus-model-ssh"
SSH_OPTIONS = ("-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "IgnoreUnknown=UseKeychain",
               "-o", "UseKeychain=yes")
MODEL_INVENTORY = r"""find -L "$HOME/models" -maxdepth 1 -type f -iname '*.gguf' -printf '%f\0'"""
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
bin=$(find "$HOME/llama.cpp" -type f -name llama-server -exec test -x {} \\; -print -quit)
if [ -z "$bin" ]; then
    echo "llama-server not found under ~/llama.cpp" >&2
    exit 1
fi
test -d "$HOME/models" || { echo "Model directory ~/models not found" >&2; exit 1; }
log="$HOME/llama-$port.log"
nohup flock -n "$HOME/.llama-$port.lock" "$bin" \\
    --models-dir "$HOME/models" --models-max 1 --jinja \\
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
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError(f"Unexpected JSON response from {url}")

            return result

    except HTTPError as error:
        with error:
            raise RuntimeError(f"{url} returned HTTP {error.code}: {error.read(1000).decode(errors='replace')}") from error


def run_ssh(runner: ModelRunner, command: str, script: str | None = None) -> str:
    """Run a remote command with the Mac's existing OpenSSH authentication."""
    try:
        result = subprocess.run(
            ["ssh", *SSH_OPTIONS, runner.ssh_target, command],
            input=script, stdin=subprocess.DEVNULL if script is None else None,
            capture_output=True, text=True, timeout=SSH_STARTUP_TIMEOUT
        )

    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"SSH command on {runner.ssh_target} timed out.") from error

    if result.returncode:
        raise RuntimeError(f"SSH command on {runner.ssh_target} failed: {result.stderr.strip()}")

    return result.stdout


def discover_remote_models(runner: ModelRunner) -> tuple[str, ...]:
    """List standalone GGUF files without starting llama.cpp or opening an API connection."""
    files = run_ssh(runner, MODEL_INVENTORY).split("\0")
    models = {PurePosixPath(filename).stem for filename in files
              if filename.lower().endswith(".gguf") and not filename.lower().startswith("mmproj")}
    if not models:
        raise RuntimeError(f"No GGUF files found in ~/models on {runner.name}")

    return tuple(sorted(models))


def forward_is_running(runner: ModelRunner) -> bool:
    if not CONTROL_SOCKET.exists():
        return False

    result = subprocess.run(
        ["ssh", *SSH_OPTIONS, "-S", str(CONTROL_SOCKET), "-O", "check", runner.ssh_target],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=5
    )

    return result.returncode == 0


def ensure_forward(runner: ModelRunner) -> None:
    """Reuse or start a persistent loopback-only forward to the ASUS API."""
    if forward_is_running(runner):
        return

    CONTROL_SOCKET.parent.mkdir(parents=True, exist_ok=True)
    forward = f"127.0.0.1:{ASUS_FORWARD_PORT}:{runner.host}:{runner.port}"
    with TemporaryFile() as errors:
        result = subprocess.run(
            ["ssh", *SSH_OPTIONS, "-fNM", "-S", str(CONTROL_SOCKET), "-o", "ExitOnForwardFailure=yes",
             "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-L", forward, runner.ssh_target],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors, timeout=15
        )
        if result.returncode and not forward_is_running(runner):
            errors.seek(0)
            detail = errors.read().decode(errors="replace").strip()
            raise RuntimeError(f"Could not open SSH forward on 127.0.0.1:{ASUS_FORWARD_PORT}: {detail}")

    logger.info("SSH forward ready at %s for %s", runner.api_base_url, runner.name)


def list_models(runner: ModelRunner) -> dict[str, str]:
    """Map GGUF filenames and model identifiers to the API's exact IDs."""
    result = request_json(f"{runner.api_base_url}/models", 4)
    models = {}
    for item in result.get("data", []):
        if not isinstance(item, dict) or not isinstance(model_id := item.get("id"), str) or not model_id:
            continue

        models[model_id] = model_id
        models.setdefault(PurePosixPath(model_id).name.removesuffix(".gguf"), model_id)
        path = item.get("path")
        if isinstance(path, str) and path.lower().endswith(".gguf"):
            models.setdefault(PurePosixPath(path).stem, model_id)

    if not models:
        raise RuntimeError(f"No models found through the SSH forward at {runner.api_base_url}/models")

    return models


def ensure_remote_models(runner: ModelRunner) -> dict[str, str]:
    """Check the tunneled API and start the remote router on demand."""
    ensure_forward(runner)
    try:
        return list_models(runner)

    except (URLError, ConnectionResetError, ConnectionRefusedError, TimeoutError):
        logger.info("Tunneled model API is unavailable. Checking llama.cpp on %s over SSH.", runner.name)

    command = shlex.join(["bash", "-s", "--", runner.host, str(runner.port), str(runner.context_window)])
    logger.info("%s on %s", run_ssh(runner, command, START_ROUTER).strip(), runner.name)
    try:
        return list_models(runner)

    except (URLError, ConnectionResetError, ConnectionRefusedError, TimeoutError) as error:
        raise RuntimeError(f"llama.cpp responded on {runner.name}, but the SSH forward at "
                           f"{runner.api_base_url}/models failed. Check SSH TCP forwarding.") from error


def activate_remote_model(runner: ModelRunner, model: str) -> str:
    """Load the chosen GGUF on demand, verify chat, and return its API model ID."""
    model_id = ensure_remote_models(runner).get(model)
    if model_id is None:
        raise RuntimeError(f"The llama.cpp catalog on {runner.name} does not serve {model}. "
                           "Check the running router's model directory.")

    result = request_json(
        f"{runner.api_base_url}/chat/completions", STARTUP_TIMEOUT,
        {"model": model_id, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1}
    )
    if not result.get("choices"):
        raise RuntimeError(f"{runner.name} did not return a completion for {model}")

    return model_id
