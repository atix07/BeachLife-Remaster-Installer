#!/usr/bin/env python3
"""Build the fast-render native code with MSVC.

Run from the installer root:

    python tools/build_render_dll.py --test-lib OUT_DIR
    python tools/build_render_dll.py --bench OUT_DIR

`--test-lib` builds `render_test.dll`, the x64 TEST library: the pass
kernels (`native/render/kernels.c`), the queues (`bgqueue.c`,
`lightqueue.c`), the background cache (`bgcache.c`), the worker pool
(`pool.c`) and `test_api.c`'s exports, which the emulator equivalence, pool
and cache tests (`tests/test_render_kernels.py`, `tests/test_render_pool.py`,
`tests/test_bg_cache.py`) call through ctypes. It is never shipped; the
tests build it into pytest's temporary directory themselves
(`tests/render_lib.py`).

`--loadcheck` builds `loadcheck.exe` (`native/render/test/loadcheck.c`), the
32-bit test helper with which `tests/test_fast_render_patch.py` has the
Windows loader resolve --fast-render's imports and calls the real
BeachLifeRender.dll. It is linked at the fixed base 0x00400000 with a pad
spanning the game's colour globals, which the DLL reads at their absolute
addresses (loadcheck.c says why the patched exe cannot be put there).

`--bench` builds `bench.exe` (`native/render/bench/bench.c` with the same
kernels and pool), 32-bit like the game's DLL: the passes timed at 1..8
threads on generated full-screen buffers. Run it as
`OUT_DIR/bench.exe [width height]` (default 2560 1440).

MSVC is found through `vcvars32.bat` / `vcvars64.bat`: vswhere when it is
installed, else the standard Visual Studio folders.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native" / "render"
TEST_SOURCES = ("kernels.c", "bgqueue.c", "bgcache.c", "lightqueue.c", "pool.c",
                "config.c", "test_api.c")
TEST_LIB = "render_test.dll"
BENCH_SOURCES = ("bench/bench.c", "kernels.c", "pool.c", "config.c")
DLL_SOURCES = ("kernels.c", "bgqueue.c", "bgcache.c", "lightqueue.c", "pool.c",
               "config.c", "dll.c")
DLL_NAME = "BeachLifeRender.dll"
ASSETS = ROOT / "assets" / "render"
BUILD_JSON = ASSETS / "BUILD.json"
BENCH_EXE = "bench.exe"
LOADCHECK_SOURCE = NATIVE / "test" / "loadcheck.c"
LOADCHECK_EXE = "loadcheck.exe"
# The shipped DLL's compiler and linker switches (the paths are added in
# build_dll). sources_sha256 hashes these too, so a changed switch reads as
# a stale DLL just as a changed source does.
DLL_CL_FLAGS = ("/nologo", "/O2", "/MT", "/arch:SSE2", "/W4", "/LD", "/Brepro")
DLL_LINK_FLAGS = ("/Brepro", "/DYNAMICBASE", "/NXCOMPAT")
# WaitOnAddress / WakeByAddress* live in synchronization.lib
# (API-MS-Win-Core-Synch-l1-2-0, an API set the loader maps to KERNELBASE on
# Windows 8+; KERNEL32.dll does not export them).
LIBS = ("synchronization.lib",)

VCVARS = {"x86": "vcvars32.bat", "x64": "vcvars64.bat"}


def _vswhere_roots():
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    exe = Path(pf86) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not exe.is_file():
        return []
    try:
        out = subprocess.run(
            [str(exe), "-all", "-products", "*", "-sort",
             "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
             "-property", "installationPath"],
            capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [Path(line.strip()) for line in out.splitlines() if line.strip()]


def _vs_major(folder: str) -> int:
    """Visual Studio's folder name as a major version: "18" (2026) is newer
    than "2022" (17)."""
    if not folder.isdigit():
        return 0
    n = int(folder)
    return {2017: 15, 2019: 16, 2022: 17}.get(n, 0) if n >= 2000 else n


def _folder_roots():
    roots = []
    for env, default in (("ProgramFiles", r"C:\Program Files"),
                         ("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        vs = Path(os.environ.get(env, default)) / "Microsoft Visual Studio"
        if vs.is_dir():
            # <version>\<edition>: the newest version first
            roots += sorted(vs.glob("*/*"), key=lambda p: _vs_major(p.parent.name),
                            reverse=True)
    return roots


def find_vcvars(arch: str) -> Path:
    """The vcvars batch file that sets up MSVC for `arch` ("x86" or "x64").
    FileNotFoundError when no Visual Studio with the C++ tools is installed."""
    if arch not in VCVARS:
        raise ValueError(f"arch must be one of {sorted(VCVARS)}, not {arch!r}")
    for root in _vswhere_roots() + _folder_roots():
        bat = root / "VC" / "Auxiliary" / "Build" / VCVARS[arch]
        if bat.is_file():
            return bat
    raise FileNotFoundError(f"{VCVARS[arch]} (Visual Studio with the C++ tools)")


def _msvc(arch: str, workdir: Path, cl_args: list) -> None:
    """Run `cl` with `cl_args` under vcvars for `arch`, in `workdir`."""
    vcvars = find_vcvars(arch)
    workdir.mkdir(parents=True, exist_ok=True)
    bat = workdir / "build.cmd"
    # vcvars prints a harmless "'vswhere.exe' is not recognized" when vswhere
    # is not on PATH: silence it. cl's own output is what matters.
    bat.write_text(
        "@echo off\r\n"
        f'call "{vcvars}" >nul 2>&1\r\n'
        f'cd /d "{workdir}"\r\n'
        "cl " + " ".join(cl_args) + "\r\n"
        "exit /b %errorlevel%\r\n", encoding="ascii")
    r = subprocess.run(["cmd", "/d", "/c", str(bat)], capture_output=True,
                       text=True, cwd=workdir)
    if r.returncode != 0:
        raise RuntimeError(f"cl failed ({r.returncode}):\n{r.stdout}{r.stderr}")


def build_test_lib(out_dir: Path) -> Path:
    """Build the x64 render_test.dll into out_dir and return its path."""
    out_dir = Path(out_dir).resolve()
    dll = out_dir / TEST_LIB
    sources = [f'"{NATIVE / s}"' for s in TEST_SOURCES]
    # BLR_TEST_LIB: the test-only seams (bgcache.h blr_bgc_test_fail_alloc),
    # never in the shipped DLL
    _msvc("x64", out_dir,
          ["/nologo", "/O2", "/LD", "/MT", "/W4", "/DBLR_TEST_LIB", f'/I"{NATIVE}"',
           *sources, f'/Fe"{dll}"', *LIBS])
    if not dll.is_file():
        raise RuntimeError(f"cl reported success but {dll} is missing")
    return dll


def build_bench(out_dir: Path) -> Path:
    """Build the 32-bit bench.exe into out_dir and return its path."""
    out_dir = Path(out_dir).resolve()
    exe = out_dir / BENCH_EXE
    sources = [f'"{NATIVE / s}"' for s in BENCH_SOURCES]
    _msvc("x86", out_dir,
          ["/nologo", "/O2", "/arch:SSE2", "/MT", "/W4", f'/I"{NATIVE}"', *sources,
           f'/Fe"{exe}"', *LIBS])
    if not exe.is_file():
        raise RuntimeError(f"cl reported success but {exe} is missing")
    return exe


def build_loadcheck(out_dir: Path) -> Path:
    """Build the 32-bit loadcheck.exe (a test helper) into out_dir, at the
    fixed base 0x00400000, and return its path."""
    out_dir = Path(out_dir).resolve()
    exe = out_dir / LOADCHECK_EXE
    _msvc("x86", out_dir,
          ["/nologo", "/O2", "/MT", "/W4", f'"{LOADCHECK_SOURCE}"', f'/Fe"{exe}"',
           "/link", "/BASE:0x00400000", "/FIXED", "/DYNAMICBASE:NO"])
    if not exe.is_file():
        raise RuntimeError(f"cl reported success but {exe} is missing")
    return exe


def sources_sha256() -> str:
    """sha256 over native/render/*.c, *.h and *.def, sorted by name, each
    file's name then its bytes, and then the DLL's compiler and linker
    switches (DLL_CL_FLAGS, DLL_LINK_FLAGS, LIBS). Top level only: bench/ and
    test/ are not shipped. The test-only test_api.c is included (the glob is
    simple); editing it just asks for a harmless rebuild. CRLF reads as LF,
    so a Windows checkout with autocrlf hashes the same as the committed
    text."""
    h = hashlib.sha256()
    for flag in DLL_CL_FLAGS + ("/link",) + DLL_LINK_FLAGS + ("libs",) + LIBS:
        h.update(b"flag\0" + flag.encode("ascii") + b"\0")
    files = sorted(p for p in NATIVE.iterdir()
                   if p.is_file() and p.suffix in (".c", ".h", ".def"))
    for p in files:
        h.update(p.name.encode("ascii") + b"\0")
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
        h.update(b"\0")
    return h.hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cl_version() -> str:
    """cl's version banner line (it prints it to stderr)."""
    import tempfile
    vcvars = find_vcvars("x86")
    with tempfile.TemporaryDirectory() as tmp:
        bat = Path(tmp) / "ver.cmd"
        bat.write_text('@echo off\r\n'
                       f'call "{vcvars}" >nul 2>&1\r\n'
                       'cl 2>&1\r\n', encoding="ascii")
        r = subprocess.run(["cmd", "/d", "/c", str(bat)], capture_output=True,
                           text=True)
    for line in (r.stderr + r.stdout).splitlines():
        if "Version" in line:
            return line.strip()
    raise RuntimeError("could not read cl's version line")


def build_dll(out_dir: Path = ASSETS) -> Path:
    """Build the 32-bit BeachLifeRender.dll into out_dir, reproducibly
    (/Brepro), and write BUILD.json beside it. Returns the DLL's path."""
    out_dir = Path(out_dir).resolve()
    dll = out_dir / DLL_NAME
    work = out_dir / "_build"
    sources = [f'"{NATIVE / s}"' for s in DLL_SOURCES]
    # The compiler writes objects into `work`; only the DLL (and BUILD.json)
    # stay in out_dir. The folder goes whether or not the compile succeeds.
    try:
        _msvc("x86", work,
              [*DLL_CL_FLAGS,
               f'/I"{NATIVE}"', f'/Fo"{work.as_posix()}/"', *sources,
               f'/Fe"{dll}"',
               "/link", *DLL_LINK_FLAGS,
               f'/DEF:"{NATIVE / "BeachLifeRender.def"}"',
               f'/IMPLIB:"{work / "BeachLifeRender.lib"}"',
               f'/PDB:"{work / "BeachLifeRender.pdb"}"', *LIBS])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not dll.is_file():
        raise RuntimeError(f"cl reported success but {dll} is missing")
    BUILD_JSON.parent.mkdir(parents=True, exist_ok=True)
    if out_dir == ASSETS.resolve():
        BUILD_JSON.write_text(json.dumps({
            "sources_sha256": sources_sha256(),
            "dll_sha256": _file_sha256(dll),
            "toolset": _cl_version(),
        }, indent=2) + "\n", encoding="ascii")
    return dll


def check() -> int:
    """0 when BUILD.json matches the sources and the committed DLL. Hashes
    only: needs no compiler."""
    try:
        rec = json.loads(BUILD_JSON.read_text(encoding="ascii"))
        dll_hash = _file_sha256(ASSETS / DLL_NAME)
    except (OSError, ValueError) as exc:
        print(f"stale: {exc}", file=sys.stderr)
        return 1
    bad = []
    if rec.get("sources_sha256") != sources_sha256():
        bad.append("native/render sources changed since the DLL was built")
    if rec.get("dll_sha256") != dll_hash:
        bad.append("BeachLifeRender.dll does not match BUILD.json")
    for msg in bad:
        print(f"stale: {msg}; run python tools/build_render_dll.py",
              file=sys.stderr)
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    what = ap.add_mutually_exclusive_group()
    what.add_argument("--check", action="store_true",
                      help="exit 1 if assets/render/ is stale (hashes only)")
    what.add_argument("--test-lib", metavar="OUT_DIR", type=Path,
                      help="build the x64 render_test.dll into OUT_DIR")
    what.add_argument("--bench", metavar="OUT_DIR", type=Path,
                      help="build the 32-bit bench.exe into OUT_DIR")
    what.add_argument("--loadcheck", metavar="OUT_DIR", type=Path,
                      help="build the 32-bit loadcheck.exe test helper into OUT_DIR")
    args = ap.parse_args(argv)
    if args.check:
        return check()
    try:
        if args.bench:
            print(build_bench(args.bench))
        elif args.loadcheck:
            print(build_loadcheck(args.loadcheck))
        elif args.test_lib:
            print(build_test_lib(args.test_lib))
        else:
            dll = build_dll()
            print(f"{dll} ({dll.stat().st_size} bytes)")
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
