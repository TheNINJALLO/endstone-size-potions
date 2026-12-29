"""Build the native library and a platform-tagged wheel using Zig or Linux c++."""
from importlib.util import find_spec
from pathlib import Path
import platform
import subprocess
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "src/endstone_size_potions"
LIB = PKG / "native/libninjos_size_collision.so"


def main():
    if find_spec("ziglang"):
        compiler = [sys.executable, "-m", "ziglang", "c++", "-target", "x86_64-linux-gnu.2.31"]
    elif platform.system() == "Linux" and platform.machine() == "x86_64":
        compiler = ["c++"]
    else:
        raise SystemExit("Install ziglang==0.14.1 to cross-compile the Linux library.")
    LIB.parent.mkdir(exist_ok=True)
    subprocess.run(compiler + [
        "-std=c++17", "-O2", "-fPIC", "-fvisibility=hidden", "-shared", "-s",
        "-Wall", "-Wextra", "-Werror", "-Wl,-z,defs", "-pthread", "native/collision.cpp",
        "-o", str(LIB),
    ], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "-m", "build", "--wheel", "--no-isolation"], cwd=ROOT, check=True)
    sys.path.insert(0, str(ROOT / "src"))
    from endstone_size_potions import __version__
    from endstone_size_potions.native_backend import ElfImage

    path = ROOT / "dist" / f"endstone_size_potions-{__version__}-py3-none-linux_x86_64.whl"
    with ZipFile(path) as wheel:
        if wheel.testzip() is not None:
            raise RuntimeError("Wheel CRC check failed")
        for file in [*PKG.glob("*.py"), PKG / "config.toml", LIB]:
            name = next(n for n in wheel.namelist() if n.endswith(file.relative_to(PKG.parent).as_posix()))
            if wheel.read(name) != file.read_bytes():
                raise RuntimeError(f"Stale wheel entry: {name}")
        ElfImage(LIB.read_bytes()).functions(
            ("ns_abi_version", "ns_bind", "ns_resize", "ns_inspect", "ns_error")
        )
    print(f"Verified {path}")


if __name__ == "__main__":
    main()
