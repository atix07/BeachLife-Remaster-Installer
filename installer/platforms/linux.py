"""Linux (the game runs through Wine): paths, fonts, the screen size and the
applications-menu entry."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "linux"
DEFAULT_TARGET = "wine"

INTERFACE = ("NAME", "DEFAULT_TARGET", "default_game_dir", "find_game",
             "tool_fonts_dir", "data_dir", "config_dir", "screen_size", "game_running",
             "live_ini", "unwritable_advice", "is_elevated",
             "can_elevate", "restart_elevated", "start_game",
             "ensure_shortcut", "remove_shortcut", "shortcut_failure",
             "open_folder", "open_url")

_OUTPUT = re.compile(r"^(\S+) connected( primary)?[ \t]*(\d+)x(\d+)\+-?\d+\+-?\d+",
                     re.MULTILINE)
_SCREEN = re.compile(r"^Screen \d+:.*?\bcurrent (\d+) x (\d+)", re.MULTILINE)


def _home(home):
    return Path(home) if home else Path.home()


def default_game_dir(home=None) -> Path:
    return _home(home) / "Games" / "beach-life"


def find_game(home=None):
    """The default folder, when it holds BeachLife.exe: the exact name, the
    one rule preflight applies."""
    folder = default_game_dir(home)
    try:
        for entry in folder.iterdir():
            if entry.name == "BeachLife.exe" and entry.is_file():
                return folder
    except OSError:
        pass
    return None


def tool_fonts_dir(payload_dir):
    """The stand-in fonts the tools read in place of the Windows fonts folder."""
    return Path(payload_dir) / "fonts"


def _xdg(var, fallback, env, home) -> Path:
    env = os.environ if env is None else env
    base = env.get(var)                    # XDG: a relative value is ignored
    if base and base.startswith("/"):
        return Path(base)
    return _home(home).joinpath(*fallback)


def data_dir(env=None, home=None) -> Path:
    """Wine, the prefix and the logs."""
    return _xdg("XDG_DATA_HOME", (".local", "share"), env, home) / "beachlife-remaster"


def config_dir(env=None, home=None) -> Path:
    """The launcher's settings (launcher.json)."""
    return _xdg("XDG_CONFIG_HOME", (".config",), env, home) / "beachlife-remaster"


def child_env(base=None) -> dict:
    """The environment for a program this launcher starts (xrandr, xdg-open,
    Wine): a copy of `base` (the process's own by default). In the frozen
    build the bootloader's LD_LIBRARY_PATH points at the bundle's libraries,
    which are for the launcher only: the player's own comes back
    (LD_LIBRARY_PATH_ORIG), or none when there was none."""
    env = dict(os.environ if base is None else base)
    if getattr(sys, "frozen", False):
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = orig
    return env


def _xrandr():
    out = subprocess.run(["xrandr", "--current"], capture_output=True,
                         text=True, timeout=10, check=True, env=child_env())
    return out.stdout


def screen_size(run=None):
    """(width, height) of the primary output, else the first connected one,
    else the current size of screen 0; None when it cannot be told."""
    try:
        text = (run or _xrandr)()
        if not text:
            return None
        outputs = _OUTPUT.findall(text)
        pick = next((o for o in outputs if o[1]), outputs[0] if outputs else None)
        if pick:
            return int(pick[2]), int(pick[3])
        m = _SCREEN.search(text)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:                                  # noqa: BLE001
        pass
    return None


def _proc_pairs():
    """(cwd, cmdline) of every process we may read; cmdline's NULs kept."""
    out = []
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().decode("utf-8", "replace")
        except OSError:
            cmd = ""
        out.append((cwd, cmd))
    return out


def game_running(game_dir, processes=None) -> bool:
    """True when a process runs BeachLife.exe from this folder: its command
    line names beachlife.exe (any case, any path form: under Wine it is a
    Windows path) and either its cwd is the game folder or the command line
    holds <game>/BeachLife.exe. A shell sitting in the folder does not count."""
    given = Path(game_dir)
    game = given
    try:
        game = given.resolve()
    except OSError:
        pass
    exes = set()
    for g in (given, game):
        exes |= {str(g / "BeachLife.exe"), g.as_posix() + "/BeachLife.exe"}
    for cwd, cmd in (processes or _proc_pairs)():
        if not cmd or "beachlife.exe" not in cmd.lower():
            continue
        if any(e in cmd for e in exes):
            return True
        if cwd:
            try:
                if Path(cwd).resolve() == game:
                    return True
            except OSError:
                pass
    return False


