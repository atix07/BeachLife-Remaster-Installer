r"""Forward-only patches over decoded .ble text, applied back to .ble bytes.

The installer must not distribute the game's scripts. `MainMenu.ble`,
`Intro.ble` and `gamewon.ble` are modified by the remaster, so what ships is a
patch that records where to cut, a digest of what should be there, and our
replacement lines. Nothing being removed or kept is ever written down.

A unified diff was built first and then measured: it stores 82-100% of the
original script in its removed and context lines, and the diffs came out
larger than the files themselves. `test_no_original_line_is_shipped_unless_
we_kept_it` is the test that would have caught that, and is the one that
encodes the actual requirement.

Correctness is load-bearing here in a way an ordinary patch is not. A hunk
that lands in the wrong place corrupts a script the game parses at startup,
and a bad `MainMenu.ble` is a crash, not a cosmetic fault (CLAUDE.md,
"Working conventions").
"""
import pytest

from installer import ble_diff
from installer.ble_diff import EOL

NL = "\n"

ORIGINAL = b"line one\r\nline two\r\nline three\r\n"
MODIFIED = b"line one\r\nline TWO CHANGED\r\nline three\r\n"


def enc(plain: bytes) -> bytes:
    """A .ble is the plaintext with every byte bitwise-NOT'd."""
    return bytes(b ^ 0xFF for b in plain)


def hunks(patch: str) -> list[str]:
    return [line for line in patch.split(NL) if line.startswith("@ ")]


def carried(patch: str) -> list[str]:
    """The content lines a patch actually ships."""
    return [line[1:] for line in patch.split(NL) if line.startswith("+")]


# --- the cipher ------------------------------------------------------------

def test_decode_is_its_own_inverse():
    ble = enc(ORIGINAL)
    assert ble_diff.encode(ble_diff.decode(ble)) == ble


def test_crlf_survives_a_round_trip():
    r"""CRLF is 0xF2 0xF5 in a .ble -- it is ciphered like everything else.

    The plan's version of this test asserted b"\r\n" was in the ENCODED
    bytes, which can never be true and would pass only if encode() had
    stopped ciphering.
    """
    ble = enc(ORIGINAL)
    assert b"\xf2\xf5" in ble, "CRLF should be ciphered in the .ble"
    assert EOL in ble_diff.decode(ble), "and plain in the decoded text"
    assert ble_diff.encode(ble_diff.decode(ble)) == ble


def test_every_byte_value_round_trips():
    """latin-1 is a 1:1 byte<->codepoint map; anything else would lose data."""
    ble = bytes(range(256))
    assert ble_diff.encode(ble_diff.decode(ble)) == ble


# --- patching --------------------------------------------------------------

def test_patch_applies_and_reproduces_the_modified_file():
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    assert ble_diff.apply_diff(a, d) == b


def test_patch_stores_our_line_and_nothing_else():
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    assert "line TWO CHANGED" in d
    assert "line two" not in d, "the replaced line must not be stored"
    assert "line one" not in d, "unchanged lines must not be stored"
    assert "line three" not in d


def test_no_original_line_is_shipped_unless_we_kept_it():
    """The requirement, stated as a test.

    Every line the patch carries must appear in the MODIFIED file. A line
    that exists only in the original -- one we deleted, or context around a
    change -- has no business travelling with the installer.
    """
    original = "".join(f"secret game line {i}{EOL}" for i in range(30))
    lines = original[:-2].split(EOL)
    lines[5] = "OUR REPLACEMENT"
    del lines[10]
    modified = EOL.join(lines) + EOL

    a = enc(original.encode("latin-1"))
    b = enc(modified.encode("latin-1"))
    d = ble_diff.make_diff(a, b, "t.ble")

    kept = set(lines)
    assert all(line in kept for line in carried(d))
    assert "secret game line 10" not in d, "a deleted line was shipped"
    assert "secret game line 5" not in d, "a replaced line was shipped"
    assert "secret game line 4" not in d, "a context line was shipped"
    assert ble_diff.apply_diff(a, d) == b


def test_an_identical_pair_produces_an_empty_patch():
    a = enc(ORIGINAL)
    d = ble_diff.make_diff(a, a, "test.ble")
    assert d == ""
    assert ble_diff.apply_diff(a, d) == a


