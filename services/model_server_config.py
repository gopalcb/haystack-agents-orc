import http.client
import json
from pathlib import Path
import shlex
import subprocess
import sys
from time import sleep
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from config import ROOT_DIR, RUNTIME_DIR, load_appconfig


_SSH_OPTIONS = (
    "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
    "-o", "IgnoreUnknown=UseKeychain", "-o", "UseKeychain=yes",
)
_http = build_opener(ProxyHandler({}))
MLX_LOG_PATH = RUNTIME_DIR / "mlx-server.log"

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


def get_context_window() -> int | None:
    config = load_appconfig()
    route = config.get("active_llm_api") or {}
    if "context_window" in route:
        return route["context_window"]

    endpoint = (route.get("api_base_url") or "").rstrip("/")
    model = route.get("model")
    if not endpoint or not model:
        return None

    runners = config.get("runners", {})
    remote = runners.get("remote", {})
    if endpoint == (remote.get("api_base_url") or "").rstrip("/"):
        return remote.get("context_window")

    local = runners.get("local", {})
    if endpoint == (local.get("api_base_url") or "").rstrip("/"):
        model_dir = Path(config.get("models_directory", ROOT_DIR)).expanduser() / Path(model).expanduser()
        try:
            model_config = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))

        except (OSError, ValueError):
            return None

        if isinstance(model_config, dict):
            return (model_config.get("text_config") or {}).get(
                "max_position_embeddings", model_config.get("max_position_embeddings")
            )

        return None

    menus = config.get("cli_ui", {}).get("menus", {})
    openai = menus.get("Configure or switch OpenAI models", {})
    if endpoint == (openai.get("api_base_url") or "").rstrip("/"):
        return openai.get("submenus", {}).get(model, {}).get("context_window")

    return None


def stop_server(model_details: dict) -> None:
    port = int(model_details["port"])
    pids = subprocess.check_output(["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], text=True).split()
    for pid in pids:
        cmd = subprocess.check_output(["ps", "-p", pid, "-o", "args="], text=True)
        if "mlx_lm.server" in cmd or "llama-server" in cmd:
            subprocess.run(["kill", pid], check=False)


def verify_model_server(model_details: dict) -> bool:
    host = model_details["host"]
    addr = f"[{host}]" if ":" in host else host
    base_url = (model_details.get("api_base_url") or f"http://{addr}:{model_details['port']}/v1").rstrip("/")
    if model_details.get("runner") == "local":
        with _http.open(Request(f"{base_url.removesuffix('/v1')}/health"), timeout=4) as resp:
            return json.load(resp).get("status") == "ok"

    with _http.open(Request(f"{base_url}/models"), timeout=4) as resp:
        return isinstance(json.load(resp).get("data"), list)


def run_local_model_server(model_details: dict) -> None:
    cmd = [
        sys.executable,
        "-u",
        "-m",
        "mlx_lm.server",
        "--model",
        str(model_details.get("api_model") or model_details["model"]),
        "--host",
        model_details["host"],
        "--port",
        str(int(model_details["port"])),
    ]

    MLX_LOG_PATH.parent.mkdir(mode=0o700, exist_ok=True)
    with MLX_LOG_PATH.open("a", encoding="utf-8") as log:
        subprocess.Popen(
            cmd, cwd=str(ROOT_DIR), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def run_lan_model_server(model_details: dict) -> None:
    remote = load_appconfig().get("remote_server", {})
    binary = model_details.get("binary") or remote["binary"]
    models_dir = model_details.get("models_directory") or remote["models_directory"]

    cmd = shlex.join([
        "bash",
        "-c",
        _START_LAN_SERVER,
        "bash",
        model_details["host"],
        str(int(model_details["port"])),
        str(model_details.get("context_window", 4096)),
        binary,
        models_dir,
    ])

    subprocess.run(
        ["ssh", *_SSH_OPTIONS, "--", model_details["ssh_target"], cmd],
        cwd=str(ROOT_DIR),
        text=True,
    )


def run_model_server(model_details: dict) -> None:
    local = model_details["runner"] == "local"
    try:
        running = verify_model_server(model_details)

    except HTTPError as error:
        error.close()
        if local:
            if error.code != 503:
                raise

            stop_server(model_details)
            sleep(1)

        running = False

    except (OSError, ValueError, http.client.HTTPException):
        running = False

    if not running:
        if local:
            run_local_model_server(model_details)
            sleep(5)
            failure_message = f"MLX did not become healthy. See {MLX_LOG_PATH}."
            try:
                running = verify_model_server(model_details)

            except (OSError, ValueError, http.client.HTTPException) as error:
                raise RuntimeError(failure_message) from error

            if not running:
                raise RuntimeError(failure_message)

        elif model_details["runner"] == "remote":
            run_lan_model_server(model_details)
            sleep(5)
