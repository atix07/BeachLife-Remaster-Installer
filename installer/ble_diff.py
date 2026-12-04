r"""Patches for the remaster's `.ble` script changes, carrying no game script.

A `.ble` is the plaintext `.pis` with every byte bitwise-NOT'd; the transform
is its own inverse.

WHY NOT A UNIFIED DIFF
----------------------
The obvious answer -- `difflib.unified_diff` of the decoded text -- was built
first and then measured, and it does not do the job. A unified diff stores
every line it removes and three lines of context around each change, and all
of those are the game's own script:

    Intro.ble       100% of its original lines appear in the diff
    gamewon.ble      98%
    MainMenu.ble     82%

The diffs also came out *larger than the files themselves* (108-213%), which
was the clue. So the format here is a **forward-only patch**: it records
where to cut, a digest of what should be there, and the replacement lines.
Nothing that is being removed or kept is ever written down.

    Intro.ble         4 replacement lines, 0 of them original
    gamewon.ble      18 replacement lines, 0 of them original
    MainMenu.ble    162 replacement lines, 20 substantive originals

Those twenty are comment lines like `// back drop` that we kept while
restructuring the block around them. There is no way to reproduce our file
without them, and twenty short comments is a different proposition from
eight-tenths of the script.

THE FORMAT
----------
Plain latin-1 text, LF-separated, so a payload can be read before it is
trusted::

    # beachlife-remaster ble-patch v1
    # file: MainMenu.ble
    # original-lines: 242
    # original-sha256: 3f2a...
    # result-sha256: 91cc...
    @ 12 4 a1b2c3d4e5f6
    + our replacement line
    + another
    @ 40 0 e3b0c44298fc
    + a pure insertion

`@ start count digest` replaces `count` lines beginning at 0-based `start`
with the `+` lines that follow. `count` may be 0 (insert) and there may be no
`+` lines (delete). `digest` is over the lines being replaced, so a hunk can
never land on the wrong content -- and because it is a digest, the original
text is verified without being stored.

LINE ENDINGS
------------
`.ble` files are CRLF throughout and must stay that way, so lines are split
strictly on `"\r\n"` -- never `str.splitlines()`, which also breaks on
`\x0b \x0c \x1c \x1d \x1e \x85`. `\x85` is a perfectly ordinary character
here: it is the ellipsis in cp1252. Splitting on one would cut a line in two
and shift every later hunk. A file with a bare LF, or one not ending in CRLF,
raises rather than being quietly normalised; Python text mode rewriting line
endings has already cost this project once.
"""
import difflib
import hashlib

CIPHER = 0xFF
EOL = "\r\n"
MAGIC = "# beachlife-remaster ble-patch v1"
DIGEST_CHARS = 12


class DiffError(Exception):
    """The file on disk is not what this patch was built against."""


# --- the cipher ------------------------------------------------------------

def decode(data: bytes) -> str:
    """`.ble` bytes -> `.pis` text. latin-1 is a 1:1 byte<->codepoint map."""
    return bytes(b ^ CIPHER for b in data).decode("latin-1")


def encode(text: str) -> bytes:
    """`.pis` text -> `.ble` bytes."""
    return bytes(b ^ CIPHER for b in text.encode("latin-1"))


# --- lines -----------------------------------------------------------------

def _split(text: str, what: str) -> list[str]:
    """Lines without terminators, refusing anything but pure CRLF."""
    if text == "":
        return []
    if not text.endswith(EOL):
        raise DiffError(f"{what} does not end with CRLF; refusing to guess "
                        f"what its final line should be")
    lines = text[:-len(EOL)].split(EOL)
    for i, line in enumerate(lines, 1):
        if "\n" in line or "\r" in line:
            raise DiffError(
                f"{what} line {i} contains a bare CR or LF; .ble files are "
                f"CRLF throughout, so this file has already been damaged "
                f"(most likely opened in Python text mode)")
    return lines


def _join(lines: list[str]) -> str:
    return "".join(line + EOL for line in lines)


def _digest(lines: list[str]) -> str:
    h = hashlib.sha256()
    for line in lines:
        h.update(line.encode("latin-1"))
        h.update(b"\x00")               # unambiguous separator
    return h.hexdigest()[:DIGEST_CHARS]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("latin-1")).hexdigest()


# --- making ----------------------------------------------------------------