@pytest.mark.parametrize("modified", [
    pytest.param(b"line one\r\nline two\r\nline three\r\nline four\r\n", id="append"),
    pytest.param(b"line zero\r\nline one\r\nline two\r\nline three\r\n", id="prepend"),
    pytest.param(b"line one\r\nline three\r\n", id="delete-middle"),
    pytest.param(b"line one\r\n\r\nline two\r\nline three\r\n", id="insert-blank"),
    pytest.param(b"", id="delete-everything"),
    pytest.param(b"a\r\nb\r\nc\r\nd\r\ne\r\nf\r\ng\r\nh\r\n", id="replace-everything"),
])
def test_round_trips_across_edit_shapes(modified):
    a, b = enc(ORIGINAL), enc(modified)
    d = ble_diff.make_diff(a, b, "test.ble")
    assert ble_diff.apply_diff(a, d) == b


def test_multiple_separated_hunks():
    """Two edits far enough apart that they cannot merge into one hunk."""
    original = "".join(f"line {i}{EOL}" for i in range(40))
    lines = original[:-2].split(EOL)
    lines[2] = "CHANGED EARLY"
    lines[35] = "CHANGED LATE"
    modified = EOL.join(lines) + EOL

    a = enc(original.encode("latin-1"))
    b = enc(modified.encode("latin-1"))
    d = ble_diff.make_diff(a, b, "big.ble")
    assert len(hunks(d)) == 2
    assert ble_diff.apply_diff(a, d) == b


# --- refusing to corrupt ---------------------------------------------------

def test_apply_rejects_a_mismatched_original():
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    wrong = enc(b"completely different\r\ncontent here\r\n")
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff(wrong, d)


def test_apply_rejects_a_shifted_original():
    """One extra line at the top: every hunk offset is now wrong."""
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    shifted = enc(b"inserted\r\n" + ORIGINAL)
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff(shifted, d)


def test_apply_rejects_an_already_patched_file():
    """Re-running the installer must not patch a patched script twice."""
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff(b, d)


def test_apply_rejects_a_truncated_original():
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff(enc(b"line one\r\n"), d)


def test_apply_rejects_a_moved_hunk():
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    h = hunks(d)[0]
    parts = h.split(" ")
    moved = " ".join([parts[0], str(int(parts[1]) + 1), parts[2], parts[3]])
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff(a, d.replace(h, moved))


def test_apply_rejects_a_tampered_digest():
    a, b = enc(ORIGINAL), enc(MODIFIED)
    d = ble_diff.make_diff(a, b, "test.ble")
    h = hunks(d)[0]
    tampered = " ".join(h.split(" ")[:3] + ["0" * 12])
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff(a, d.replace(h, tampered))


def test_apply_rejects_a_unified_diff():
    """The old format must not be mistaken for the new one."""
    text = "--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n-line two\n+line TWO\n"
    with pytest.raises(ble_diff.DiffError):
        ble_diff.apply_diff(enc(ORIGINAL), text)


# --- line endings ----------------------------------------------------------

def test_bare_lf_is_refused_rather_than_silently_normalised():
    """`.ble` is CRLF throughout; a bare LF means something already went wrong.

    Python text mode rewrites all line endings, which has bitten this project
    before -- hence the rule that .ble files are edited in binary mode.
    """
    with pytest.raises(ble_diff.DiffError):
        ble_diff.make_diff(enc(b"a\nb\n"), enc(b"a\nc\n"), "test.ble")


def test_a_cp1252_ellipsis_does_not_split_a_line():
    r"""0x85 is a line break to str.splitlines() and an ellipsis in cp1252.

    Splitting on anything but "\r\n" would silently cut this line in two and
    every later hunk offset would be wrong.
    """
    original = b"first\r\ntext with \x85 inside\r\nlast\r\n"
    modified = b"first\r\ntext with \x85 inside\r\nCHANGED\r\n"
    a, b = enc(original), enc(modified)
    d = ble_diff.make_diff(a, b, "test.ble")
    assert ble_diff.apply_diff(a, d) == b


@pytest.mark.parametrize("byte", [0x0b, 0x0c, 0x1c, 0x1d, 0x1e, 0x85])
def test_other_splitlines_characters_are_treated_as_ordinary_text(byte):
    ch = chr(byte)
    original = f"a{ch}b{EOL}keep{EOL}".encode("latin-1")
    modified = f"a{ch}b{EOL}CHANGED{EOL}".encode("latin-1")
    a, b = enc(original), enc(modified)
    assert ble_diff.apply_diff(a, ble_diff.make_diff(a, b, "t.ble")) == b


def test_a_file_not_ending_in_crlf_is_refused():
    with pytest.raises(ble_diff.DiffError):
        ble_diff.make_diff(enc(b"a\r\nb"), enc(b"a\r\nc"), "test.ble")
