"""What we installed, so a later run knows what it is looking at.

Written to `<game>/.remaster/manifest.json`. Its presence is also what tells
preflight the difference between "an unknown build" and "our install, but the
original exe has been deleted" -- the second is unrecoverable and needs a
different message.
"""
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

MANIFEST_NAME = "manifest.json"
REMASTER_DIR = ".remaster"


class ManifestError(Exception):
    """The manifest exists but cannot be read."""


@dataclass
class Manifest:
    version: str
    installed_at: str
    source_md5: str
    options: dict = field(default_factory=dict)
    dat_appended: bool = False
    files: list = field(default_factory=list)
    edition: str = "English"
    # The sha256 of the ijl15.dll the install put in (the runtime loader).
    # Empty in a manifest written before the loader (1.2 to 1.4), whose
    # installs patched BeachLife.exe on disk instead.
    loader: str = ""
    # Every language the install remastered (edition names); `edition` is the
    # one the game was set to. Empty in a manifest written before languages.
    languages: list[str] = field(default_factory=list)


def path_for(game_dir) -> Path:
    return Path(game_dir) / REMASTER_DIR / MANIFEST_NAME


def write(game_dir, m: Manifest) -> None:
    """Write atomically: a half-written manifest is unreadable next run."""
    path = path_for(game_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(asdict(m), f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def remove(game_dir) -> None:
    """Delete the manifest, if there is one."""
    path_for(game_dir).unlink(missing_ok=True)


def read(game_dir) -> Manifest | None:
    """The manifest, or None if there is none. Raises if it is unreadable."""
    path = path_for(game_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"{path} could not be read: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"{path} is not a JSON object")

    # Ignore anything we do not recognise, so a manifest written by a NEWER
    # installer still reads here rather than raising TypeError.
    known = {f.name for f in fields(Manifest)}
    try:
        return Manifest(**{k: v for k, v in data.items() if k in known})
    except TypeError as exc:
        raise ManifestError(f"{path} is missing required fields: {exc}") from exc