def make_diff(original: bytes, modified: bytes, name: str) -> str:
    """A forward-only patch, or "" when the two files are identical."""
    a = _split(decode(original), f"{name} (original)")
    b = _split(decode(modified), f"{name} (modified)")
    if a == b:
        return ""

    out = [MAGIC,
           f"# file: {name}",
           f"# original-lines: {len(a)}",
           f"# original-sha256: {_sha(decode(original))}",
           f"# result-sha256: {_sha(decode(modified))}"]

    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        out.append(f"@ {i1} {i2 - i1} {_digest(a[i1:i2])}")
        out.extend("+" + line for line in b[j1:j2])
    return "\n".join(out) + "\n"


# --- applying --------------------------------------------------------------

def _parse(patch_text: str):
    """(headers, [(start, count, digest, new_lines)]) from a patch."""
    lines = patch_text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or lines[0] != MAGIC:
        raise DiffError(f"not a ble patch; expected first line {MAGIC!r}")

    headers, hunks = {}, []
    i = 1
    while i < len(lines) and lines[i].startswith("# "):
        key, _, value = lines[i][2:].partition(": ")
        headers[key] = value
        i += 1

    while i < len(lines):
        line = lines[i]
        if not line.startswith("@ "):
            raise DiffError(f"expected a hunk header, found {line!r}")
        try:
            _, start, count, digest = line.split(" ")
            start, count = int(start), int(count)
        except ValueError:
            raise DiffError(f"malformed hunk header {line!r}") from None
        if start < 0 or count < 0:
            raise DiffError(f"negative values in hunk header {line!r}")
        i += 1
        new = []
        while i < len(lines) and not lines[i].startswith("@ "):
            if not lines[i].startswith("+"):
                raise DiffError(f"expected a '+' line, found {lines[i]!r}")
            new.append(lines[i][1:])
            i += 1
        hunks.append((start, count, digest, new))

    if not hunks:
        raise DiffError("patch contains no hunks")
    return headers, hunks


def matches_exactly(original: bytes, diff_text: str) -> bool:
    """True when `original` is byte-for-byte the file the patch was built on."""
    if not diff_text.strip():
        return True
    headers, _ = _parse(diff_text)
    want = headers.get("original-sha256")
    return not want or _sha(decode(original)) == want


def apply_diff(original: bytes, diff_text: str, strict: bool = True) -> bytes:
    """Apply a patch, verifying the file and every hunk before changing it.

    Nothing is written speculatively: the whole file is checked against the
    patch's `original-sha256` first, so a wrong input fails with one clear
    message instead of a mismatch halfway through. Raises `DiffError` on any
    disagreement -- a hunk is never applied "near" where it was meant to go.

    `strict=False` drops the two WHOLE-FILE hashes and keeps everything else:
    the line count, and the digest of every line a hunk replaces. It exists
    for the localised menu scripts (see `editions.py`), which can differ from
    the English one in lines the remaster never touches -- a translated
    comment, say. Every line we *replace* is still verified exactly; the lines
    we keep are the player's own, which is what keeping them means.
    """
    if not diff_text.strip():
        return original

    text = decode(original)
    src = _split(text, "the file being patched")
    headers, hunks = _parse(diff_text)

    want = headers.get("original-sha256")
    if strict and want and _sha(text) != want:
        raise DiffError(
            f"this is not the file the patch was built against "
            f"(expected sha256 {want[:12]}..., got {_sha(text)[:12]}...). "
            f"The script may already be patched, or the game may be a "
            f"different build.")

    want_lines = headers.get("original-lines")
    if want_lines is not None and int(want_lines) != len(src):
        raise DiffError(f"expected {want_lines} lines, found {len(src)}")

    out: list[str] = []
    pos = 0
    for start, count, digest, new in hunks:
        if start < pos:
            raise DiffError(f"hunk at line {start + 1} overlaps the previous one")
        if start + count > len(src):
            raise DiffError(
                f"hunk at line {start + 1} covers {count} line(s) but the "
                f"file has only {len(src)}")
        replaced = src[start:start + count]
        if _digest(replaced) != digest:
            raise DiffError(
                f"line {start + 1}: the {count} line(s) here are not what "
                f"the patch expects to replace")
        out.extend(src[pos:start])
        out.extend(new)
        pos = start + count
    out.extend(src[pos:])

    result = _join(out)
    want_result = headers.get("result-sha256")
    if strict and want_result and _sha(result) != want_result:
        raise DiffError("the patched file does not match the expected result "
                        "hash; the patch is corrupt")
    return encode(result)