def live_ini(game_dir, env=None, exists=None):
    """(the BeachLife.ini the game reads, None): no VirtualStore here."""
    return Path(game_dir) / "BeachLife.ini", None


def unwritable_advice() -> str:
    return "Check that the folder is yours and not on a read-only drive."


def is_elevated() -> bool:
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def can_elevate() -> bool:
    return False


def restart_elevated(argv, cwd=None) -> bool:
    """No elevation on Linux (`cwd` kept for the same signature)."""
    return False


def start_game(game_dir, popen=None):
    raise NotImplementedError("the Linux start is launch.start")


def _xdg_open(what, popen=None):
    """`xdg-open what`, detached from this process (its chatter stays off
    our terminal, and closing us does not close it), with `child_env`."""
    (popen or subprocess.Popen)(
        ["xdg-open", str(what)], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, env=child_env())


def open_folder(path, popen=None):
    """Show `path` in the desktop's file manager."""
    _xdg_open(path, popen)


def open_url(url, popen=None):
    """Open `url` in the desktop's browser (About's website link)."""
    _xdg_open(url, popen)


# --- the applications-menu entry ---------------------------------------------

ENTRY_NAME = "beachlife-remaster.desktop"
ICON_NAME = "beachlife-remaster"
_failure = None


def shortcut_failure():
    """Why the last ensure_shortcut failed, for the log; None when it did not."""
    return _failure


def _icon_path(base, size):
    return base / "icons" / "hicolor" / size / "apps" / (ICON_NAME + ".png")


def _entry_paths(env, home):
    """(the menu entry, its icon: the 128x128 logomark)."""
    base = _xdg("XDG_DATA_HOME", (".local", "share"), env, home)
    return base / "applications" / ENTRY_NAME, _icon_path(base, "128x128")


def _exec_value(target) -> str:
    r"""The Exec value for one program with no arguments. Desktop Entry
    Specification, "The Exec key": the path goes in double quotes, and inside
    them `"`, a backtick, `$` and `\` each take a backslash; a literal `%` is
    `%%`. Exec is also a string-typed value, so (the spec's own note, which
    shows a quoted `\` written as four backslashes) every backslash of the
    quoted text is doubled once more. The reading applied: both layers, in
    that order."""
    text = str(target)
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ValueError("the path holds a control character")
    special = '"`$' + chr(92)
    quoted = "".join(chr(92) + c if c in special else c for c in text)
    return '"' + quoted.replace("%", "%%").replace("\\", "\\\\") + '"'


def ensure_shortcut(target, *, icon=None, run=None, env=None, home=None):
    """Write the applications-menu entry for `target` (and copy the PNG
    `icon` into the icon theme); the entry's path, None on failure with the
    reason in shortcut_failure(). Rewritten every time, so a moved launcher
    is fixed by the next call. `run` is for the Windows signature."""
    global _failure
    try:
        entry, icon_path = _entry_paths(env, home)
        text = "\n".join([
            "[Desktop Entry]", "Type=Application", "Name=Beach Life",
            "Comment=Beach Life Remaster launcher",
            "Exec=" + _exec_value(target), "Icon=" + ICON_NAME,
            "Categories=Game;", "Terminal=false", ""])
        entry.parent.mkdir(parents=True, exist_ok=True)
        if icon is not None:
            icon_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(icon, icon_path)
        tmp = entry.with_name(entry.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, entry)
    except (OSError, ValueError) as exc:
        _failure = f"Could not write the applications-menu entry: {exc}"
        return None
    _failure = None
    return entry


def remove_shortcut(env=None, home=None) -> bool:
    """Remove the entry and the icon this launcher wrote and nothing else;
    True when it removed anything."""
    removed = False
    # an older build put the same 128x128 icon under 256x256
    old_icon = _icon_path(_xdg("XDG_DATA_HOME", (".local", "share"), env,
                               home), "256x256")
    for path in (*_entry_paths(env, home), old_icon):
        try:
            path.unlink()
            removed = True
        except OSError:
            pass
    return removed
