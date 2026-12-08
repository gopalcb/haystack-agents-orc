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

import delegator
from pexpect import TIMEOUT
from yaml import YAMLError

from config import ROOT_DIR, load_appconfig, update_appconfig


logger = logging.getLogger(__name__)
_SSH_OPTIONS = (
    "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
    "-o", "IgnoreUnknown=UseKeychain", "-o", "UseKeychain=yes",
)
_http = build_opener(ProxyHandler({}))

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


def stop_server(model_details: dict) -> None:
    port = int(model_details["port"])
    pids = subprocess.check_output(["lsof", "-tiTCP", f":{port}", "-sTCP:LISTEN"], text=True).split()
    for pid in pids:
        cmd = subprocess.check_output(["ps", "-p", pid, "-o", "args="], text=True)
        if "mlx_lm.server" in cmd or "llama-server" in cmd:
            subprocess.run(["kill", pid], check=False)


def verify_model_server(model_details: dict) -> bool:
    host = model_details["host"]
    addr = f"[{host}]" if ":" in host else host
    base_url = (model_details.get("api_base_url") or f"http://{addr}:{model_details['port']}/v1").rstrip("/")
    try:
        with _http.open(Request(f"{base_url}/models"), timeout=4) as resp:
            return isinstance(json.load(resp).get("data"), list)
    except:
        return False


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

    subprocess.Popen(cmd, cwd=str(ROOT_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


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
    if not verify_model_server(model_details):
        if model_details["runner"] == "local":
            run_local_model_server(model_details)

        elif model_details["runner"] == "remote":
            run_lan_model_server(model_details)