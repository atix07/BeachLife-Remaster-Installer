#!/usr/bin/env python3
"""
ble_tool.py -- decode / encode Beach Life .ble script files.

Beach Life ships its .pis scripts as .ble: identical plaintext with every
byte bitwise-NOT'd (0xFF XOR). The transform is its own inverse, so decode
and encode are the same operation.

    python scripts/ble_tool.py decode Data/Script/GUI/GUI.ble out/GUI.pis
    python scripts/ble_tool.py encode out/GUI.pis Data/Script/GUI/GUI.ble
    python scripts/ble_tool.py decode-all Data out_dir
"""
import sys
import os


def flip(data: bytes) -> bytes:
    return bytes(b ^ 0xFF for b in data)


def convert(src: str, dst: str) -> None:
    with open(src, "rb") as f:
        data = f.read()
    _warn_line_endings(src, data)
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    with open(dst, "wb") as f:
        f.write(flip(data))
    print(f"{src} -> {dst} ({len(data)} bytes)")


def _warn_line_endings(src: str, data: bytes) -> None:
    """The shipped scripts are CRLF throughout. Bare LF means someone edited
    the .pis in Python text mode (or a unix editor) and silently rewrote every
    line ending -- 4775 of them in GUI.pis, i.e. a 4774-byte shrink. Always
    read and write these files in BINARY mode."""
    bare = data.count(b"\n") - data.count(b"\r\n")
    if bare:
        print(f"  WARNING: {src} has {bare} bare LF line ending(s); the "
              f"originals are CRLF throughout. If you edited this file, open "
              f"it in binary mode ('rb'/'wb') -- text mode rewrites them.")


def decode_all(root: str, out_root: str) -> None:
    for dirpath, _, names in os.walk(root):
        for name in names:
            if not name.lower().endswith(".ble"):
                continue
            src = os.path.join(dirpath, name)
            rel = os.path.relpath(src, root)
            dst = os.path.join(out_root, os.path.splitext(rel)[0] + ".pis")
            convert(src, dst)


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 1
    mode, src, dst = sys.argv[1], sys.argv[2], sys.argv[3]
    if mode == "decode-all":
        decode_all(src, dst)
    elif mode in ("decode", "encode"):
        convert(src, dst)
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
