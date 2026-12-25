"""Start Starlord and Jevcraft locally. Minecraft stays under the player's control."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler, urlopen
import venv
from zipfile import ZipFile

import lan

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
NODE = "node-v22.24.0-win-x64"
DIGEST = "4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366"
SEARCHJEV = "SearchJev/SearchJev-0.8B-v2"
STARLORD = "xsdfasfgsa/Starlord-0.8B-v2.1-preview"
MODEL = STARLORD
ADAPTER_SHA = None
SEARCHJEV_REV = "a0200c0044cc562437ba8172929261093864425d"
SEARCHJEV_WEIGHTS = "2ae5b61a5f4e09417f75bc47740c205eab8830f82dd2cb876ac0cc28d3d7364b"


def run(*cmd):
    subprocess.run([str(x) for x in cmd], cwd=ROOT, check=True)


def install_node():
    RUNTIME.mkdir(exist_ok=True)
    if os.name == "nt":
        home = RUNTIME / NODE
        node = home / "node.exe"
        cli = home / "node_modules/npm/bin/npm-cli.js"
        if not (home / ".complete").exists() or not (node.exists() and cli.exists()):
            print("Загружаю Node.js для Windows x64…", flush=True)
            archive = RUNTIME / (NODE + ".zip")
            with urlopen(f"https://nodejs.org/dist/v22.24.0/{NODE}.zip", timeout=120) as src, archive.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            with archive.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != DIGEST:
                    raise RuntimeError("Не совпала контрольная сумма Node.js.")
            with ZipFile(archive) as z:
                z.extractall(RUNTIME)
            (home / ".complete").touch()
            archive.unlink()
        os.environ["PATH"] = str(home) + os.pathsep + os.environ.get("PATH", "")
        npm = [node, cli]
    else:
        node, npm = shutil.which("node"), [shutil.which("npm")]
        if not node or not npm[0] or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 22:
            raise RuntimeError("Установи Node.js 22 или новее с npm.")
    lock = (ROOT / "package-lock.json").read_bytes()
    marker = ROOT / "node_modules/.starlord"
    key = hashlib.sha256(lock + (ROOT / "package.json").read_bytes()).hexdigest()
    if not marker.exists() or marker.read_text() != key:
        run(*npm, "install", "--ignore-scripts", "--no-audit", "--no-fund")
        marker.write_text(key)
    return node


def install_model():
    req = ROOT / "model/requirements.txt"
    if not PYTHON.is_file():
        print("Создаю .venv в папке проекта…", flush=True)
        venv.EnvBuilder(with_pip=True).create(ROOT / ".venv")
    marker = ROOT / ".venv/.starlord"
    key = hashlib.sha256(req.read_bytes() + str(PYTHON).encode()).hexdigest()
    if not marker.exists() or marker.read_text() != key:
        run(PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "--timeout", "120", "-r", req)
        run(PYTHON, "-m", "pip", "check")
        marker.write_text(key)


def ready():
    try:
        with build_opener(ProxyHandler({})).open("http://127.0.0.1:8000/health", timeout=3) as r:
            status = json.load(r)
        if status.get("model") != MODEL:
            return False
        if MODEL == SEARCHJEV and not ADAPTER_SHA:
            return status.get("status") in ("ok", "ready")
        if status.get("status") != "ready":
            return False
        if ADAPTER_SHA:
            adapter = status.get("adapter") or {}
            if not adapter.get("merged") or adapter.get("sha256") != ADAPTER_SHA:
                return False
            if MODEL == SEARCHJEV + "+LoRA":
                return (status.get("base_model") == SEARCHJEV
                        and status.get("revision") == SEARCHJEV_REV
                        and status.get("weights_sha256") == SEARCHJEV_WEIGHTS
                        and status.get("architecture") == "bidir"
                        and adapter.get("tensors") == 48 and adapter.get("rank") == 16
                        and adapter.get("alpha") == 32)
        return True
    except (OSError, ValueError, AttributeError):
        return False


@contextlib.contextmanager
def model(args):
    use_searchjev = args.backend == "searchjev"
    if args.external_model:
        if not ready():
            raise RuntimeError(f"Сервер {MODEL} на порту 8000 не готов.")
        yield None
        return
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 8000)) == 0:
            raise RuntimeError("Порт 8000 занят. Для запущенного сервера укажи --external-model.")
    install_model()

    cmd = [PYTHON, "model/serve.py", "--device", args.device, "--weights", args.weights]
    # Add adapter path if specified
    if args.adapter_path:
        cmd.extend(["--adapter-path", args.adapter_path])
    if use_searchjev:
        cmd.append("--use-searchjev-base")
    run(*cmd, "--download-only")
    if args.command == "install":
        yield None
        return
    log = ROOT / "runs" / f"model-{time.time_ns()}.log"
    log.parent.mkdir(exist_ok=True)
    base_model = "SearchJev" if use_searchjev else "Starlord"
    adapter_msg = f" с адаптером {args.adapter_path}" if args.adapter_path else ""
    print(f"Загружаю {base_model}{adapter_msg}. Лог → {log}", flush=True)

    with log.open("wb") as stream:
        flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen([*cmd, "--offline"], cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, **flags)
        try:
            until = time.monotonic() + 300
            while proc.poll() is None and time.monotonic() < until:
                if ready():
                    yield proc
                    return
                time.sleep(1)
            raise RuntimeError("Не удалось запустить модель. " + log.read_text(encoding="utf-8", errors="replace")[-1400:])
        finally:
            if proc.poll() is None:
                if os.name == "nt":
                    proc.terminate()
                else:
                    proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["start", "demo", "install", "test"], nargs="?", default="start")
    parser.add_argument("--world-id", default="default")
    parser.add_argument("--mc-port", default=25565, type=int)
    parser.add_argument("--goal", choices=["stone", "full"], default="stone")
    parser.add_argument("-n", type=int, default=50)
    parser.add_argument("--device", choices=["cpu", "cuda", "auto"], default="auto")
    parser.add_argument("--weights", type=Path, default=ROOT / "model/weights")
    parser.add_argument("--adapter-path", type=Path, default=None, help="Path to LoRA adapter directory")
    parser.add_argument("--name", default="Starlord", help="Bot name in Minecraft (default: Starlord)")
    parser.add_argument("--external-model", action="store_true")
    parser.add_argument("--external-world", action="store_true")
    parser.add_argument("--backend", choices=["starlord", "searchjev"], default=None)
    args = parser.parse_args()
    global MODEL, ADAPTER_SHA
    if not re.fullmatch(r"[a-zA-Z0-9_]{1,16}", args.name):
        parser.error("Ник бота должен содержать 1–16 латинских букв, цифр или знаков _")
    args.weights = args.weights.resolve()
    ADAPTER_SHA = None
    if args.adapter_path:
        args.adapter_path = args.adapter_path.resolve()
        checkpoint = args.adapter_path / "adapter_model.safetensors"
        config = args.adapter_path / "adapter_config.json"
        if not checkpoint.is_file() or not config.is_file():
            parser.error(f"Ожидались adapter_config.json и adapter_model.safetensors в {args.adapter_path}")
        with checkpoint.open("rb") as fp:
            ADAPTER_SHA = hashlib.file_digest(fp, "sha256").hexdigest()
        if args.backend is None:
            cfg = json.loads(config.read_text(encoding="utf-8-sig"))
            is_sj = (cfg.get("base_model_name_or_path") == SEARCHJEV
                     or ADAPTER_SHA == "ba60128e4631c02d1ca27138cd998eff0976a8045f4e9871c4d7e34610da0aeb")
            args.backend = "searchjev" if is_sj else "starlord"
    elif args.backend == "searchjev":
        # Retain the repository's existing mode for a separate, unadapted server.
        args.external_model = True
    args.backend = args.backend or "starlord"
    MODEL = SEARCHJEV if args.backend == "searchjev" else STARLORD
    if args.adapter_path:
        MODEL += "+LoRA"
    os.environ["JEV_MODEL"] = MODEL
    os.environ["BOT_NAME"] = args.name

    if not 1 <= args.mc_port <= 65535:
        parser.error("Некорректный порт Minecraft")

    lan.PORT = args.mc_port
    os.environ["MC_PORT"] = str(args.mc_port)
    
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", args.world_id) or not 1 <= args.n <= 2**31-1:
        parser.error("Проверь --world-id и -n.")
    if sys.version_info[:2] != (3, 11):
        parser.error("Требуется Python 3.11 x64.")
    os.environ.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1", JEV_NO_QUIET_RESTART="1")
    node = install_node()
    if args.command == "test":
        run(node, "--test", "tests/agent.test.js")
        run(node, "tests/protocol.js", "ready")
        run(node, "tests/protocol.js", "empty")
        return 0
    with model(args) as service:
        if args.command == "install":
            return 0
        run(node, "demo.js")
        if args.command == "demo":
            run(node, "tests/protocol.js", "model")
            return 0
        lan.wait_for_world(interactive=not args.external_world)
        if not ready():
            raise RuntimeError(f"Потеряно соединение с {MODEL}.")
        proc = subprocess.Popen([node, "index.js", args.world_id, args.goal, str(args.n)], cwd=ROOT)
        try:
            while proc.poll() is None:
                if service and service.poll() is not None:
                    raise RuntimeError("Сервер модели остановился. Проверь runs/model-*.log")
                time.sleep(0.5)
            return proc.returncode
        finally:
            if proc.poll() is None:
                # The foreground bot also receives Ctrl+C from the console.
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=10)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Остановлено.")
        sys.exit(130)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Ошибка запуска — {exc}", file=sys.stderr)
        sys.exit(1)
