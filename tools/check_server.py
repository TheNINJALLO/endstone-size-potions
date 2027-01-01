"""Exercise the installed wheel on a disposable Linux Bedrock server."""
import hashlib
from importlib import metadata
import json
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile

from endstone.cli.linux import LinuxBootstrap

BDS = "1.26.71.1"
ARCHIVE_HASH = "dfc2a3ff333d486442b774afac16ea1ef45bdb6f52bdd894add89573fbba2bb6"
BINARY_HASH = "e8acca93e468e523677c2958c9c93c1aab8e26e85c38a7cced9aa1c85514c765"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check(server, version):
    (server / "plugins").mkdir(exist_ok=True)
    (server / "server.properties").write_text(
        "level-name=SizeTest\nlevel-type=FLAT\nserver-port=39624\nserver-portv6=39625\n"
        "enable-lan-visibility=false\nemit-server-telemetry=false\ntransport=nethernet\n"
        "view-distance=4\ntick-distance=4\n"
    )
    (server / "endstone.toml").write_text("[settings]\n")
    boot = LinuxBootstrap(str(server), True, "", False)
    boot.executable_path.chmod(0o755)
    proc = subprocess.Popen(
        [str(boot.executable_path)], cwd=server, env=boot._endstone_runtime_env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    messages = queue.Queue()
    lines = []

    def read():
        for line in proc.stdout:
            messages.put(line)
        messages.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + 120

    def wait_for(text):
        while not any(text in line for line in lines):
            line = messages.get(timeout=max(0, deadline - time.monotonic()))
            if line is None:
                raise RuntimeError(f"Server stopped before {text!r}")
            lines.append(line)
            print(line, end="", flush=True)

    try:
        wait_for("Server started")
        proc.stdin.write("sp doctor\n")
        proc.stdin.flush()
        for part in (f"{version} | writer ready", "Native collision: ON", "backend: bound",
                     "Native profile: Endstone 0.11.19 / BDS 26.71", "named functions: 16",
                     "protocol: 2259", "runtime error count: 0"):
            wait_for(part)
        proc.stdin.write("stop\n")
        proc.stdin.flush()
        if proc.wait(timeout=45):
            raise RuntimeError("Server failed during shutdown")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(timeout=5)


def main():
    version = metadata.version("endstone-size-potions")
    wheel = Path(f"dist/endstone_size_potions-{version}-py3-none-linux_x86_64.whl")
    assert metadata.version("endstone") == "0.11.19"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        archive = root / "bds.zip"
        url = f"https://www.minecraft.net/bedrockdedicatedserver/bin-linux/bedrock-server-{BDS}.zip"
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=90) as src, archive.open("wb") as dst:
            shutil.copyfileobj(src, dst)
        if digest(archive) != ARCHIVE_HASH:
            raise RuntimeError("Bedrock archive mismatch")
        server = root / "server"
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(server)
        if digest(server / "bedrock_server") != BINARY_HASH:
            raise RuntimeError("Bedrock executable mismatch")
        check(server, version)
    record = dict(version=version, endstone="0.11.19", bds=BDS, protocol=2259,
                  wheel_sha256=digest(wheel), native_bound=True, clean_shutdown=True,
                  connected_player=False)
    Path("dist/runtime-check.json").write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main()
