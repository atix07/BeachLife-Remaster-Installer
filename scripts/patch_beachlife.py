#!/usr/bin/env python3
"""
BeachLife.exe resolution patch.

The game has exactly four hardcoded resolution slots (640x480, 800x600,
1024x768, 1280x960). This retargets any or all of them, so the chosen
resolutions appear in the in-game Video options and can be selected at runtime.

    python scripts/patch_beachlife.py --preset common
    python scripts/patch_beachlife.py --auto
    python scripts/patch_beachlife.py --slot0 1280x720 --slot1 1366x768 \
                              --slot2 1920x1080 --slot3 2560x1440

Verified against pristine BeachLife.exe md5 e1ba27d63a379b83093abc1c67a31bea
(1,617,920 bytes, PE32, DirectDraw). File offset == VA - 0x400000 throughout.
Patching refuses to run on anything but the pristine binary, so always patch
from a clean copy rather than re-patching an output.

--------------------------------------------------------------------------
Four code/data sites read each slot. All four must agree or the mode breaks
in a different, confusing way:

  enum callback       0x00411AD0  compares EnumDisplayModes' reported
                                  dwWidth/dwHeight, sets an availability byte
  availability getter 0x00411B50  maps a width to its availability byte
  options dispatcher  0x004A4A46  switches on the selected HEIGHT, calls
                                  SetResolution(w, h) at 0x004AF320
  combobox table      0x0057E534  { char* label; int height; int index; } x4

The combobox table is the easy one to miss. It holds the height the widget
hands the dispatcher. Patch the dispatcher's compare but not the table, and
selecting the entry passes the OLD height, matches no branch, and silently
does nothing -- the list looks correct and the option is simply dead.

--------------------------------------------------------------------------
Constraints, enforced by check_constraints():

Slot selection is a binary search whose pivots are the slot values themselves:

    enum        cmp ecx, <slot2 w>   ja -> slot3   je -> slot2
    getter      cmp edx, <slot2 w>   jg -> slot3   je -> slot2
    dispatcher  cmp eax, <slot2 h>   jg -> slot3   je -> slot2

so slots 0 and 1 must stay strictly below slot 2, and slot 2 below slot 3, on
BOTH axes. Slots 0 and 1 are compared for equality only, so their order
relative to each other does not matter.

The dispatcher reaches slots 0 and 1 through a subtract chain rather than
compares:

    sub eax, <slot0 h>     ; 2D imm32
    je  -> slot0
    sub eax, <slot1 h - slot0 h>   ; 83 E8 ib  <-- imm8, ONE BYTE
    jne -> error
        -> slot1

That second operand is a sign-extended imm8, so slot1_height - slot0_height
must land in -128..127 and be non-zero. Widening it to imm32 would need 5
bytes where 3 exist, i.e. a code cave; not done here.
"""
import argparse
import ctypes
import hashlib
import os
import struct
import sys

EXPECTED_MD5 = "e1ba27d63a379b83093abc1c67a31bea"

# (file_offset, description) for each slot, plus its pristine value.
SLOTS = {
    0: {
        "original": (640, 480),
        "width": [
            (0x011AE8, "enum callback: width compare"),
            (0x011B62, "availability getter: width compare"),
            (0x0A4A8B, "dispatcher: width pushed to SetResolution"),
        ],
        "height": [
            (0x011B0C, "enum callback: height compare"),
            (0x0A4A57, "dispatcher: subtract-chain base"),
            (0x0A4A86, "dispatcher: height pushed to SetResolution"),
            (0x17E538, "combobox table: height handed to the dispatcher"),
        ],
    },
    1: {
        "original": (800, 600),
        "width": [
            (0x011AF0, "enum callback: width compare"),
            (0x011B6A, "availability getter: width compare"),
            (0x0A4A72, "dispatcher: width pushed to SetResolution"),
        ],
        "height": [
            (0x011AF9, "enum callback: height compare"),
            (0x0A4A6D, "dispatcher: height pushed to SetResolution"),
            (0x17E544, "combobox table: height handed to the dispatcher"),
        ],
    },
    2: {
        "original": (1024, 768),
        "width": [
            (0x011AD9, "enum callback: width compare (also slot3 pivot)"),
            (0x011B58, "availability getter: width compare (also slot3 pivot)"),
            (0x0A4AA4, "dispatcher: width pushed to SetResolution"),
        ],
        "height": [
            (0x011B1E, "enum callback: height compare"),
            (0x0A4A4E, "dispatcher: height compare (also slot3 pivot)"),
            (0x0A4A9F, "dispatcher: height pushed to SetResolution"),
            (0x17E550, "combobox table: height handed to the dispatcher"),
        ],
    },
    3: {
        "original": (1280, 960),
        "width": [
            (0x011B30, "enum callback: width compare"),
            (0x011B84, "availability getter: width -> flag byte"),
            (0x0A4AC4, "dispatcher: width pushed to SetResolution"),
        ],
        "height": [
            (0x011B39, "enum callback: height compare"),
            (0x0A4AB2, "dispatcher: height compare (also pushed via `push eax`)"),
            (0x17E55C, "combobox table: height handed to the dispatcher"),
        ],
    },
}

# slot1_height - slot0_height, as a single sign-extended byte.
DELTA_SITE = (0x0A4A5F, 120, "dispatcher: slot1-slot0 height delta (imm8)")

# --------------------------------------------------------------------------
# Zoom cap (workaround for the zoom-out crash at high resolutions)
#
# The game has three zoom levels, 0 (closest) .. 2 (furthest out):
#
#   ZoomIn   VA 0x004A1F00   1 -> 0,  2 -> 1
#   ZoomOut  VA 0x004A1F30   0 -> 1,  1 -> 2
#   GetZoom  VA 0x0043F3B0   reads  [[0x5A88B0] + 0x54]
#   SetZoom  VA 0x0043F3A0   writes [ecx + 0x6F8]  (queued on 0x5BABA8)
#
# At 2560x1440 the viewport at level 2 is wider than the map, and the terrain
# renderer draws past the map edge -- the island visibly repeats and the game
# then crashes. Capping ZoomOut at level 1 avoids the broken state.
#
# This is a WORKAROUND, not a fix: it removes the furthest zoom level rather
# than clamping the renderer. See docs/reference/zoom-and-camera.md.
ZOOM_CAP_SITE = (0x0A1F4A, 2, 1, "ZoomOut: push 2 -> push 1 (cap at level 1)")

# --------------------------------------------------------------------------
# Map-aware zoom cap  (--zoom-fix)
#
# The blunt cap above costs every resolution its furthest zoom, even the small
# ones where level 2 was fine. This REWRITES ZoomOut so the cap applies only
# where the furthest zoom genuinely does not fit the map.
#
# ZoomOut occupies exactly 0x004A1F30..0x004A1F5F = 48 bytes (the next function
# starts at 0x004A1F60). The map-aware version does not fit in 48, so the body
# lives in .text tail padding and ZoomOut becomes a jmp to it.
ZOOM_FUNC_OFF = 0x0A1F30            # file offset of ZoomOut
ZOOM_FUNC_VA = 0x004A1F30
ZOOM_FUNC_LEN = 0x30                # 48 bytes, up to the next function
GET_ZOOM_VA = 0x0043F3B0
SET_ZOOM_VA = 0x0043F3A0
RES_SINGLETON = 0x005BAED8
ZOOM_OBJ = 0x005BABA8

# Pristine first bytes of ZoomOut, checked before rewriting.
ZOOM_FUNC_ORIG = bytes.fromhex("8b0da8ab5b00")


# The threshold is DERIVED AT RUNTIME, not hardcoded.
#
# ClampMapPosition confines the camera to
#
#     x in [64, mapW - viewW*scale - 64]     y in [32, mapH - viewH*scale - 32]
#
# so a zoom level is usable exactly when those intervals are non-empty:
#
#     viewW * scale <= mapW - 128      and      viewH * scale <= mapH - 64
#
# Level 2 has scale 2 (the `shl eax, 1` in its clamp block; the matching float
# is 2.0 at 0x004F3394), so with the shipped 4096x4096 map the width condition
# is `2*viewW <= 3968`, i.e. a screen no wider than 1984.
#
# Reading the live fields beats a magic number: viewW/viewH at [world+0xB4] and
# [world+0xB8] are exactly what the clamp uses (viewH already has the HUD bar
# subtracted), and mapW/mapH at [world+0xCC]/[world+0xD0] come from the loaded
# scenario. Every resolution therefore gets every zoom level that is actually
# safe for it, with no table to keep in sync -- and both axes are checked, which
# a width-only rule was not doing.
#
# The rewrite no longer fits in ZoomOut's 48 bytes, so the body goes in .text
# tail padding after the camera stubs and ZoomOut becomes a `jmp` to it.
WORLD_OBJ = 0x005A8958              # confirmed: has m_MapX +0xC4, gridW +0xD4
ZOOM_CAVE_SLOT = 160                # bytes into the cave; camera stubs use 154


def build_zoom_out_body(va, max_width=None, wide=False):
    """Assemble the replacement ZoomOut, to be placed at `va`.

        level = GetZoom()
        if level == 0:                    -> SetZoom(1)
        if level != 1:                    -> return   (already 2, or unknown)
        if world is missing or viewW <= 0 -> SetZoom(1)
        if 2*viewW > mapW - 128           -> SetZoom(1)   (not with `wide`)
        if 2*viewH > mapH - 64            -> SetZoom(1)
        if max_width and viewW > max_width-> SetZoom(1)
        else                              -> SetZoom(2)

    `wide` (--wide-zoom) drops only the width test: a view wider than the map
    is centred and drawn with sea past its sides. Height is still gated --
    nothing fills above or below the map.
    """
    b = bytearray()
    fixups = []                       # (offset_of_rel8, label)
    labels = {}

    def jmp8(cc, label):
        fixups.append((len(b) + 1, label))
        b.extend(cc + b"\x00")

    b += b"\xe8" + struct.pack("<i", GET_ZOOM_VA - (va + len(b) + 5))
    b += b"\x85\xc0"                                  # test eax, eax
    jmp8(b"\x74", "L1")                               # je  L1        (0 -> 1)
    b += b"\x83\xf8\x01"                              # cmp eax, 1
    jmp8(b"\x75", "RET")                              # jne RET       (2 -> keep)

    b += b"\x8b\x0d" + struct.pack("<I", WORLD_OBJ)   # mov ecx, [world]
    b += b"\x85\xc9"                                  # test ecx, ecx
    jmp8(b"\x74", "L1")                               # je  L1

    b += b"\x8b\x81\xb4\x00\x00\x00"                  # mov eax, [ecx+0xB4] viewW
    b += b"\x85\xc0"                                  # test eax, eax
    jmp8(b"\x7e", "L1")                               # jle L1
    if max_width is not None:
        b += b"\x81\xf8" + struct.pack("<I", max_width)   # cmp eax, max_width
        jmp8(b"\x7f", "L1")                               # jg  L1
    if not wide:
        b += b"\x03\xc0"                              # add eax, eax        *2
        b += b"\x8b\x91\xcc\x00\x00\x00"              # mov edx, [ecx+0xCC] mapW
        b += b"\x81\xea\x80\x00\x00\x00"              # sub edx, 128
        b += b"\x3b\xc2"                              # cmp eax, edx
        jmp8(b"\x7f", "L1")                           # jg  L1

    b += b"\x8b\x81\xb8\x00\x00\x00"                  # mov eax, [ecx+0xB8] viewH
    b += b"\x03\xc0"                                  # add eax, eax        *2
    b += b"\x8b\x91\xd0\x00\x00\x00"                  # mov edx, [ecx+0xD0] mapH
    b += b"\x83\xea\x40"                              # sub edx, 64
    b += b"\x3b\xc2"                                  # cmp eax, edx
    jmp8(b"\x7f", "L1")                               # jg  L1

    b += b"\x6a\x02"                                  # push 2
    jmp8(b"\xeb", "DO")                               # jmp DO
    labels["L1"] = len(b)
    b += b"\x6a\x01"                                  # L1: push 1
    labels["DO"] = len(b)
    b += b"\x8b\x0d" + struct.pack("<I", ZOOM_OBJ)    # DO: mov ecx, [zoomObj]
    b += b"\xe8" + struct.pack("<i", SET_ZOOM_VA - (va + len(b) + 5))
    labels["RET"] = len(b)
    b += b"\xc3"                                      # RET: ret

    for off, label in fixups:
        rel = labels[label] - (off + 1)
        assert -128 <= rel <= 127, f"{label} out of rel8 range ({rel})"
        b[off] = rel & 0xFF
    return bytes(b)

# Label keys in Data/text_uk.ble, for the relabelling reminder.
LABEL_KEYS = {0: "640_480", 1: "800_600", 2: "1024_768", 3: "1280_960"}

PRESETS = {
    "classic":   {0: (640, 480),   1: (800, 600),   2: (1024, 768),  3: (1280, 960)},
    "common":    {0: (1280, 720),  1: (1366, 768),  2: (1920, 1080), 3: (2560, 1440)},
    "laptop":    {0: (1280, 720),  1: (1366, 768),  2: (1600, 900),  3: (1920, 1080)},
    "1440p":     {0: (1280, 720),  1: (1366, 768),  2: (1920, 1080), 3: (2560, 1440)},
    "4k":        {0: (1280, 720),  1: (1366, 768),  2: (1920, 1080), 3: (3840, 2160)},
    "ultrawide": {0: (1280, 720),  1: (1366, 768),  2: (1920, 1080), 3: (3440, 1440)},
    "legacy":    {0: (640, 480),   1: (800, 600),   2: (1920, 1080), 3: (2560, 1440)},
}

# Standard ladder used by --auto to fill the lower slots.
LADDER = [(1280, 720), (1366, 768), (1600, 900), (1920, 1080),
          (2560, 1440), (3440, 1440), (3840, 2160)]


# --------------------------------------------------------------------------
# Camera clamp fix  (--camera-fix)   -- the real fix for the zoom-out crash
#
# World::ClampMapPosition, VA 0x0041ADD7 (X) and 0x0041AE2A (Y):
#
#   X:  if pos < 64.0:  pos = 64.0
#       else:  max = [ecx+0xCC] - [ecx+0xB4] - 64      ; mapW - viewW - 64
#              store max as the LOW dword, esi(=0) as the HIGH dword,
#              fild qword, and clamp pos down to it
#   Y:  same with 32.0 and [ecx+0xD0] - [ecx+0xB8] - 32
#
# The clamp already accounts for viewport size, which is correct while the
# viewport fits inside the map. On a big screen at the furthest zoom it does
# not, and `max` goes negative.
#
# The failure is subtle: the negative dword is stored as the LOW half of a
# 64-bit integer whose HIGH half is zero, so `fild qword` reads e.g.
# 0xFFFFFF9C as 0x00000000FFFFFF9C = +4294967196. The upper clamp does not
# invert -- it silently becomes enormous and stops clamping entirely. The
# camera can then scroll far past the map edge, the 256x256 tile grid wraps,
# and the game crashes.
#
# Fix: clamp `max` up to the axis minimum before it is stored, so it can never
# go negative. The camera then pins to the map corner and you see empty space
# past the edge instead of a wrapped island.
#
# Each site has 8 bytes to spare (the two `mov [esp+..]` stores), enough for a
# `call rel32` plus padding.
#
# CODE CAVE -- and a hard-won lesson.
#
# The first attempt put the stubs in a 41-byte run of zeros at 0x0046E374,
# "verified" by scanning for absolute pointers and rel32 branch targets. Both
# came back clean and the game crashed instantly, because that run is the tail
# of a SWITCH INDEX TABLE:
#
#   0x0046E330  mov eax, [esp+4]
#   0x0046E334  cmp eax, 0x40
#   0x0046E337  ja  default
#   0x0046E33B  mov cl, byte [eax + 0x46e35c]     <- 65-byte index table
#   0x0046E341  jmp dword [ecx*4 + 0x46e354]      <- jump table
#
# 0x46E35C + 0x41 = 0x46E39D, exactly where the zeros end. Zeros meant "default
# case". It is reached by a COMPUTED base+index address, which neither scan can
# see. Never trust a zero run inside emitted code.
#
# The stubs now live in .text's tail padding instead: the bytes between the
# section's VirtualSize and its (page-aligned) SizeOfRawData. That is past
# everything the compiler emitted, still inside the mapped executable pages,
# and 1182 bytes on this binary. verify_cave() re-derives it from the section
# headers rather than trusting these constants.
CAMERA_CAVE_VA = 0x004F2AA2
CAMERA_CAVE_OFF = 0x0F2AA2
CAMERA_CAVE_LEN = 1374


def text_tail_padding(data):
    """(file_off, va, length) of the padding after .text's virtual content."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    base = struct.unpack_from("<I", data, pe + 24 + 28)[0]      # ImageBase
    sec = pe + 24 + optsz
    for i in range(nsec):
        o = sec + i * 40
        if data[o:o + 8].rstrip(b"\0") != b".text":
            continue
        vs, va, rs, rp = struct.unpack_from("<IIII", data, o + 8)
        if vs >= rs:
            return None
        return rp + vs, base + va + vs, rs - vs
    return None


# A FIFTH SECTION, for code that does not fit the .text tail (--wide-zoom).
#
# Measured on the pristine image: the section table ends at 0x2C0 and
# SizeOfHeaders is 0x1000, so a fifth 40-byte header fits with no shifting;
# the file ends exactly at the last section's raw end (0x18B000), and
# SizeOfImage is 0x20E000. So the new section goes at file 0x18B000, VA
# 0x0060E000, and nothing that exists moves. add_section() re-derives all of
# this from the headers and refuses anything that does not match that shape.
WIDE_SECTION = (b".wzoom", 0x18B000, 0x0060E000, 0x1000)   # name, file, VA, raw
SECTION_CODE_RX = 0x60000020                                 # CODE|EXECUTE|READ


def add_section(data, name, size):
    """Append an executable section of `size` zero bytes; return (file_off, va).

    The new section goes after whatever section is last (.rsrc on the pristine
    image, .wzoom after --wide-zoom), so sections can be stacked. Refuses a
    name that is already present, and a file with bytes past its last
    section (an overlay)."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    base = struct.unpack_from("<I", data, opt + 28)[0]
    sect_align = struct.unpack_from("<I", data, opt + 32)[0]
    file_align = struct.unpack_from("<I", data, opt + 36)[0]
    size_of_image = struct.unpack_from("<I", data, opt + 56)[0]
    size_of_headers = struct.unpack_from("<I", data, opt + 60)[0]

    table = opt + optsz
    slot = table + nsec * 40
    if slot + 40 > size_of_headers:
        raise ValueError("no room for another section header")
    if any(data[slot:slot + 40]):
        raise ValueError(f"section header slot 0x{slot:X} is not empty")
    if len(name) > 8:
        raise ValueError("section name longer than 8 bytes")
    for i in range(nsec):
        if data[table + i * 40:table + i * 40 + 8].rstrip(b"\0") == name:
            raise ValueError(f"section {name.decode()} already exists")
    last = table + (nsec - 1) * 40
    _, last_va, last_rs, last_rp = struct.unpack_from("<4I", data, last + 8)
    if len(data) != last_rp + last_rs:
        raise ValueError("file does not end at its last section's raw data")

    def up(v, a):
        return (v + a - 1) // a * a

    raw = up(size, file_align)
    rva = up(last_va + struct.unpack_from("<I", data, last + 8)[0], sect_align)
    if rva != size_of_image:
        raise ValueError(f"new section RVA 0x{rva:X} != SizeOfImage 0x{size_of_image:X}")
    file_off = len(data)

    hdr = bytearray(40)
    hdr[:len(name)] = name
    struct.pack_into("<4I", hdr, 8, size, rva, raw, file_off)
    struct.pack_into("<I", hdr, 36, SECTION_CODE_RX)
    data[slot:slot + 40] = hdr
    struct.pack_into("<H", data, pe + 6, nsec + 1)
    struct.pack_into("<I", data, opt + 56, up(rva + size, sect_align))
    data.extend(b"\0" * raw)
    return file_off, base + rva


# --------------------------------------------------------------------------
# Zoom 2 on wide screens  (--wide-zoom) -- the sites, found and pinned.
#
# Spec: docs/superpowers/specs/2026-12-04-zoom2-wide-sea-fill-design.md.
# The evidence for each is in docs/reference/zoom-and-camera.md, "Zoom 2 on wide screens — the sites".
# (file_off, original_bytes, kind, description)
WIDE_ZOOM_SITES = [
    # ClampMapPosition's INT clamps: `if pos < min: pos = min; elif pos > max:
    # pos = max`. Low bound first, so a negative centre snaps back to min.
    (0x01AD77, bytes.fromhex("8b81c400000083f8407d0cc781c400000040000000eb19"
                             "8b91cc0000002b91b400000083c2c03bc27e068991c4000000"),
     "cam_int", "zoom1 m_MapX [+0xC4] to [64, mapW - viewW - 64]"),
    (0x01ADA7, bytes.fromhex("8b81c800000083f8207d0cc781c800000020000000eb19"
                             "8b91d00000002b91b800000083c2e03bc27e068991c8000000"),
     "cam_int", "zoom1 m_MapY [+0xC8] to [32, mapH - viewH - 32]"),
    (0x01AE76, bytes.fromhex("8b91c400000083fa407d0cc781c400000040000000eb1c8b81b4"
                             "0000008d7400408b81cc0000002bc63bd07e068981c4000000"),
     "cam_int", "zoom2 m_MapX to [64, mapW - 2*viewW - 64] (clobbers esi)"),
    (0x01AEA9, bytes.fromhex("8b91c800000083fa207d0cc781c800000020000000eb1c8b81b8"
                             "0000008d7400208b81d00000002bc63bd07e068981c8000000"),
     "cam_int", "zoom2 m_MapY to [32, mapH - 2*viewH - 32] (clobbers esi)"),
    (0x01AF92, bytes.fromhex("8b81c400000083f8407d0cc781c400000040000000eb1d8b91b4"
                             "0000008bb9cc000000d1ea2bfa8d57c03bc27e068991c4000000"),
     "cam_int", "zoom0 m_MapX to [64, mapW - viewW/2 - 64] (clobbers edi)"),
    (0x01AFC6, bytes.fromhex("8b81c800000083f8207d0cc781c800000020000000eb1d8b91b8"
                             "0000008bb9d0000000d1ea2bfa8d57e03bc27e068991c8000000"),
     "cam_int", "zoom0 m_MapY to [32, mapH - viewH/2 - 32] (clobbers edi)"),

    # DrawMapBlocks 0x0041B1B0 (OpenBeach DrawSeaBlocks/VisibleSeaBlocks): the
    # first column/row are `cdq; idiv` -- truncation, so a negative camera
    # rounds TOWARD the map -- and the ends are a signed >>7 plus one.
    (0x01B1C4, bytes.fromhex("8bc599f7f9"), "block_range", "first column = camX / 128"),
    (0x01B1DA, bytes.fromhex("8bc799f7f9"), "block_range", "first row = camY / 128"),
    (0x01B1FF, bytes.fromhex("03c59983e27f03c28b96b8000000c1f8074089"),
     "block_range", "end column = (viewW/zoom + camX) >> 7, + 1"),
    (0x01B232, bytes.fromhex("03c79983e27f03c2c1f807403be8"),
     "block_range", "end row = (viewH/zoom + camY) >> 7, + 1"),
    # the per-block lookup: tiles[32*row + col], skipped unless loaded; then
    # the same index re-derived to read byte +1 (the water-shimmer flag)
    (0x01B25C, bytes.fromhex("8b96d40000008b86e00000000fafd503d78d0cd038190f8487000000"),
     "block_fetch", "entry = &tiles[gridW*row + col]; skip if not loaded"),
    (0x01B2B2, bytes.fromhex("8b8ed40000008b96e00000000fafcd03cf385cca01"),
     "block_fetch", "re-derive the entry, read its shimmer flag (+1)"),

    # ScreenToWorldPoint 0x0041B360(float* out, int* screen): every hover,
    # placement and paint path reaches the map through it (18 call sites in
    # 14 functions). It refines against terrain height by sampling the
    # blocks, so an off-map point would read outside them.
    (0x01B360, bytes.fromhex("83ec08a134ac5b00"), "pick",
     "ScreenToWorldPoint entry; clamp screen to [0,mapW-1] x [0,mapH-1]"),
] + [
    # DrawRadar 0x004B0640: four DrawLine(x0, y0, x1, y1, colour) calls per
    # zoom level, from the view rect at [gui+0x108..0x114]
    (off, bytes.fromhex("e8") + struct.pack("<i", 0x004118A0 - (0x400000 + off + 5)),
     "radar", "DrawLine 0x004118A0 for the minimap camera rectangle")
    for off in (0x0B0687, 0x0B06AE, 0x0B06D5, 0x0B06FC, 0x0B0733, 0x0B0768,
                0x0B0793, 0x0B07C8, 0x0B0803, 0x0B0846, 0x0B0878, 0x0B08BB)
]

# The CLEAN map source: the .biz reader at [world+0x154] keeps a 4-slot
# round-robin cache of decoded blocks (OpenBeach MapCache). Its getters,
# thiscall (col, row) in SCREEN terms as the background-restore routine
# 0x00419D50 calls them, return the 128x128 u16 plane of that block.
# The background blocks themselves are NOT clean: gameplay bakes sprites into
# them (scatter 0x00414470) and 0x00419D50 restores them from these.
CLEAN_BLOCK_FN_VA = 0x004091A0      # colour plane (slot + 0x0C)
CLEAN_DEPTH_FN_VA = 0x00409130      # depth plane  (slot + 0x800C)
BIZ_OBJ_OFF = 0x154                 # [world+0x154] -> the .biz reader
BIZ_SIZES_OFF = 0x41028             # reader's u32 size table; entries 0 and
                                    # 1023 fingerprint the map (transposition-proof)

# Layout of the .wzoom section.
WIDE_TABLE_OFF = 0x000              # sea_fill.table_bytes(): 1536 bytes
WIDE_KEYS_OFF = 0x600               # 12 x (u32 size[0], u32 size[1023])
WIDE_CODE_OFF = 0x700               # code from here on

# CAMERA. The clamp cannot be fixed from inside: both its int AND float halves
# test the low bound first (`if pos < 64: pos = 64` jumps past the max), so a
# negative centre is snapped back to 64 on the next frame. Instead the clamp
# runs untouched (with --camera-fix's stubs) and a wrapper then overrides any
# axis whose view is wider than the map:
#
#     span = view>>1 | view | view*2      for zoom 0 | 1 | 2
#     if span + 2*margin > map:  pos = ((map - span) >> 1) & ~1,  float(pos)
#
# Every frame therefore ENDS at the centre -- a fixed point, no jitter -- and a
# view that fits is never touched. ClampMapPosition is thiscall, no stack
# arguments, plain `ret`; these are its five call sites.
CLAMP_VA = 0x0041AD60
WIDE_CLAMP_CALLERS = [0x0197EF, 0x0199BE, 0x01A7E4, 0x01A889, 0x0E9D36]


class _Asm:
    """Just enough of an assembler: bytes plus rel8 labels."""

    def __init__(self, va):
        self.va, self.b, self.labels, self.fix = va, bytearray(), {}, []

    def emit(self, hexstr, *dwords):
        self.b += bytes.fromhex(hexstr)
        for d in dwords:
            self.b += struct.pack("<i", d) if d < 0 else struct.pack("<I", d)

    def jcc8(self, opcode, label):
        self.fix.append((len(self.b) + 1, label, 1))
        self.b += bytes([opcode, 0])

    def jcc32(self, opcode8, label):
        """The near form of a short jcc opcode (0x7x -> 0F 8x)."""
        self.b += bytes([0x0F, opcode8 + 0x10])
        self.fix.append((len(self.b), label, 4))
        self.b += bytes(4)

    def jmp32(self, label):
        """jmp rel32 (e9) to a label."""
        self.b += b"\xe9"
        self.fix.append((len(self.b), label, 4))
        self.b += bytes(4)

    def call(self, target):
        self.b += b"\xe8" + struct.pack("<i", target - (self.va + len(self.b) + 5))

    def label(self, name):
        self.labels[name] = len(self.b)

    def bytes(self):
        for at, name, size in self.fix:
            rel = self.labels[name] - (at + size)
            if size == 1:
                assert -128 <= rel <= 127, name
                self.b[at] = rel & 0xFF
            else:
                self.b[at:at + 4] = struct.pack("<i", rel)
        return bytes(self.b)


def build_clamp_wrapper(va):
    """Call ClampMapPosition, then centre any axis wider than the map."""
    a = _Asm(va)
    a.emit("51")                                  # push ecx        (this)
    a.call(CLAMP_VA)
    a.emit("59")                                  # pop  ecx
    a.emit("50" "52" "56")                        # push eax / edx / esi
    a.emit("8b81", 0xFC)                          # mov eax, [ecx+0xFC]
    a.emit("8b4054")                              # mov eax, [eax+0x54]   zoom
    a.emit("83f802")                              # cmp eax, 2
    a.jcc32(0x77, "end")                          # ja end  (unknown level)
    for axis, (view, mapd, ipos, fpos, margin2) in enumerate(
            ((0xB4, 0xCC, 0xC4, 0xE4, 128), (0xB8, 0xD0, 0xC8, 0xE8, 64))):
        a.emit("8b91", view)                      # mov edx, [ecx+view]
        a.emit("83f801")                          # cmp eax, 1
        a.jcc8(0x74, f"scaled{axis}")             # je  scaled (zoom 1: x1)
        a.emit("85c0")                            # test eax, eax
        a.jcc8(0x74, f"half{axis}")               # je  half   (zoom 0: /2)
        a.emit("03d2")                            # add edx, edx (zoom 2: x2)
        a.jcc8(0xEB, f"scaled{axis}")
        a.label(f"half{axis}")
        a.emit("d1ea")                            # shr edx, 1
        a.label(f"scaled{axis}")
        a.emit("8db2", margin2)                   # lea esi, [edx+2*margin]
        a.emit("3bb1", mapd)                      # cmp esi, [ecx+map]
        a.jcc8(0x7E, f"skip{axis}")               # jle skip (fits)
        a.emit("8bb1", mapd)                      # mov esi, [ecx+map]
        a.emit("2bf2")                            # sub esi, edx
        a.emit("d1fe")                            # sar esi, 1
        a.emit("83e6fe")                          # and esi, -2
        a.emit("89b1", ipos)                      # mov [ecx+int], esi
        a.emit("db81", ipos)                      # fild  dword [ecx+int]
        a.emit("d999", fpos)                      # fstp  dword [ecx+float]
        a.label(f"skip{axis}")
    a.label("end")
    a.emit("5e" "5a" "58" "c3")                   # pop esi / edx / eax; ret
    return a.bytes()


def apply_wide_camera(data, sec_off, sec_va, code_off):
    """Place the clamp wrapper at sec+code_off and retarget the five callers.
    Returns the number of section bytes used."""
    for off in WIDE_CLAMP_CALLERS:
        want = b"\xe8" + struct.pack("<i", CLAMP_VA - (0x400000 + off + 5))
        if bytes(data[off:off + 5]) != want:
            raise ValueError(f"0x{off:06X} is not `call ClampMapPosition`")
    va = sec_va + code_off
    body = build_clamp_wrapper(va)
    at = sec_off + code_off
    if any(data[at:at + len(body)]):
        raise ValueError(f"section slot 0x{at:X} is not empty")
    data[at:at + len(body)] = body
    for off in WIDE_CLAMP_CALLERS:
        data[off + 1:off + 5] = struct.pack("<i", va - (0x400000 + off + 5))
    return len(body)


# DRAWING. DrawMapBlocks 0x0041B1B0 walks block columns/rows over the view.
#
#  * Its first column/row are `cdq; idiv 128` -- truncation, so camX = -500
#    starts at column -3 and the left 116 px are never drawn. Both become a
#    call to floor division. (The ends are `(view/scale + cam) >> 7` + 1, and
#    that sum is always positive once the camera is centred, so they stay.)
#  * Its per-block lookup `tiles[32*row + col]` has no bounds check: column -1
#    is the previous row's last block -- the wrapped island. It becomes a call
#    to FETCH, which returns the entry in ecx, or 0 to skip:
#
#        row outside the grid                 -> skip
#        column inside                        -> the stock entry (skip unless loaded)
#        column outside (d = distance from the map, 1, 2, ...)
#            source = the fill table's left/right block for this row and map,
#                     or the row's own edge block for a map not in the table
#            buffer = that block from the CLEAN .biz source, colour and depth
#                     interleaved as the restore routine 0x00419D50 does it,
#                     mirrored left-right when d is odd -- so column -1 is the
#                     reflection of what lies just inside the edge
#            entry  = {loaded 1, the source's own shimmer flag, buffer}
#
#    The shimmer re-read at 0x0041B2B2 re-derives the index from row/col;
#    ecx still holds FETCH's entry there, so it becomes `cmp [ecx+1], bl`.
#
# Fill buffers are decoded once and cached in 128 slots (32 rows x 2 sides x
# mirrored or not), 64 KB each from the game's own malloc, allocated on first
# use and reused for every later map. Asking the 4-slot .biz cache for ~40
# blocks every frame would thrash it into ~40 RefPack decodes per frame.
#
# The map is identified by size[0] and size[1023] of the .biz reader's size
# table -- unique across all twelve maps, and unchanged by the reader storing
# its tables transposed (the loader at 0x00408F40 does). A change of map
# invalidates every slot.
#
# Writable state goes in .data's zero tail -- the bytes between VirtualSize
# and the page boundary, mapped read-write and never referenced -- the same
# idea as the .text tail the camera stubs use. The new section stays RX.
MALLOC_IAT = 0x004F31C8             # msvcrt!malloc, cdecl
DRAW_FETCH_OFF = 0x01B25C           # block_fetch sites (WIDE_ZOOM_SITES)
DRAW_SHIMMER_OFF = 0x01B2B2
DRAW_FETCH_SKIP_VA = 0x0041B2FF     # the column loop's `next column`
DRAW_COL_OFF, DRAW_ROW_OFF = 0x01B1C4, 0x01B1DA
FILL_SLOTS = 32 * 2 * 3            # rows x sides x {plain, mirrored, first column}
FILL_BORDER_PX = 8                 # map px of darker band touching the map
DISPLAY_OBJ = 0x005A88B0           # [+0x44] == 1: the 555 pixel format (0x004090C7)

# state block, at the 16-aligned start of .data's tail
ST_KEY0, ST_KEY1, ST_TABLE = 0x00, 0x04, 0x08    # current map, its table rows
ST_FAKE = 0x10                                   # the entry FETCH hands out
ST_PICK = 0x18                                   # the clamped point PICK hands on
ST_SLOTS = 0x20                                  # {u32 buffer, u8 valid, u8 shimmer}
ST_SIZE = ST_SLOTS + FILL_SLOTS * 8


def data_tail_padding(data):
    """(va, length) of .data's zero tail: VirtualSize up to the page boundary."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
    for i in range(nsec):
        o = pe + 24 + optsz + i * 40
        if bytes(data[o:o + 8]).rstrip(b"\0") == b".data":
            vs, rva = struct.unpack_from("<2I", data, o + 8)
            ch = struct.unpack_from("<I", data, o + 36)[0]
            if not ch & 0x80000000:
                return None                          # not writable
            end = base + rva + vs
            return end, ((end + 0xFFF) & ~0xFFF) - end
    return None


def build_wide_draw(va, state_va, table_va, keys_va):
    """The three DrawMapBlocks helpers. Returns (code, {name: va})."""
    a = _Asm(va)
    st = lambda off: state_va + off                  # noqa: E731
    entry = {}

    # floor(reg / ecx) into eax, for the first column (ebp) and row (edi)
    for name, mov in (("col", "8bc5"), ("row", "8bc7")):
        entry[name] = va + len(a.b)
        a.emit(mov + "99" "f7f9")                    # mov eax, reg; cdq; idiv ecx
        a.emit("85d2")                               # test edx, edx
        a.emit("7d01" "48")                          # jge +1; dec eax
        a.emit("c3")

    # FETCH: esi = world, edi = column, ebp = row, ebx = 0 -> ecx
    entry["fetch"] = va + len(a.b)
    a.emit("8b86", 0xD8)                             # mov eax, [esi+0xD8]  gridH
    a.emit("3be8")                                   # cmp ebp, eax
    a.jcc8(0x73, "skip")                             # jae skip (negative too)
    a.emit("8b96", 0xD4)                             # mov edx, [esi+0xD4]  gridW
    a.emit("3bfa")                                   # cmp edi, edx
    a.jcc8(0x73, "outside")                          # jae outside
    a.emit("0fafd5" "03d7")                          # imul edx, ebp; add edx, edi
    a.emit("8b86", 0xE0)                             # mov eax, [esi+0xE0]  tiles
    a.emit("8d0cd0")                                 # lea ecx, [eax+edx*8]
    a.emit("803900")                                 # cmp byte [ecx], 0
    a.jcc8(0x74, "skip")                             # je skip  (not loaded)
    a.emit("c3")
    a.label("skip")
    a.emit("33c9" "c3")                              # xor ecx, ecx; ret

    a.label("outside")
    a.emit("83fd20")                                 # cmp ebp, 32 (slot rows)
    a.jcc8(0x73, "skip")
    a.emit("53" "56" "57" "55")                      # push ebx/esi/edi/ebp
    a.emit("83ec18")                                 # sub esp, 24: slot, idx, mask,
                                                     #   reader, border lo, border hi
    a.emit("33db" "85ff")                            # xor ebx, ebx; test edi, edi
    a.jcc8(0x7C, "left")                             # jl left
    a.emit("2bfa" "47" "43")                         # d = col - gridW + 1; side 1
    a.jcc8(0xEB, "dist")
    a.label("left")
    a.emit("f7df")                                   # neg edi: d = -col; side 0
    a.label("dist")
    # kind: 2 = the first column (mirrored, with the border), 1 = mirrored, 0 = plain
    a.emit("8bc7" "83e001")                          # eax = d & 1
    a.emit("83ff01")
    a.jcc8(0x75, "kind")                             # d != 1
    a.emit("b8", 2)
    a.label("kind")
    a.emit("8bf8")                                   # edi = kind
    a.emit("f7d8" "1bc0" "83e07f")                   # mask = kind ? 127 : 0
    a.emit("89442408")                               # mov [esp+8], eax
    a.emit("33c0" "33d2")                            # border [lo, hi) = empty
    a.emit("83ff02")
    a.jcc8(0x75, "nobord")
    a.emit("b8", 128 - FILL_BORDER_PX)               # left side: the right edge
    a.emit("ba", 128)
    a.emit("85db")
    a.jcc8(0x74, "nobord")
    a.emit("33c0")                                   # right side: the left edge
    a.emit("ba", FILL_BORDER_PX)
    a.label("nobord")
    a.emit("89442410" "89542414")                    # [esp+0x10], [esp+0x14]
    a.emit("8d046b")                                 # eax = row*2 + side
    a.emit("8d0440" "03c7")                          # *3 + kind
    a.emit("8d04c5", st(ST_SLOTS))                   # lea eax, [eax*8 + slots]
    a.emit("890424")                                 # mov [esp], eax
    a.emit("8b8e", BIZ_OBJ_OFF)                      # mov ecx, [esi+0x154]  reader
    a.emit("85c9")
    a.jcc32(0x74, "fail")
    a.emit("894c240c")                               # mov [esp+0xC], ecx
    k1 = BIZ_SIZES_OFF + 1023 * 4
    a.emit("8b91", BIZ_SIZES_OFF)                    # mov edx, [ecx+size[0]]
    a.emit("3b15", st(ST_KEY0))
    a.jcc8(0x75, "newmap")
    a.emit("8b91", k1)                               # mov edx, [ecx+size[1023]]
    a.emit("3b15", st(ST_KEY1))
    a.jcc8(0x74, "keyok")
    a.label("newmap")
    a.emit("8b91", BIZ_SIZES_OFF)
    a.emit("8915", st(ST_KEY0))
    a.emit("8b91", k1)
    a.emit("8915", st(ST_KEY1))
    a.emit("c705", st(ST_TABLE), 0)                  # table = none (edge fallback)
    a.emit("33c0")                                   # i = 0
    a.label("search")
    a.emit("8b14c5", keys_va)                        # mov edx, [i*8 + keys]
    a.emit("3b15", st(ST_KEY0))
    a.jcc8(0x75, "next")
    a.emit("8b14c5", keys_va + 4)
    a.emit("3b15", st(ST_KEY1))
    a.jcc8(0x75, "next")
    a.emit("c1e007")                                 # shl eax, 7: 32 rows x 4 bytes
    a.emit("05", table_va)                           # add eax, table
    a.emit("a3", st(ST_TABLE))
    a.jcc8(0xEB, "clear")
    a.label("next")
    a.emit("40" "83f80c")                            # inc eax; cmp eax, 12
    a.jcc8(0x7C, "search")
    a.label("clear")
    a.emit("b8", st(ST_SLOTS) + 4)                   # every slot's valid byte
    a.emit("b9", FILL_SLOTS)
    a.label("clr")
    a.emit("c60000" "83c008" "49")                   # mov byte [eax], 0; add eax, 8; dec ecx
    a.jcc8(0x75, "clr")
    a.emit("8b0424")                                 # mov eax, [esp]  slot

    a.label("keyok")
    a.emit("80780400")                               # cmp byte [eax+4], 0  valid?
    a.jcc32(0x75, "ready")
    a.emit("8b08" "85c9")                            # buffer yet?
    a.jcc8(0x75, "havebuf")
    a.emit("68", 0x10000)                            # push 64 KB
    a.emit("ff15", MALLOC_IAT)                       # call [malloc]
    a.emit("83c404" "85c0")
    a.jcc32(0x74, "fail")
    a.emit("8b0c24" "8901" "8bc1")                   # slot->buffer = eax; eax = slot
    a.label("havebuf")
    a.emit("8b15", st(ST_TABLE))                     # source block index -> edx
    a.emit("85d2")
    a.jcc8(0x74, "edge")
    a.emit("8d14aa" "0fb7145a")                      # edx = table[row*4 + side*2]
    a.jcc8(0xEB, "idx")
    a.label("edge")                                  # unknown map: the row's edge
    a.emit("8b96", 0xD4)                             # mov edx, gridW
    a.emit("4a" "0fafd3")                            # (gridW-1) * side
    a.emit("8bcd" "c1e105" "03d1")                   # + row*32
    a.label("idx")
    a.emit("89542404")                               # mov [esp+4], edx
    # the source's shimmer flag: tiles[gridW*srow + col].byte1
    a.emit("8bca" "c1e905" "83e21f")                 # ecx = srow, edx = col
    a.emit("0faf8e", 0xD4)                           # imul ecx, gridW
    a.emit("03ca")
    a.emit("8b96", 0xE0)
    a.emit("8a4cca01" "884805")                      # slot->shimmer = byte1
    # depth then colour, getter(col, row) on the reader -- as 0x00419D50
    for getter in (CLEAN_DEPTH_FN_VA, CLEAN_BLOCK_FN_VA):
        a.emit("8b542404" "8bca" "c1e905" "51")      # push srow
        a.emit("83e21f" "52")                        # push col
        a.emit("8b4c2414")                           # mov ecx, reader
        a.call(getter)
        if getter == CLEAN_DEPTH_FN_VA:
            a.emit("8be8")                           # mov ebp, eax  depth plane
    a.emit("8bf0")                                   # mov esi, eax  colour plane
    a.emit("8b0424" "8b38")                          # edi = slot->buffer
    a.emit("8b5c2408" "33c9")                        # ebx = mask; i = 0
    a.label("px")
    a.emit("8bc1" "33c3")                            # eax = i ^ mask (mirrors x)
    a.emit("0fb7544500" "c1e210")                    # edx = depth << 16
    a.emit("668b1446")                               # dx = colour
    a.emit("89148f")                                 # buffer[i] = edx
    a.emit("41" "81f9", 0x4000)                      # inc ecx; cmp ecx, 128*128
    a.jcc8(0x7C, "px")
    # Shade it, so players can see where the map ends: 3/4 brightness, and
    # 1/2 in the border band. Per channel, in the live pixel format.
    a.emit("a1", DISPLAY_OBJ)
    a.emit("83784401")                               # cmp dword [eax+0x44], 1
    a.emit("bb", 0x39E7)                             # 565: quarter mask
    a.emit("be", 0x7BEF)                             #      half mask
    a.jcc8(0x75, "fmt")
    a.emit("bb", 0x1CE7)                             # 555
    a.emit("be", 0x3DEF)
    a.label("fmt")
    a.emit("33c9")
    a.label("dim")
    a.emit("0fb7048f")                               # movzx eax, word [edi+ecx*4]
    a.emit("8bd1" "83e27f")                          # edx = x
    a.emit("3b542410")
    a.jcc8(0x7C, "full")                             # x < lo
    a.emit("3b542414")
    a.jcc8(0x7D, "full")                             # x >= hi
    a.emit("d1e8" "23c6")                            # border: c >> 1 & half
    a.jcc8(0xEB, "put")
    a.label("full")
    a.emit("8bd0" "c1ea02" "23d3" "2bc2")            # c - (c >> 2 & quarter)
    a.label("put")
    a.emit("6689048f")                               # mov [edi+ecx*4], ax
    a.emit("41" "81f9", 0x4000)
    a.jcc8(0x7C, "dim")
    a.emit("8b0424" "c6400401")                      # slot->valid = 1

    a.label("ready")                                 # eax = slot
    a.emit("8b08" "890d", st(ST_FAKE) + 4)           # fake.buffer = slot->buffer
    a.emit("8a4805" "880d", st(ST_FAKE) + 1)         # fake.shimmer
    a.emit("c605", st(ST_FAKE))
    a.emit("01")                                     # fake.loaded = 1
    a.emit("b9", st(ST_FAKE))
    a.jcc8(0xEB, "out")
    a.label("fail")
    a.emit("33c9")
    a.label("out")
    a.emit("83c418" "5d" "5f" "5e" "5b" "c3")
    return a.bytes(), entry


def wide_state_va(data):
    """The 16-aligned state block in .data's zero tail; raises if it won't fit."""
    tail = data_tail_padding(data)
    if tail is None:
        raise ValueError("no writable .data tail for the fill state")
    state_va = (tail[0] + 15) & ~15
    if state_va + ST_SIZE > tail[0] + tail[1]:
        raise ValueError(f".data tail too small: {tail[1]} bytes")
    return state_va


def apply_wide_zoom(data, sec_off, sec_va, code_off, fill_table, keys):
    """Sea past the map's sides: the fill table and map keys at the section's
    head, the DrawMapBlocks helpers at code_off, and the four sites
    retargeted. Returns the number of code bytes used."""
    if len(fill_table) != 0x600 or len(keys) != 12 * 8:
        raise ValueError("fill table must be 1536 bytes and keys 96")
    sites = {o: orig for o, orig, kind, _ in WIDE_ZOOM_SITES}
    for off in (DRAW_COL_OFF, DRAW_ROW_OFF, DRAW_FETCH_OFF, DRAW_SHIMMER_OFF):
        if bytes(data[off:off + len(sites[off])]) != sites[off]:
            raise ValueError(f"0x{off:06X} does not hold its pristine bytes")
    state_va = wide_state_va(data)
    code, entry = build_wide_draw(sec_va + code_off, state_va,
                                  sec_va + WIDE_TABLE_OFF, sec_va + WIDE_KEYS_OFF)
    raw = WIDE_SECTION[3]
    if code_off + len(code) > raw:
        raise ValueError(f"section full: {code_off + len(code)} > {raw}")
    for off, blob in ((WIDE_TABLE_OFF, fill_table), (WIDE_KEYS_OFF, keys),
                      (code_off, code)):
        at = sec_off + off
        if any(data[at:at + len(blob)]):
            raise ValueError(f"section slot 0x{at:X} is not empty")
        data[at:at + len(blob)] = blob

    def call(off, target):
        return b"\xe8" + struct.pack("<i", target - (0x400000 + off + 5))

    data[DRAW_COL_OFF:DRAW_COL_OFF + 5] = call(DRAW_COL_OFF, entry["col"])
    data[DRAW_ROW_OFF:DRAW_ROW_OFF + 5] = call(DRAW_ROW_OFF, entry["row"])
    n = len(sites[DRAW_FETCH_OFF])
    je = DRAW_FETCH_OFF + 7                          # after call + test
    site = (call(DRAW_FETCH_OFF, entry["fetch"]) + b"\x85\xc9"
            + b"\x0f\x84" + struct.pack("<i", DRAW_FETCH_SKIP_VA - (0x400000 + je + 6)))
    data[DRAW_FETCH_OFF:DRAW_FETCH_OFF + n] = site + b"\x90" * (n - len(site))
    n = len(sites[DRAW_SHIMMER_OFF])
    data[DRAW_SHIMMER_OFF:DRAW_SHIMMER_OFF + n] = b"\x38\x59\x01" + b"\x90" * (n - 3)
    return len(code)


# PICKING. Every hover, placement and paint path reaches the map through
# ScreenToWorldPoint 0x0041B360(float* out, int* point), thiscall on the world,
# `point` in map pixels (camera + cursor / scale). Its height sampler 0x00418D80
# bounds-checks, but the point it returns is unclamped, and the callers index
# the terrain grid with it -- modulo, so a cursor over the left fill would land
# on the island's far side. The entry becomes a jmp to a stub that clamps a
# COPY of the point to [0, mapW-1] x [0, mapH-1] (the sampler's own range) and
# passes the copy on: the caller's point is never written. Placing and painting
# off the map then act on the edge ring, which the game keeps unbuildable.
PICK_OFF = 0x01B360
PICK_RESUME_VA = 0x0041B368          # after the 8 bytes the jmp replaces


# Cursor picks come from the game-mode methods (all 14 of them, 0x004A6EE0 ..
# 0x004A9F1C, compute camera + cursor). Stock could never pick below the
# camera minimum or past the far clamp, so those are kept inside the band
# stock could reach -- the fill must not open up the map's outer 64 px, which
# on maps 2, 3, 4, 11 and 12 is land. Every other caller (the per-frame
# update, the shimmer survey) gets the sampler's own range, identity in-map.
PICK_MODE_LO, PICK_MODE_HI = 0x004A6EE0, 0x004AA000
PICK_MARGIN = (64, 32)               # the camera clamp's X and Y minimum


def build_pick_stub(va, point_va):
    a = _Asm(va)
    a.emit("50" "52" "53" "56")                      # push eax / edx / ebx / esi
    a.emit("8b542418")                               # mov edx, [esp+0x18]  point
    a.emit("8b5c2410")                               # mov ebx, [esp+0x10]  return address
    a.emit("81eb", PICK_MODE_LO)
    a.emit("81fb", PICK_MODE_HI - PICK_MODE_LO)
    a.emit("1bdb")                                   # sbb ebx, ebx: -1 for a game mode
    for axis, (src, size, margin) in enumerate(((0, 0xCC, PICK_MARGIN[0]),
                                                (4, 0xD0, PICK_MARGIN[1]))):
        a.emit(f"8b42{src:02x}")                     # mov eax, [edx+src]
        a.emit("8bf3" f"83e6{margin:02x}")           # esi = lo = margin or 0
        a.emit("3bc6")
        a.jcc8(0x7D, f"lo{axis}")                    # jge
        a.emit("8bc6")
        a.label(f"lo{axis}")
        a.emit("f7de" "03b1", size)                  # esi = size - lo
        a.emit("4e" "3bc6")                          # hi = size - 1 - lo
        a.jcc8(0x7E, f"hi{axis}")                    # jle
        a.emit("8bc6")
        a.label(f"hi{axis}")
        a.emit("a3", point_va + src)
    a.emit("c7442418", point_va)                     # point = &copy
    a.emit("5e" "5b" "5a" "58")                      # pop esi / ebx / edx / eax
    a.emit("83ec08" "a134ac5b00")                    # the replaced instructions
    a.emit("e9", PICK_RESUME_VA - (va + len(a.b) + 5))
    return a.bytes()


# MINIMAP. DrawRadar 0x004B0640 draws the camera rectangle as four
# DrawLine(x0, y0, x1, y1, colour) calls per zoom level, from the view rect at
# [gui+0x108..0x114] (zoom 2 doubles its width and height from the top-left).
# With the camera centred past the map's edge that rect pokes out of the
# minimap. All twelve calls go through a stub that clamps the four coordinates
# to the minimap widget's own rect -- [[gui+0xFC] + 4 .. +0x10], the rect
# 0x004B04B0 reads to scale the view -- and then jumps on to DrawLine with the
# stack exactly as the caller built it. esi is the gui object at every call:
# DrawLine preserves it. Inclusive bounds: a fitting view's rect reaches the
# widget's right/bottom edge exactly, and must draw as before.
DRAWLINE_VA = 0x004118A0
RADAR_WIDGET_OFF = 0xFC


def build_radar_stub(va):
    a = _Asm(va)
    a.emit("50" "52")                                # push eax / edx
    a.emit("8b96", RADAR_WIDGET_OFF)                 # mov edx, [esi+0xFC]
    a.emit("85d2")
    a.jcc8(0x74, "go")
    # args after the two pushes: x0 +0xC, y0 +0x10, x1 +0x14, y1 +0x18
    for n, (arg, lo, hi) in enumerate(((0x0C, 4, 0xC), (0x10, 8, 0x10),
                                       (0x14, 4, 0xC), (0x18, 8, 0x10))):
        a.emit(f"8b4424{arg:02x}")                   # mov eax, [esp+arg]
        a.emit(f"3b42{lo:02x}")                      # cmp eax, [edx+lo]
        a.jcc8(0x7D, f"a{n}")                        # jge
        a.emit(f"8b42{lo:02x}")
        a.label(f"a{n}")
        a.emit(f"3b42{hi:02x}")                      # cmp eax, [edx+hi]
        a.jcc8(0x7E, f"b{n}")                        # jle
        a.emit(f"8b42{hi:02x}")
        a.label(f"b{n}")
        a.emit(f"894424{arg:02x}")                   # mov [esp+arg], eax
    a.label("go")
    a.emit("5a" "58")                                # pop edx / eax
    a.emit("e9", DRAWLINE_VA - (va + len(a.b) + 5))  # on to DrawLine
    return a.bytes()


def apply_wide_radar(data, sec_off, sec_va, code_off):
    """Route the twelve radar DrawLine calls through the clamp; returns bytes used."""
    sites = [(o, b) for o, b, kind, _ in WIDE_ZOOM_SITES if kind == "radar"]
    for off, orig in sites:
        if bytes(data[off:off + len(orig)]) != orig:
            raise ValueError(f"0x{off:06X} is not `call DrawLine`")
    va = sec_va + code_off
    body = build_radar_stub(va)
    at = sec_off + code_off
    if code_off + len(body) > WIDE_SECTION[3] or any(data[at:at + len(body)]):
        raise ValueError(f"section slot 0x{at:X} is not free")
    data[at:at + len(body)] = body
    for off, _ in sites:
        data[off + 1:off + 5] = struct.pack("<i", va - (0x400000 + off + 5))
    return len(body)


def apply_wide_pick(data, sec_off, sec_va, code_off):
    """Clamp the picking point; returns the number of section bytes used."""
    orig = {o: b for o, b, _, _ in WIDE_ZOOM_SITES}[PICK_OFF]
    if bytes(data[PICK_OFF:PICK_OFF + len(orig)]) != orig:
        raise ValueError(f"0x{PICK_OFF:06X} does not hold its pristine bytes")
    va = sec_va + code_off
    body = build_pick_stub(va, wide_state_va(data) + ST_PICK)
    at = sec_off + code_off
    if code_off + len(body) > WIDE_SECTION[3] or any(data[at:at + len(body)]):
        raise ValueError(f"section slot 0x{at:X} is not free")
    data[at:at + len(body)] = body
    data[PICK_OFF:PICK_OFF + len(orig)] = (
        b"\xe9" + struct.pack("<i", va - (0x400000 + PICK_OFF + 5))
        + b"\x90" * (len(orig) - 5))
    return len(body)

# THERE ARE SEVEN OF THESE SITES, NOT TWO.
#
# ClampMapPosition starts at VA 0x0041AD60 and switches on the ZOOM LEVEL:
#
#   zoom = [[ecx+0xFC] + 0x54]
#   zoom == 1 -> block at 0x0041AD77     world units per screen pixel = 1
#   zoom == 2 -> block at 0x0041AE76                                    2
#   zoom == 0 -> block at 0x0041AF92                                    0.5
#
# Each block clamps four things, and the scale shows up as a shift on the
# viewport size before it is subtracted:
#
#   int   m_MapX          [+0xC4] to [64, mapW - viewW*scale - 64]   SAFE
#   int   m_MapY          [+0xC8] to [32, mapH - viewH*scale - 32]   SAFE
#   float m_MapPosition.x [+0xE4] to [64.0, same]                    BUGGY
#   float m_MapPosition.y [+0xE8] to [32.0, same]                    BUGGY
#
# The integer clamps use a signed `cmp`/`jle` and handle a negative maximum
# correctly. The float ones go through `fild qword [esp+8]` with the HIGH dword
# forced to esi (== 0), so a negative maximum is read as a huge POSITIVE double
# and the upper clamp silently disappears. That is the bug.
#
# An earlier version of this script patched only the two stores in the zoom==1
# block, so ZOOM 0 AND ZOOM 2 WERE NEVER FIXED. The 1440p zoom-2 test that
# concluded "the camera fix is correct but not sufficient, the rest must be in
# the tile fetch" was therefore run against an unpatched clamp -- it did not
# measure what it was thought to measure.
#
# The zoom==2 X path stores TWICE: once as `edx - 64` for the comparison, then
# again as plain `edx` before subtracting 64.0 in floating point. Both need
# clamping, and the second one to 128 so that `edx - 64.0 >= 64.0` -- which
# keeps the exact `edx == eax + 64` relationship the original code has.
#
# (file_off, original_bytes, register, minimum, description)
_STORE_EAX = bytes.fromhex("89442408" "8974240c")
_STORE_EDX = bytes.fromhex("89542408" "8974240c")

CAMERA_SITES = [
    (0x01AE07, _STORE_EAX, "eax", 0x40, "zoom1 X: mapW - viewW - 64"),
    (0x01AE5C, _STORE_EDX, "edx", 0x20, "zoom1 Y: mapH - viewH - 32"),
    (0x01AF10, _STORE_EAX, "eax", 0x40, "zoom2 X: mapW - 2*viewW - 64 (compare)"),
    (0x01AF29, _STORE_EDX, "edx", 0x80, "zoom2 X: mapW - 2*viewW (result, -64.0 later)"),
    (0x01AF77, _STORE_EAX, "eax", 0x20, "zoom2 Y: mapH - 2*viewH - 32"),
    (0x01B02C, _STORE_EDX, "edx", 0x40, "zoom0 X: mapW - viewW/2 - 64"),
    (0x01B085, _STORE_EDX, "edx", 0x20, "zoom0 Y: mapH - viewH/2 - 32"),
]

# cmp r32, imm32 -- imm32 rather than imm8 because one minimum is 0x80, which
# as a sign-extended imm8 would be -128 and would never trigger.
_CMP = {"eax": b"\x81\xf8", "edx": b"\x81\xfa"}
_MOV = {"eax": b"\xb8", "edx": b"\xba"}             # mov r32, imm32
_ST = {"eax": b"\x89\x44\x24\x0c", "edx": b"\x89\x54\x24\x0c"}   # mov [esp+0xC], r32

CAMERA_STUB_LEN = 22


def build_camera_stub(reg, minimum):
    """Clamp reg up to `minimum`, then do the two stores the original did.

    Inside the stub esp is 4 lower (the call pushed a return address), so the
    original [esp+8] / [esp+0xC] become [esp+0xC] / [esp+0x10].
    """
    b = bytearray()
    b += _CMP[reg] + struct.pack("<I", minimum)   # cmp reg, min   (signed)
    b += b"\x7d\x05"                              # jge +5  (skip the mov)
    b += _MOV[reg] + struct.pack("<I", minimum)   # mov reg, min
    b += _ST[reg]                                 # mov [esp+0xC], reg
    b += b"\x89\x74\x24\x10"                      # mov [esp+0x10], esi
    b += b"\xc3"                                  # ret
    assert len(b) == CAMERA_STUB_LEN, len(b)
    return bytes(b)


# --------------------------------------------------------------------------
# Front-end resolution  (--frontend WxH)
#
# CORRECTION to an earlier model. The notes used to say the front-end "draws
# through a hardcoded 800x600 canvas, scaled up to the screen with 4:3
# preserved". That is wrong, and the truth is simpler:
#
#   THE FRONT-END SWITCHES THE ACTUAL DISPLAY MODE TO 800x600.
#
# `FrontEnd::SetMode(w, h)` at 0x004E41E0 compares against the live mode at
# [[0x5A88B0]+4] / +8 and, if different, calls 0x00410960 -- which does
# SetRect / AdjustWindowRectEx / SetWindowPos and stores the new size. It is a
# real mode change, not a virtual canvas.
#
# Everything that looked mysterious follows from that:
#   * the mouse is confined to an 800x600 area because the SCREEN is 800x600
#   * the menus look soft because the wrapper upscales 800x600 to the panel
#   * a larger mainmenu.tga did nothing except show its top-left corner,
#     because ShowScreen still samples an 800x600 source rect
#
# Five call sites pass a literal 800x600; three more pass registers (those are
# the "go back to the game's resolution" paths and must NOT be touched).
#
# ShowScreen (0x004E3C00) separately builds an 800x600 SOURCE rect for the
# background blit, so that has to move in step or the new art is cropped.
FRONTEND_MODE_SITES = [
    (0x0E2872, "h", "Display ctor 0x0040BAB0 (startup mode)"),
    (0x0E2877, "w", "Display ctor 0x0040BAB0 (startup mode)"),
    (0x0E8304, "h", "SetMode call at 0x004E8325"),
    (0x0E8320, "w", "SetMode call at 0x004E8325"),
    (0x0E86FF, "h", "SetMode call at 0x004E8712"),
    (0x0E870D, "w", "SetMode call at 0x004E8712"),
    (0x0E8E98, "h", "SetMode call at 0x004E8EA2"),
    (0x0E8E9D, "w", "SetMode call at 0x004E8EA2"),
    (0x0E9054, "h", "SetMode call at 0x004E906B"),
    (0x0E9066, "w", "SetMode call at 0x004E906B"),
    (0x0E9A97, "h", "SetMode call at 0x004E9AB1"),
    (0x0E9A9C, "w", "SetMode call at 0x004E9AB1"),
]

# `mov <slot>, imm32` forms. The prefix length varies (esp-relative is 4 bytes,
# ebp-relative is 3), so each site carries its own and the immediate sits
# straight after it.
#
# THE DRAW REGION IS SEPARATE FROM THE DISPLAY MODE, and missing it is what the
# first 1080p test hit: the screen really was 1920x1080 and the mouse really was
# free, but only the top-left 800x600 was drawn, because
# `0x004E6960` (`obj[+0x2C] = w; obj[+0x30] = h`) had still been handed 800x600.
# Its arguments are stored at 0x004E9AA1/0x004E9AA9 and survive the SetMode call
# above them, which is why patching the pushes alone was not enough.
FRONTEND_RECT_SITES = [
    (0x0E3C4C, "w", bytes.fromhex("c7442430"), "ShowScreen source rect width"),
    (0x0E3C54, "h", bytes.fromhex("c7442434"), "ShowScreen source rect height"),
    (0x0E6469, "w", bytes.fromhex("c7452c"), "front-end canvas descriptor width"),
    (0x0E6470, "h", bytes.fromhex("c74530"), "front-end canvas descriptor height"),
    (0x0E9AA1, "w", bytes.fromhex("c7442410"), "draw region width -> 0x004E6960"),
    (0x0E9AA9, "h", bytes.fromhex("c7442414"), "draw region height -> 0x004E6960"),
    # The TGA() script widget does NOT go through ShowScreen. Its draw method
    # (0x004C8710, a virtual -- no direct callers) blits [this+0x44] with its
    # OWN hardcoded 800x600 source rect to dest (0,0), ignoring the four
    # coordinates written in the script. Every front-end background comes in
    # through here: `TGA(0, 0, 800, 600, mainmenu.tga)` and the 16 others.
    # Missing this drew only the top-left 800x600 of the new art and left the
    # rest of the screen as an undrawn black back buffer.
    (0x0C873C, "w", bytes.fromhex("c7442428"), "TGA widget source rect width"),
    (0x0C8744, "h", bytes.fromhex("c744242c"), "TGA widget source rect height"),
]


def apply_frontend(data, w, h, credits_line_h=None):
    want = {"w": 800, "h": 600}
    new = {"w": w, "h": h}
    for off, axis, desc in FRONTEND_MODE_SITES:
        if data[off] != 0x68:
            print(f"  MISMATCH 0x{off:06X}: expected a push imm32 (0x68), "
                  f"found 0x{data[off]:02X}")
            return False
        cur = struct.unpack_from("<I", data, off + 1)[0]
        if cur != want[axis]:
            print(f"  MISMATCH 0x{off:06X}: expected push {want[axis]}, "
                  f"found {cur}")
            return False
    for off, axis, pre, desc in FRONTEND_RECT_SITES:
        n = len(pre)
        if bytes(data[off:off + n]) != pre:
            print(f"  MISMATCH 0x{off:06X}: expected {pre.hex()}, "
                  f"found {bytes(data[off:off+n]).hex()}")
            return False
        cur = struct.unpack_from("<I", data, off + n)[0]
        if cur != want[axis]:
            print(f"  MISMATCH 0x{off:06X}: expected {want[axis]}, found {cur}")
            return False

    for off, axis, desc in FRONTEND_MODE_SITES:
        struct.pack_into("<I", data, off + 1, new[axis])
        print(f"  0x{off:06X}  push {want[axis]:>4} -> {new[axis]:<5} {desc}")
    for off, axis, pre, desc in FRONTEND_RECT_SITES:
        struct.pack_into("<I", data, off + len(pre), new[axis])
        print(f"  0x{off:06X}  {want[axis]:>4} -> {new[axis]:<5} {desc}")
    print(f"  front-end now runs at {w}x{h}; the three SetMode call sites that "
          f"pass registers are untouched (they restore the game's resolution)")
    if not apply_gamewon_layout(data, w, h):
        return False
    return apply_credits_scroll(data, w, h, credits_line_h)


# The ROLLING CREDITS (Extras -> Credits) are built at 0x004C1DA0. Each line is
# a text object spawned just below the bottom of the screen and scrolled up:
#
#   004C1DEE  mov ebp, 0x320       ; 800 -> rect.right
#   004C1DF3  mov ebx, 0x262       ; 610 -> rect.top   (600 + 10)
#   004C1E4E  mov ecx, 0x271       ; 625 -> rect.bottom (top + 15 line height)
#   004C1E58  call 0x004C8250      ; text object, rect {0, 610, 800, 625}
#
# The text is centred inside that rect, so a right edge of 800 centred it on
# x=400 instead of 960 -- that is the "credits not centred" symptom. Lines die
# when y reaches the float 0.0 at 0x004F3350, so nothing else depends on 600.
# Line height (15/30) is NOT scaled: the font does not scale either.
CREDITS_SITES = [
    (0x0C1DEF, 800, "w", "credits line rect.right  (mov ebp, imm32)"),
    (0x0C1DF4, 610, "y", "credits line spawn y     (mov ebx, imm32)"),
    (0x0C1E4F, 625, "y", "credits line rect.bottom (mov ecx, imm32)"),
]


CREDITS_LINE_H = 15                 # shipped rect height, and the normal pitch


def apply_credits_scroll(data, w, h, line_h=None):
    line_h = CREDITS_LINE_H if line_h is None else line_h
    for off, want, _, desc in CREDITS_SITES:
        cur = struct.unpack_from("<I", data, off)[0]
        if cur != want:
            print(f"  MISMATCH 0x{off:06X}: expected {want}, found {cur} ({desc})")
            return False
    new = {800: w, 610: h + 10, 625: h + 10 + line_h}
    for off, want, _, desc in CREDITS_SITES:
        struct.pack_into("<I", data, off, new[want])
        print(f"  0x{off:06X}  {want:>4} -> {new[want]:<5} {desc}")
    return True


# --------------------------------------------------------------------------
# Credits font  (--credits-font REG,BOLD,LINEH)
#
# The rolling credits are drawn by the exe, not by MainMenu.pis, so the front
# end's bigger fonts do not reach them. Each line is spawned by 0x004C1DA0 from
# a static table of 205 x 20-byte entries at VA 0x00580170:
#
#     [+0]  font index      0 on 200 entries, 2 on the 5 headings
#     [+4]  entry number    the %d in "CREDIT_ENTRY_%d"
#     [+8]  colour          0 or 0x00FF0000
#     [+0xC] spacing flag   1 -> leave a blank line after this entry
#     [+0x10] flag
#
# `[+0]` is passed as argument 6 of the text-object ctor 0x004C8250, and that
# argument lands at `[obj+0x4C]` -- which is exactly what the draw at
# 0x004C8403 uses to index the font table. Confirmed against the Text() keyword
# handler at 0x004ABF57, which pushes the script's Font argument in the same
# slot.
#
# Two more things have to move with the font or the result is clipped text:
#
#   * the line RECT is only `line_h` px tall (spawn y = h+10, bottom = h+25 as
#     shipped), and the glyph loop clips to it
#   * the line PITCH is two hardcoded immediates -- 15px normally, 30px after
#     an entry whose spacing flag is set
CREDITS_TABLE = 0x180170            # file offset of VA 0x00580170
CREDITS_ROWS = 205
CREDITS_STRIDE = 20
CREDITS_PITCH_SITES = [
    (0x0C1E9B, 15, 1, "line pitch, normal entry"),
    (0x0C1E8E, 30, 2, "line pitch, after a spaced entry"),
]


def apply_credits_font(data, reg, bold, line_h):
    """Repoint the credits at different font-table slots and rescale spacing."""
    seen = {}
    for i in range(CREDITS_ROWS):
        off = CREDITS_TABLE + i * CREDITS_STRIDE
        seen[struct.unpack_from("<i", data, off)[0]] = \
            seen.get(struct.unpack_from("<i", data, off)[0], 0) + 1
    if set(seen) != {0, 2}:
        print(f"  MISMATCH 0x{CREDITS_TABLE:06X}: credits table font column is "
              f"{seen}, expected only 0 and 2")
        return False

    remap = {0: reg, 2: bold}
    for i in range(CREDITS_ROWS):
        off = CREDITS_TABLE + i * CREDITS_STRIDE
        cur = struct.unpack_from("<i", data, off)[0]
        struct.pack_into("<i", data, off, remap[cur])
    print(f"  0x{CREDITS_TABLE:06X}  {CREDITS_ROWS} table entries: "
          f"font 0 -> {reg} ({seen[0]}x), font 2 -> {bold} ({seen[2]}x)")

    for off, want, mult, desc in CREDITS_PITCH_SITES:
        cur = struct.unpack_from("<I", data, off)[0]
        if cur != want:
            print(f"  MISMATCH 0x{off:06X}: expected {want}, found {cur} ({desc})")
            return False
    for off, want, mult, desc in CREDITS_PITCH_SITES:
        val = line_h * mult
        struct.pack_into("<I", data, off, val)
        print(f"  0x{off:06X}  {want:>4} -> {val:<5} {desc}")
    return True


# The GAMEWON / completion screens are a DIFFERENT thing that also uses the
# CREDIT_ENTRY_%d keys -- an easy pair to confuse, and this file did once. That
# builder is at 0x004E87A0, shows dialog "GameWon%d", and walks a static table
# of columns that positions text in the white photo-frame boxes:
#
#   eax = [this+0x8C]                 ; page index
#   eax = eax*3 << 4                  ; 3 columns x 16 bytes per page
#   eax += 0x00586BF8                 ; <- the table
#   per column: [+0]=entry list index (-1 ends), [+4]=x, [+8]=y, [+0xC]=width
#
# The x/y/width are plain 800x600 pixels, which is why the credits bunched into
# the top-left once the front-end became 1920x1080. Text does not scale, so the
# width is scaled too: it is only the wrap width, and keeping it at 800x600
# values would leave the columns as narrow ribbons on a wide screen.
GAMEWON_TABLE = 0x186BF8            # file offset of VA 0x00586BF8
GAMEWON_PAGES = 9
GAMEWON_COLS = 3
# (x, y, width) exactly as shipped -- verified before anything is written
GAMEWON_ORIG = [
    (48, 436, 187), (619, 71, 144), (574, 432, 168),
    (27, 156, 162), (306, 484, 152), (32, 331, 276),
    (28, 167, 159), (196, 438, 146), (49, 296, 155),
    (336, 493, 207), (542, 324, 223), (572, 61, 182),
    (42, 60, 209), (233, 58, 190), (408, 86, 191),
    (59, 331, 342), (415, 357, 320), None,
    (77, 36, 302), (424, 345, 301), (199, 290, 239),
    (70, 322, 336), (431, 47, 307), None,
    (439, 58, 326), (173, 45, 250), (535, 497, 222),
]


def apply_gamewon_layout(data, w, h):
    sx, sy = w / 800.0, h / 600.0
    for k, orig in enumerate(GAMEWON_ORIG):
        if orig is None:
            continue                      # -1 terminator slot, leave it alone
        off = GAMEWON_TABLE + k * 16
        idx, x, y, cw = struct.unpack_from("<4i", data, off)
        if (x, y, cw) != orig:
            print(f"  MISMATCH gamewon slot {k} at 0x{off:06X}: "
                  f"expected {orig}, found {(x, y, cw)}")
            return False
        if idx < 0:
            print(f"  MISMATCH gamewon slot {k}: unexpected terminator")
            return False
    changed = 0
    for k, orig in enumerate(GAMEWON_ORIG):
        if orig is None:
            continue
        off = GAMEWON_TABLE + k * 16
        nx, ny, ncw = round(orig[0]*sx), round(orig[1]*sy), round(orig[2]*sx)
        if nx + ncw > w:
            ncw = w - nx
        struct.pack_into("<i", data, off + 4, nx)
        struct.pack_into("<i", data, off + 8, ny)
        struct.pack_into("<i", data, off + 12, ncw)
        changed += 1
    print(f"  0x{GAMEWON_TABLE:06X}  GameWon text layout table: {changed} columns "
          f"rescaled from 800x600 to {w}x{h} (x,width x{sx:g}; y x{sy:g})")
    return True


def apply_zoom_fix(data, max_width, wide=False):
    """Replace ZoomOut with a jmp into a cave-resident, map-aware version."""
    cur = bytes(data[ZOOM_FUNC_OFF:ZOOM_FUNC_OFF + len(ZOOM_FUNC_ORIG)])
    if cur != ZOOM_FUNC_ORIG:
        print(f"  MISMATCH 0x{ZOOM_FUNC_OFF:06X}: ZoomOut does not start "
              f"with {ZOOM_FUNC_ORIG.hex()} (found {cur.hex()})")
        return False

    tail = text_tail_padding(data)
    if tail is None:
        print("  no .text tail padding found; cannot place the zoom body")
        return False
    cave_off, cave_va, cave_len = tail
    body_off = cave_off + ZOOM_CAVE_SLOT
    body_va = cave_va + ZOOM_CAVE_SLOT
    body = build_zoom_out_body(body_va, max_width, wide)
    if ZOOM_CAVE_SLOT + len(body) > cave_len:
        print(f"  zoom body needs {len(body)} bytes at cave+{ZOOM_CAVE_SLOT}, "
              f"cave is {cave_len}")
        return False
    if any(data[body_off:body_off + len(body)]):
        print(f"  MISMATCH 0x{body_off:06X}: cave slot is not all zeros")
        return False

    rel = body_va - (ZOOM_FUNC_VA + 5)
    data[ZOOM_FUNC_OFF:ZOOM_FUNC_OFF + ZOOM_FUNC_LEN] = (
        b"\xe9" + struct.pack("<i", rel) + b"\x90" * (ZOOM_FUNC_LEN - 5))
    data[body_off:body_off + len(body)] = body
    print(f"  0x{ZOOM_FUNC_OFF:06X}  ZoomOut -> jmp 0x{body_va:08X} "
          f"(remaining {ZOOM_FUNC_LEN - 5} bytes nopped)")
    print(f"  0x{body_off:06X}  {len(body)} bytes of ZoomOut body in .text "
          f"tail padding (VA 0x{body_va:08X})")
    if wide:
        print("  level 2 allowed only when 2*viewH <= mapH-64, read live from "
              "the world object (any width: --wide-zoom fills the sides)")
    else:
        print("  level 2 allowed only when 2*viewW <= mapW-128 and "
              "2*viewH <= mapH-64, read live from the world object")
    if max_width is not None:
        print(f"  plus an explicit cap: viewport width <= {max_width}")
    return True


def apply_camera_fix(data):
    # Re-derive the cave from the section headers rather than trusting the
    # constants -- and require it to be the .text tail padding, which is past
    # all emitted code. A zero run *inside* code can be a jump table.
    tail = text_tail_padding(data)
    if tail is None:
        print("  no .text tail padding found; cannot place camera stubs")
        return False
    cave_off, cave_va, cave_len = tail
    if (cave_off, cave_va) != (CAMERA_CAVE_OFF, CAMERA_CAVE_VA):
        print(f"  NOTE: cave moved to 0x{cave_off:06X} / VA 0x{cave_va:08X} "
              f"({cave_len} bytes) per section headers")

    stubs, cave = [], bytearray()
    for _, _, reg, minimum, _ in CAMERA_SITES:
        stubs.append(cave_va + len(cave))
        cave += build_camera_stub(reg, minimum)
    if len(cave) > cave_len:
        print(f"  camera stubs need {len(cave)} bytes, cave is {cave_len}")
        return False

    # The slice we are about to write must still be untouched zeros. Only our
    # own slice -- --zoom-fix parks its body at cave+ZOOM_CAVE_SLOT and may
    # already have run.
    if len(cave) > ZOOM_CAVE_SLOT:
        print(f"  camera stubs are {len(cave)} bytes but the zoom body starts "
              f"at cave+{ZOOM_CAVE_SLOT}")
        return False
    if any(data[cave_off:cave_off + len(cave)]):
        print(f"  MISMATCH 0x{cave_off:06X}: camera stub slice is not all zeros")
        return False

    for (off, orig, reg, minimum, desc), stub_va in zip(CAMERA_SITES, stubs):
        cur = bytes(data[off:off + len(orig)])
        if cur != orig:
            print(f"  MISMATCH 0x{off:06X}: found {cur.hex()}, expected {orig.hex()}")
            return False
        site_va = 0x400000 + off
        rel = stub_va - (site_va + 5)
        data[off:off + 8] = b"\xe8" + struct.pack("<i", rel) + b"\x90\x90\x90"
        print(f"  0x{off:06X}  call 0x{stub_va:08X}   clamp {desc} to >= {minimum}")

    data[cave_off:cave_off + len(cave)] = cave
    print(f"  0x{cave_off:06X}  {len(cave)} bytes of stubs in .text tail padding "
          f"(VA 0x{cave_va:08X})")
    return True


# --------------------------------------------------------------------------
# Loading progress bar  (--loading-bar WxH)
#
# Found by disassembly after the coordinates were shown NOT to exist as
# constants: there is no (49,549,749,572) rect anywhere in the image. The rect
# is assembled from three separate immediates plus a float, in a routine that
# writes the back buffer pixel by pixel rather than going through FillRect --
# which is why reading FillRect's 26 callers never turned it up.
#
#   DrawProgressBar   0x0040C2B0   this = [0x005A88B0], arg = float progress
#     wrapper         0x00419A10   thiscall shim, 4 callers in the load path
#     direct caller   0x00419C7B   the tile loop, every 8th tile
#
#     n = (int)(progress * 697.0)                 ; float at 0x004F333C
#     for (x = 0; x < n; x++)                     ; colour is re-accumulated
#         for (y = 0; y < 20; y++)                ; per column -> a gradient
#             pixels[(y + 551) * screenW + x + 51] = colour
#     present()
#
# Two identical copies of that loop exist, one packing RGB565 and one RGB555,
# selected on [this+0x44]. Every site below therefore appears twice.
#
#   551  `lea eax, [edi + 0x227]`             0x0040C34F / 0x0040C3DB
#    20  `cmp edi, 0x14`                      0x0040C35C / 0x0040C3E8
#    51  disp32 0xCC (== 51*4) in the store   0x0040C35F / 0x0040C3EB
#   697  float                                0x004F333C, one xref
#
# The row stride `[ebx+4]` is the LIVE screen width, so the bar tracks the
# resolution horizontally but its position is authored for 800x600 -- at 1080p
# it lands centre-left, mid-screen.
#
# The buffer is exactly screenW * screenH dwords (allocated at 0x0040BC3C as
# `imul [this+4], [this+8]; shl 2`), with width at [this+4] and height at
# [this+8]. That matters: a hardcoded y of 1000 would be a heap overwrite at
# 1280x720, which is a selectable mode. So the new origin is DERIVED and
# clamped at runtime rather than baked in:
#
#     y0 = min(H - 80, authored_y)      80 == bar height 23 + 57px bottom gap
#     x0 = min(W - 700, authored_x)     both floored at 0
#
# At the authored resolution the min picks the authored value exactly, so the
# bar sits where the painted frame in loading_1/loading_2.tga is. The front-end
# art is blitted 1:1 from (0,0), so a LARGER screen must keep the authored
# position (the art does not move) -- which is what `min` does. Only a screen
# too small to hold the bar there slides it back in, where the art is cropped
# off-screen anyway and there is nothing to stay aligned with.
#
# The address arithmetic (`lea` + `imul` + `add`, 12 contiguous bytes) is
# replaced by a `call rel32` into a cave stub that returns the whole pixel
# index, so the store's disp32 becomes 0. Branch A computes into eax with ecx
# spare, branch B into ecx with eax spare; both are dead on entry (the
# preceding `or esi, eax` ends the colour packing, and the y-loop back-edge
# targets the `mov edx, [esp+0x18]` ahead of the replaced range).
# Geometry comes from the remastered art, not from a preference: the 1672x941
# source in modding/screens_1080p_final already has a bottom-centre trough
# painted into it, which a previous pass discarded in favour of a frame around
# the misplaced 800x600 bar. Scaled to 1920x1080 that trough is ~1223x37 at
# ~(350,967), so the bar is sized to sit inside it with a 3px margin and
# loading_frame.py repaints the frame to match. See docs/reference/front-end.md 4c: align to
# features in the art, never to a remembered number.
LOADBAR_BAR_W = 1220
LOADBAR_BAR_H = 30
LOADBAR_BOTTOM_GAP = 78             # clear pixels below the bar
LOADBAR_CAVE_SLOT = 256             # camera stubs use 0..153, zoom body 160..250

LOADBAR_WIDTH_FLOAT_OFF = 0x0F333C  # 697.0f, single xref at 0x0040C2B8

# (addr_off, addr_orig, rows_off, rows_orig, store_off, store_orig,
#  result_reg, scratch_reg, description)
LOADBAR_SITES = [
    (0x00C34F, bytes.fromhex("8d87270200000faf430403c2"),
     0x00C35C, bytes.fromhex("83ff14"),
     0x00C35F, bytes.fromhex("89b485cc000000"),
     "eax", "ecx", "RGB565 branch"),
    (0x00C3DB, bytes.fromhex("8d8f270200000faf4b0403ca"),
     0x00C3E8, bytes.fromhex("83ff14"),
     0x00C3EB, bytes.fromhex("89b48dcc000000"),
     "ecx", "eax", "RGB555 branch"),
]

LOADBAR_ADDR_LEN = 12               # bytes replaced by call rel32 + nops

# imm32 forms; eax has short encodings, ecx does not.
_LB_LOAD_H = {"eax": b"\x8b\x43\x08", "ecx": b"\x8b\x4b\x08"}   # mov r, [ebx+8]
_LB_LOAD_W = {"eax": b"\x8b\x43\x04", "ecx": b"\x8b\x4b\x04"}   # mov r, [ebx+4]
_LB_SUB = {"eax": b"\x2d", "ecx": b"\x81\xe9"}                  # sub r, imm32
_LB_CMP = {"eax": b"\x3d", "ecx": b"\x81\xf9"}                  # cmp r, imm32
_LB_MOV = {"eax": b"\xb8", "ecx": b"\xb9"}                      # mov r, imm32
_LB_TEST = {"eax": b"\x85\xc0", "ecx": b"\x85\xc9"}             # test r, r
_LB_XOR = {"eax": b"\x33\xc0", "ecx": b"\x33\xc9"}              # xor r, r
_LB_ADD_EDI = {"eax": b"\x03\xc7", "ecx": b"\x03\xcf"}          # add r, edi
_LB_IMUL_W = {"eax": b"\x0f\xaf\x43\x04", "ecx": b"\x0f\xaf\x4b\x04"}
_LB_ADD_EDX = {"eax": b"\x03\xc2", "ecx": b"\x03\xca"}          # add r, edx
_LB_ADD = {("eax", "ecx"): b"\x03\xc1", ("ecx", "eax"): b"\x03\xc8"}


def build_loadbar_stub(res, scr, x0, y0):
    """Return the pixel index for (row edi, column edx) of the progress bar.

        r = min([ebx+8] - 80, y0)   floored at 0      ; bar top, clamped
        r = (r + edi) * [ebx+4] + edx
        s = min([ebx+4] - 700, x0)  floored at 0      ; bar left, clamped
        return r + s

    ebx is the display object, so [ebx+4]/[ebx+8] are the live screen width and
    height and the buffer is exactly their product in dwords. Clobbers only
    `res` and `scr`; leaves flags to the `inc edi` that follows the call site.
    """
    gap = LOADBAR_BAR_H + LOADBAR_BOTTOM_GAP

    def clamp(reg, sub, cap):
        """reg = min(<screen field already in reg> - sub, cap), floored at 0."""
        return (_LB_SUB[reg] + struct.pack("<I", sub) +
                _LB_CMP[reg] + struct.pack("<I", cap) +
                b"\x7e" + bytes([len(_LB_MOV[reg]) + 4]) +      # jle over the mov
                _LB_MOV[reg] + struct.pack("<I", cap) +
                _LB_TEST[reg] +
                b"\x79" + bytes([len(_LB_XOR[reg])]) +          # jns over the xor
                _LB_XOR[reg])

    b = bytearray()
    b += _LB_LOAD_H[res]
    b += clamp(res, gap, y0)
    b += _LB_ADD_EDI[res]
    b += _LB_IMUL_W[res]
    b += _LB_ADD_EDX[res]
    b += _LB_LOAD_W[scr]
    b += clamp(scr, LOADBAR_BAR_W, x0)
    b += _LB_ADD[(res, scr)]
    b += b"\xc3"
    return bytes(b)


def apply_loading_bar(data, w, h):
    """Move the load bar to bottom-centre of a w x h screen and widen it."""
    x0 = (w - LOADBAR_BAR_W) // 2
    y0 = h - LOADBAR_BOTTOM_GAP - LOADBAR_BAR_H
    if x0 < 0 or y0 < 0:
        print(f"  {w}x{h} is too small for a "
              f"{LOADBAR_BAR_W}x{LOADBAR_BAR_H} bar")
        return False

    tail = text_tail_padding(data)
    if tail is None:
        print("  no .text tail padding found; cannot place the bar stubs")
        return False
    cave_off, cave_va, cave_len = tail

    stubs, cave = [], bytearray()
    for *_, res, scr, _ in LOADBAR_SITES:
        stubs.append(cave_va + LOADBAR_CAVE_SLOT + len(cave))
        cave += build_loadbar_stub(res, scr, x0, y0)
    if LOADBAR_CAVE_SLOT + len(cave) > cave_len:
        print(f"  bar stubs need {len(cave)} bytes at cave+"
              f"{LOADBAR_CAVE_SLOT}, cave is {cave_len}")
        return False
    slot_off = cave_off + LOADBAR_CAVE_SLOT
    if any(data[slot_off:slot_off + len(cave)]):
        print(f"  MISMATCH 0x{slot_off:06X}: bar stub slice is not all zeros")
        return False

    # Verify every site before writing any of them.
    got = bytes(data[LOADBAR_WIDTH_FLOAT_OFF:LOADBAR_WIDTH_FLOAT_OFF + 4])
    want = struct.pack("<f", 697.0)
    if got != want:
        print(f"  MISMATCH 0x{LOADBAR_WIDTH_FLOAT_OFF:06X}: found {got.hex()}, "
              f"expected {want.hex()} (697.0f, the bar width)")
        return False
    for aoff, aorig, roff, rorig, soff, sorig, _, _, desc in LOADBAR_SITES:
        for off, orig, what in ((aoff, aorig, "address arithmetic"),
                                (roff, rorig, "row count"),
                                (soff, sorig, "pixel store")):
            cur = bytes(data[off:off + len(orig)])
            if cur != orig:
                print(f"  MISMATCH 0x{off:06X}: found {cur.hex()}, expected "
                      f"{orig.hex()} ({desc}, {what})")
                return False

    struct.pack_into("<f", data, LOADBAR_WIDTH_FLOAT_OFF, float(LOADBAR_BAR_W))
    print(f"  0x{LOADBAR_WIDTH_FLOAT_OFF:06X}  697.0 -> {LOADBAR_BAR_W}.0    "
          f"bar width in pixels at 100%")

    for (aoff, _, roff, _, soff, _, res, scr, desc), stub_va in zip(
            LOADBAR_SITES, stubs):
        rel = stub_va - (0x400000 + aoff + 5)
        data[aoff:aoff + LOADBAR_ADDR_LEN] = (
            b"\xe8" + struct.pack("<i", rel)
            + b"\x90" * (LOADBAR_ADDR_LEN - 5))
        data[roff + 2] = LOADBAR_BAR_H
        struct.pack_into("<I", data, soff + 3, 0)
        print(f"  0x{aoff:06X}  call 0x{stub_va:08X}   {desc}: pixel index "
              f"via {res} (scratch {scr})")
        print(f"  0x{roff:06X}  20 -> {LOADBAR_BAR_H}      bar height in rows")
        print(f"  0x{soff:06X}  disp 0xCC -> 0   x offset now folded into "
              f"the index")

    data[slot_off:slot_off + len(cave)] = cave
    print(f"  0x{slot_off:06X}  {len(cave)} bytes of stubs in .text tail "
          f"padding (VA 0x{cave_va + LOADBAR_CAVE_SLOT:08X})")
    print(f"  bar {LOADBAR_BAR_W}x{LOADBAR_BAR_H} at ({x0},{y0})-"
          f"({x0 + LOADBAR_BAR_W},{y0 + LOADBAR_BAR_H}) on {w}x{h}, "
          f"{LOADBAR_BOTTOM_GAP}px clear of the bottom")
    print("  smaller screens slide it back in at runtime; larger ones keep "
          "this position so it stays inside the painted frame in the art")
    return True


# --------------------------------------------------------------------------
# Loading screen variety  (--loading-screens N)
#
# The game ships two loading screens and picks one at random. There are THREE
# independent `rand() % 2` sites, all with the same MSVC signed-modulo idiom:
#
#   0x004A1BB0  the `StartNewGame` script handler (name table 0x0057DAF0)
#   0x004E9010  a second entry point, vtable slot 0x004F4E34
#       both:   picks the DIALOG -- pushes "LoadingScreen1" (0x0057E244) or
#               "LoadingScreen2" (0x0057E234) into OpenDialogByName 0x004B1320
#   0x004E9997  picks the FILENAME for
#               sprintf("data/screens/loading_%d.tga") -> ShowScreen 0x004E3C00
#
# The dialog is the one that actually stays on screen: its `TGA()` child draws
# through 0x004C8710 every frame, the same path every other front-end backdrop
# uses. ShowScreen's copy is a pre-dialog flash. Both are patched anyway so the
# two can never disagree about which screen is showing.
#
# `rand()` returns 0..32767, so it is always non-negative and `cdq` + `idiv`
# is safe -- N does NOT have to be a power of two. (Widening the existing
# `and eax, 0x80000001` mask would have been one byte but only works for 2, 4,
# 8, 16.)
#
# eax, ecx and edx are all dead at each site: the original clobbers eax, and
# every site continues with `mov ecx, <literal>`.
LOADSCREEN_RAND = bytes.fromhex("ff15f4304f00")          # call [rand]
LOADSCREEN_MOD2 = bytes.fromhex("2501000080" "7905" "48" "83c8fe" "40")

# Dialog sites: 36 bytes from the rand call through the second name push.
LOADSCREEN_DLG_ORIG = (
    LOADSCREEN_RAND + LOADSCREEN_MOD2
    + bytes.fromhex("6a00" "6a00" "7407")
    + b"\x68" + struct.pack("<I", 0x0057E244)            # "LoadingScreen1"
    + bytes.fromhex("eb05")
    + b"\x68" + struct.pack("<I", 0x0057E234))           # "LoadingScreen2"
LOADSCREEN_DLG_LEN = 36

# Filename site: the modulo plus the extra `inc eax` that makes it 1-based. This
# one starts AFTER its `call [rand]` (0x004E9997), at 0x004E999D.
LOADSCREEN_TGA_ORIG = LOADSCREEN_MOD2 + b"\x40"
LOADSCREEN_TGA_LEN = len(LOADSCREEN_TGA_ORIG)           # 13

LOADSCREEN_DLG_SITES = [
    (0x0A1BB0, "StartNewGame handler"),
    (0x0E9010, "loading-screen entry (vtable 0x004F4E34)"),
]
LOADSCREEN_TGA_SITE = 0x0E999D

LOADSCREEN_NAME_VA = {1: 0x0057E244, 2: 0x0057E234}      # already in the image
LOADSCREEN_CAVE_SLOT = 400          # bar stubs end at cave+386
LOADSCREEN_MAX = 32                 # sanity bound, not an engine limit


def build_loadscreen_table(n, cave_va):
    """Name-pointer table for LoadingScreen1..n, plus any new name strings.

    Entry i is LoadingScreen(i+1), so the table index lines up with the `%d`
    the filename site produces. Screens 1 and 2 reuse the strings already in
    the image; 3.. get theirs appended after the table.
    """
    table = bytearray()
    strings = bytearray()
    strings_va = cave_va + n * 4
    for i in range(1, n + 1):
        if i in LOADSCREEN_NAME_VA:
            table += struct.pack("<I", LOADSCREEN_NAME_VA[i])
        else:
            table += struct.pack("<I", strings_va + len(strings))
            strings += f"LoadingScreen{i}".encode("ascii") + b"\0"
    return bytes(table), bytes(strings)


def apply_loading_screens(data, n):
    if not 2 <= n <= LOADSCREEN_MAX:
        print(f"  --loading-screens wants 2..{LOADSCREEN_MAX}, got {n}")
        return False

    tail = text_tail_padding(data)
    if tail is None:
        print("  no .text tail padding found; cannot place the name table")
        return False
    cave_off, cave_va, cave_len = tail
    slot_off = cave_off + LOADSCREEN_CAVE_SLOT
    slot_va = cave_va + LOADSCREEN_CAVE_SLOT
    table, strings = build_loadscreen_table(n, slot_va)
    blob = table + strings
    if LOADSCREEN_CAVE_SLOT + len(blob) > cave_len:
        print(f"  name table needs {len(blob)} bytes at cave+"
              f"{LOADSCREEN_CAVE_SLOT}, cave is {cave_len}")
        return False
    if any(data[slot_off:slot_off + len(blob)]):
        print(f"  MISMATCH 0x{slot_off:06X}: name table slice is not all zeros")
        return False

    # Verify all three sites before writing any of them.
    for off, desc in LOADSCREEN_DLG_SITES:
        cur = bytes(data[off:off + LOADSCREEN_DLG_LEN])
        if cur != LOADSCREEN_DLG_ORIG:
            print(f"  MISMATCH 0x{off:06X}: found {cur.hex()}, expected "
                  f"{LOADSCREEN_DLG_ORIG.hex()} ({desc})")
            return False
    cur = bytes(data[LOADSCREEN_TGA_SITE:LOADSCREEN_TGA_SITE + LOADSCREEN_TGA_LEN])
    if cur != LOADSCREEN_TGA_ORIG:
        print(f"  MISMATCH 0x{LOADSCREEN_TGA_SITE:06X}: found {cur.hex()}, "
              f"expected {LOADSCREEN_TGA_ORIG.hex()} (loading_%d.tga picker)")
        return False

    #   call [rand] / cdq / mov ecx,N / idiv ecx / push 0 / push 0
    #   push dword [edx*4 + table]
    dlg = (LOADSCREEN_RAND
           + b"\x99"
           + b"\xb9" + struct.pack("<I", n)
           + b"\xf7\xf9"
           + bytes.fromhex("6a00" "6a00")
           + b"\xff\x34\x95" + struct.pack("<I", slot_va))
    dlg += b"\x90" * (LOADSCREEN_DLG_LEN - len(dlg))
    assert len(dlg) == LOADSCREEN_DLG_LEN

    #   cdq / mov ecx,N / idiv ecx / lea eax,[edx+1]
    tga = (b"\x99"
           + b"\xb9" + struct.pack("<I", n)
           + b"\xf7\xf9"
           + bytes.fromhex("8d4201"))
    tga += b"\x90" * (LOADSCREEN_TGA_LEN - len(tga))
    assert len(tga) == LOADSCREEN_TGA_LEN

    for off, desc in LOADSCREEN_DLG_SITES:
        data[off:off + LOADSCREEN_DLG_LEN] = dlg
        print(f"  0x{off:06X}  rand()%2 -> rand()%{n}, dialog name from the "
              f"table at 0x{slot_va:08X}   {desc}")
    data[LOADSCREEN_TGA_SITE:LOADSCREEN_TGA_SITE + LOADSCREEN_TGA_LEN] = tga
    print(f"  0x{LOADSCREEN_TGA_SITE:06X}  rand()%2+1 -> rand()%{n}+1   "
          f"data/screens/loading_%d.tga")

    data[slot_off:slot_off + len(blob)] = blob
    print(f"  0x{slot_off:06X}  {len(table)}-byte name table + "
          f"{len(strings)} bytes of new names in .text tail padding "
          f"(VA 0x{slot_va:08X})")
    print(f"  the pool is now LoadingScreen1..{n} / loading_1..{n}.tga -- "
          f"BOTH must exist or the game opens a missing dialog")
    return True


# --------------------------------------------------------------------------
# Photo mode crash  (--photo-mode)
#
# The in-game camera's per-frame overlay, 0x004A6870 (slot +0x14 of the vtable
# at 0x004F44E0), draws the camera-body frame as four detailed CORNER sprites
# plus four plain filler strips that bridge the gaps between them. The corners
# are unconditional; the fillers come from one of three sprite SETS, chosen by
# a hardcoded switch on the screen WIDTH:
#
#     cmp ebp, 0x400 (1024)   jg -> 0x4A6A9F      je -> _b_ set
#     cmp ebp, 0x280 ( 640)   je -> 0x4A6BE0      (corners tile 640x480 exactly,
#                                                  so that path needs no filler)
#     cmp ebp, 0x320 ( 800)   jne -> 0x4A6AF7  <-- unhandled
#     0x4A6A9F: cmp ebp, 0x500 (1280)
#                             jne -> 0x4A6AF7  <-- unhandled
#
# 0x4A6AF7 does NOT bail out. It skips all five AcquireSprite calls and falls
# straight into the draw sequence, so the five sprite-handle locals are still
# uninitialised stack garbage. The first draw, 0x004A6B0F, passes one of them
# as `this` to the sprite blitter 0x00412C30, which dereferences it at
#
#     0x00412C4A   mov edi, [edi + eax]        <- fault offset 0x12C4A
#     0x00412C4F   mov bx,  word [edi + 0xe]   <- fault offset 0x12C4F
#
# and those are exactly the two offsets Windows logged for this crash. Which of
# the two faults first depends on what the garbage happens to be, which is why
# both appear.
#
# The fix is to delete the two branches to 0x4A6AF7, so an unhandled width
# falls into a real sprite set instead (_a_ below 1024, _c_ above it). Verified
# on the pristine image: nothing else in .text branches to 0x4A6AF7, so the
# uninitialised path becomes unreachable; no branch lands inside either patched
# range and no absolute pointer points into them.
#
# Oversized fillers are safe at every resolution because 0x00412C30 clip-tests
# every sprite against the display clip rect (0x0040CB10) before blitting.
#
# Geometry, derived from the three shipped sets and confirmed against all of
# them -- corners are 470+170 wide and 242+238 tall:
#
#     top / bottom filler width  = screenW - 640     160 / 384 / 640
#     left / right filler height = screenH - 480     120 / 288 / 480
#
# make_camera_frame.py builds a set at those dimensions for a given resolution.

PHOTO_SITES = [
    (0x0A69F6, bytes.fromhex("0f85fb000000"),
     "jne 0x4A6AF7 when width is not 800  (below the 1024 pivot)"),
    (0x0A6AA5, bytes.fromhex("7550"),
     "jne 0x4A6AF7 when width is not 1280 (above the 1024 pivot)"),
]


def apply_photo_mode(data):
    """Delete both branches into the uninitialised filler path at 0x4A6AF7."""
    for off, orig, desc in PHOTO_SITES:
        cur = bytes(data[off:off + len(orig)])
        if cur != orig:
            print(f"  MISMATCH 0x{off:06X}: found {cur.hex()}, "
                  f"expected {orig.hex()}  ({desc})")
            return False
    for off, orig, desc in PHOTO_SITES:
        data[off:off + len(orig)] = b"\x90" * len(orig)
        print(f"  0x{off:06X}  {len(orig)} bytes nopped   {desc}")
    print("  unhandled widths now use the _a_ set below 1024 and the _c_ set "
          "above it, instead of uninitialised sprite handles")
    print("  the frame only FITS the screen if the _c_ strips were resized -- "
          "run make_camera_frame.py")
    return True


# --------------------------------------------------------------------------
# --controls: WASD camera, Q/E zoom, 1/2/3 game speed, scenery moved to V
# --------------------------------------------------------------------------
#
# Input is DirectInput8. Input::PollKeyboard (0x004EABC0) does one
# GetDeviceState(256, buf) and folds it into a per-key state BYTE at
#
#     [input + 0x1D + scancode]     0 = up, 1 = pressed this frame, 2 = held
#
# read back through exactly two accessors, IsKeyHeld (0x004EAAD0, state == 2)
# and IsKeyPressed (0x004EAAE0, state == 1).
#
# There is no keymap table anywhere. Every binding in the game is a literal
# `push <DIK>` immediate at one of 38 call sites, so a binding costs one or
# five bytes. The complete in-game map, all of it:
#
#     Hotkeys 0x0043F4A0   P pause, F5/F4/F2 load/save/options, M mp3,
#                          B build, S scenery, PgUp/PgDn zoom, +/- speed
#     Scroll  0x0043D540   arrow keys, via IsKeyHeld
#     elsewhere            Esc, Space, Shift, Ctrl, Alt, two Shift+Alt debug
#                          combos
#
# W A D Q E V 1 2 3 are all unused. S is the single collision, and it moves to
# V here -- one byte.
#
# THE CAMERA AND ZOOM KEYS ARE NOT REBOUND. Instead the state array is
# aliased: PollKeyboard is wrapped, and after it runs
#
#     state[Up] = max(state[Up], state[W])        and five more
#
# so WASD/QE and the arrows/PgUp/PgDn are the same key as far as every reader
# is concerned. That keeps the old bindings working, inherits the
# pressed/held edge semantics for free, and touches no game logic at all.
#
# The speed keys cannot be aliased -- 1/2/3 set an absolute speed and nothing
# existing does that -- so the one `call Hotkeys` in the game update is
# retargeted to a stub that calls it and then adds three
# IsKeyPressed -> SetGameSpeed(0/1/2) blocks. SetGameSpeed is 0x0043F480,
# thiscall on [0x5BABA8], and it is what the toolbar's
# RadioGroup(GAME_GAME_SPEED) goes through, so the radio buttons follow.
# Retargeting a call displaces no code.
#
# AND ONE PRE-EXISTING BUG, fixed here because binding zoom to E makes it easy
# to hit. The keyboard zoom at 0x0043F578 / 0x0043F5AD is an INLINED COPY of
# ZoomIn/ZoomOut: it writes [game+0x6F8] directly and never goes through the
# ZoomOut at 0x004A1F30 that --zoom-fix replaces. So PgDn reached zoom level 2
# at any resolution, bypassing the map-fit gate entirely. Both blocks become a
# call to the real handler, which is both smaller and gated.

DIK = {
    "1": 0x02, "2": 0x03, "3": 0x04,
    "Q": 0x10, "W": 0x11, "E": 0x12, "P": 0x19,
    "A": 0x1E, "S": 0x1F, "D": 0x20,
    "Grave": 0x29,          # the physical key LEFT OF 1 -- see below
    "V": 0x2F,
    "PgUp": 0xC9, "Up": 0xC8, "Left": 0xCB, "Right": 0xCD, "Down": 0xD0,
    "PgDn": 0xD1,
}

# DIK values are set-1 scancodes, i.e. PHYSICAL key positions -- DirectInput
# never sees the layout. So "Grave" is the key left of 1 on every standard
# layout regardless of what is printed on it: ~ on US ANSI, | on UK ISO,
# " on Turkish Q, ^ on German QWERTZ, 半角/全角 on Japanese JIS. There is no
# per-layout variant to cover; one binding is all of them.

KEYSTATE_BASE = 0x1D                # [input + 0x1D + dik]

IS_KEY_PRESSED_VA = 0x004EAAE0      # state == 1, thiscall(dik), ret 4
POLL_KEYBOARD_VA = 0x004EABC0       # thiscall, returns bool in al
HOTKEYS_VA = 0x0043F4A0             # thiscall, ret 0
SET_GAME_SPEED_VA = 0x0043F480      # thiscall(level), ret 4
ZOOM_IN_VA = 0x004A1F00             # the script handlers; ZoomOut is what
ZOOM_OUT_VA = 0x004A1F30            # --zoom-fix rewrites, so this inherits it

CONTROLS_CAVE_SLOT = 512            # loadscreen names end ~484, cursors at 1024

# call PollKeyboard, inside Input::Update at 0x004EAAB0 (its only caller)
CONTROLS_POLL_CALL = (0x0EAAB3, 0x004EAAB3, POLL_KEYBOARD_VA)
# call Hotkeys, inside the game update at 0x0043C880, gated on [esi+0x6F0]==0
CONTROLS_HOTKEY_CALL = (0x03C88A, 0x0043C88A, HOTKEYS_VA)

# (destination key, source key, what it gains).  max(), not OR: the states are
# 0/1/2 and an OR of 1 and 2 would be 3, which matches neither accessor.
CONTROLS_ALIASES = [
    ("Up",    "W", "scroll north"),
    ("Left",  "A", "scroll west"),
    ("Down",  "S", "scroll south"),
    ("Right", "D", "scroll east"),
    ("PgUp",  "Q", "zoom in"),
    ("PgDn",  "E", "zoom out"),
    ("P", "Grave", "pause toggle (the key left of 1, any layout)"),
]

# (dik key name, speed level 0..2)
CONTROLS_SPEED_KEYS = [("1", 0), ("2", 1), ("3", 2)]

# the S -> V move: `push 0x1F` in Hotkeys, feeding SceneryPanel (0x004AE780)
CONTROLS_SCENERY_SITE = (0x03F562, bytes.fromhex("6a1f"), "S",
                         "SceneryPanel hotkey")

# (file offset, VA, length, pristine bytes, key, handler VA, what)
CONTROLS_ZOOM_BLOCKS = [
    (0x03F578, 0x0043F578, 53, bytes.fromhex(
        "8b4e0868c9000000e85bb50a0084c07424a1b0885a008b405448740f487516"
        "c786f806000001000000eb0ac786f806000000000000"),
     "PgUp", ZOOM_IN_VA, "inlined ZoomIn -> call 0x004A1F00"),
    (0x03F5AD, 0x0043F5AD, 67, bytes.fromhex(
        "8b4e0868d1000000e826b50a0084c074328b0db0885a008b415483e8007415"
        "4875218b15a8ab5b00c782f806000002000000eb0fa1a8ab5b00c780f80600"
        "0001000000"),
     "PgDn", ZOOM_OUT_VA, "inlined ZoomOut -> call 0x004A1F30 (the gated one)"),
]


def _rel32(target_va, after_va):
    return struct.pack("<i", target_va - after_va)


def build_controls_alias_stub(va):
    """Wrap PollKeyboard and fold the alias keys into the state array.

    Called with ecx = the Input object, in place of PollKeyboard itself, so it
    must return PollKeyboard's bool in al and leave esi as it found it. Only
    ecx is touched by the fold, and the caller reloads ecx immediately after.
    """
    code = bytearray()
    code += b"\x56"                                     # push esi
    code += b"\x8b\xf1"                                 # mov  esi, ecx
    code += b"\xe8" + _rel32(POLL_KEYBOARD_VA, va + len(code) + 5)
    for dst, src, _what in CONTROLS_ALIASES:
        s = KEYSTATE_BASE + DIK[src]                    # 0x2D..0x3D, fits disp8
        dd = struct.pack("<i", KEYSTATE_BASE + DIK[dst])  # 0xE5.., needs disp32
        assert 0 <= s <= 0x7F, s
        code += b"\x8a\x4e" + bytes([s])                # mov cl, [esi+src]
        code += b"\x3a\x8e" + dd                        # cmp cl, [esi+dst]
        code += b"\x76\x06"                             # jbe over the store
        code += b"\x88\x8e" + dd                        # mov [esi+dst], cl
    code += b"\x5e"                                     # pop esi
    code += b"\xc3"                                     # ret
    return bytes(code)


def build_controls_speed_stub(va):
    """Wrap Hotkeys and add 1/2/3 -> SetGameSpeed(0/1/2).

    Called with ecx = the game object, in place of Hotkeys, so it inherits that
    call's [esi+0x6F0] == 0 gate. esi is the same object; [esi+8] is the Input
    object, which is how every existing block reaches the accessors.
    """
    code = bytearray()
    code += b"\x56"                                     # push esi
    code += b"\x8b\xf1"                                 # mov  esi, ecx
    code += b"\xe8" + _rel32(HOTKEYS_VA, va + len(code) + 5)
    for key, level in CONTROLS_SPEED_KEYS:
        code += b"\x8b\x4e\x08"                         # mov ecx, [esi+8]
        code += b"\x6a" + bytes([DIK[key]])             # push dik
        code += b"\xe8" + _rel32(IS_KEY_PRESSED_VA, va + len(code) + 5)
        code += b"\x84\xc0"                             # test al, al
        code += b"\x74\x09"                             # je over the next 9
        code += b"\x8b\xce"                             # mov ecx, esi
        code += b"\x6a" + bytes([level])                # push level
        code += b"\xe8" + _rel32(SET_GAME_SPEED_VA, va + len(code) + 5)
    code += b"\x5e"                                     # pop esi
    code += b"\xc3"                                     # ret
    return bytes(code)


def build_controls_zoom_block(va, key, handler_va, length):
    """One key -> one gated zoom handler, padded out to the block it replaces."""
    code = bytearray()
    code += b"\x8b\x4e\x08"                             # mov ecx, [esi+8]
    code += b"\x68" + struct.pack("<I", DIK[key])       # push dik (imm32: >0x7F)
    code += b"\xe8" + _rel32(IS_KEY_PRESSED_VA, va + len(code) + 5)
    code += b"\x84\xc0"                                 # test al, al
    code += b"\x74\x05"                                 # je over the call
    code += b"\xe8" + _rel32(handler_va, va + len(code) + 5)
    assert len(code) <= length, (len(code), length)
    return bytes(code) + b"\x90" * (length - len(code))


def apply_controls(data):
    tail = text_tail_padding(data)
    if tail is None:
        print("  no .text tail padding found; cannot place the stubs")
        return False
    cave_off, cave_va, cave_len = tail
    slot_off = cave_off + CONTROLS_CAVE_SLOT
    slot_va = cave_va + CONTROLS_CAVE_SLOT

    alias = build_controls_alias_stub(slot_va)
    speed = build_controls_speed_stub(slot_va + len(alias))
    blob = alias + speed
    if CONTROLS_CAVE_SLOT + len(blob) > cave_len:
        print(f"  stubs need {len(blob)} bytes at cave+{CONTROLS_CAVE_SLOT}, "
              f"cave is {cave_len}")
        return False
    if any(data[slot_off:slot_off + len(blob)]):
        print(f"  MISMATCH 0x{slot_off:06X}: stub slice is not all zeros")
        return False

    # Verify every site before writing any of them.
    ok = True
    for off, va, target in (CONTROLS_POLL_CALL, CONTROLS_HOTKEY_CALL):
        want = b"\xe8" + _rel32(target, va + 5)
        cur = bytes(data[off:off + 5])
        if cur != want:
            print(f"  MISMATCH 0x{off:06X}: found {cur.hex()}, expected "
                  f"{want.hex()}  (call 0x{target:08X})")
            ok = False
    soff, sorig, _skey, sdesc = CONTROLS_SCENERY_SITE
    if bytes(data[soff:soff + len(sorig)]) != sorig:
        print(f"  MISMATCH 0x{soff:06X}: found "
              f"{bytes(data[soff:soff + len(sorig)]).hex()}, expected "
              f"{sorig.hex()}  ({sdesc})")
        ok = False
    for off, _va, length, orig, _key, _h, desc in CONTROLS_ZOOM_BLOCKS:
        assert len(orig) == length
        cur = bytes(data[off:off + length])
        if cur != orig:
            print(f"  MISMATCH 0x{off:06X}: {length}-byte block differs  ({desc})")
            ok = False
    if not ok:
        return False

    data[slot_off:slot_off + len(blob)] = blob
    print(f"  0x{slot_off:06X}  {len(alias)}-byte alias stub in .text tail "
          f"padding (VA 0x{slot_va:08X})")
    print(f"  0x{slot_off + len(alias):06X}  {len(speed)}-byte speed stub "
          f"(VA 0x{slot_va + len(alias):08X})")

    off, va, _t = CONTROLS_POLL_CALL
    data[off:off + 5] = b"\xe8" + _rel32(slot_va, va + 5)
    print(f"  0x{off:06X}  call PollKeyboard -> alias stub")
    for dst, src, what in CONTROLS_ALIASES:
        print(f"             {src:<5} aliased onto {dst:<5}  {what}")

    off, va, _t = CONTROLS_HOTKEY_CALL
    data[off:off + 5] = b"\xe8" + _rel32(slot_va + len(alias), va + 5)
    print(f"  0x{off:06X}  call Hotkeys -> speed stub")
    for key, level in CONTROLS_SPEED_KEYS:
        print(f"             {key:<5} -> SetGameSpeed({level})")

    data[soff + 1] = DIK["V"]
    print(f"  0x{soff + 1:06X}  0x{DIK['S']:02X} -> 0x{DIK['V']:02X}"
          f"       {sdesc}: S -> V")

    for off, va, length, _orig, key, handler, desc in CONTROLS_ZOOM_BLOCKS:
        data[off:off + length] = build_controls_zoom_block(va, key, handler,
                                                           length)
        print(f"  0x{off:06X}  {length} bytes   {desc}")

    print("  keyboard zoom now goes through the handler --zoom-fix rewrites, "
          "so it obeys the map-fit gate; the inlined copies bypassed it")
    return True


# --------------------------------------------------------------------------
# --cursors: load the mouse pointers from .cur FILES instead of PE resources
# --------------------------------------------------------------------------
#
# `Data/cursor.tga` is a red herring -- it feeds Cursor::DoRender (0x004095F0),
# a software path. What you actually see is a plain Win32 cursor, loaded seven
# times by Input::SetCursorShape at 0x004EB1F0:
#
#     LoadImageA(hInstance, MAKEINTRESOURCE(id), IMAGE_CURSOR, 32, 32, LR_SHARED)
#
# Those ids resolve through RT_GROUP_CURSOR to seven **1-bit monochrome 32x32**
# cursors in .rsrc -- black and white, hard edged, 32px. That is the whole of
# the "small and blocky" complaint.
#
# Rather than rebuild .rsrc (7 colour cursors would need ~30 KB against 1912
# bytes of section slack, i.e. growing the section and SizeOfImage), each site
# is switched to LR_LOADFROMFILE so the art becomes ordinary files:
#
#     LoadImageA(0, "data/cursors/<name>.cur", IMAGE_CURSOR, N, N, 0x10)
#
# The seven prologues are byte-identical apart from the id and they are exactly
# the right length -- the swap is free:
#
#     push 0x8000  push 0x20  push 0x20  push 2  push id     5+2+2+2+2 = 13
#     push 0x10    push N     push N     push 2  push ptr    2+2+2+2+5 = 13
#
# hInstance must be NULL for LR_LOADFROMFILE, so each site's `mov reg,[esi+0x10]`
# becomes `xor reg,reg` + nop. Two of the seven share the one at 0x004EB2BC.
# Nothing between there and the call reads flags.
#
# FAILURE MODE: a missing or malformed file makes LoadImageA return NULL, and
# every site already does `test eax,eax / je` and skips SetCursor -- the pointer
# just does not change. Unlike the loading screens, a missing asset is not a
# crash.

CURSOR_CAVE_SLOT = 1024         # loadscreen table+names end well below this
CURSOR_BLOCK_LEN = 13
CURSOR_BLOCK_ORIG = "68 00 80 00 00 6a 20 6a 20 6a 02 6a"   # + the id byte
CURSOR_DIR = "data/cursors/"

# file offset of the 13-byte push block -> (resource id, file stem, what it is)
CURSOR_SITES = [
    (0x0EB21C, 0x6A, "arrow",     "arrow"),
    (0x0EB232, 0x65, "hand",      "pointing hand"),
    (0x0EB242, 0x66, "bulldozer", "bulldozer"),
    (0x0EB254, 0x67, "move",      "move (4-way)"),
    (0x0EB285, 0x6B, "walk",      "walking figure"),
    (0x0EB2AF, 0x6C, "noentry",   "no entry"),
    (0x0EB2DF, 0x6F, "grab",      "grab hand"),
]

# file offset -> the original 3 bytes; each is `mov <reg>, [esi+0x10]`, the
# hInstance fetch. 0x0EB2BC is shared by the bulldozer and no-entry cases.
CURSOR_HINST_SITES = [
    (0x0EB219, bytes.fromhex("8b4610"), bytes.fromhex("33c090"), "eax, arrow"),
    (0x0EB22F, bytes.fromhex("8b4e10"), bytes.fromhex("33c990"), "ecx, hand"),
    (0x0EB251, bytes.fromhex("8b4610"), bytes.fromhex("33c090"), "eax, move"),
    (0x0EB282, bytes.fromhex("8b4e10"), bytes.fromhex("33c990"), "ecx, walk"),
    (0x0EB2BC, bytes.fromhex("8b5610"), bytes.fromhex("33d290"), "edx, shared by "
     "bulldozer and no-entry"),
    (0x0EB2DC, bytes.fromhex("8b4610"), bytes.fromhex("33c090"), "eax, grab"),
]


def apply_cursors(data, size):
    if not 16 <= size <= 127:
        print(f"  --cursors wants 16..127 (pushed as an imm8), got {size}")
        return False

    tail = text_tail_padding(data)
    if tail is None:
        print("  no .text tail padding found; cannot place the path strings")
        return False
    cave_off, cave_va, cave_len = tail
    slot_off = cave_off + CURSOR_CAVE_SLOT
    slot_va = cave_va + CURSOR_CAVE_SLOT

    blob = bytearray()
    path_va = {}
    for _off, _rid, stem, _what in CURSOR_SITES:
        path_va[stem] = slot_va + len(blob)
        blob += (CURSOR_DIR + stem + ".cur").encode("ascii") + b"\0"
    if CURSOR_CAVE_SLOT + len(blob) > cave_len:
        print(f"  paths need {len(blob)} bytes at cave+{CURSOR_CAVE_SLOT}, "
              f"cave is {cave_len}")
        return False
    if any(data[slot_off:slot_off + len(blob)]):
        print(f"  MISMATCH 0x{slot_off:06X}: path slice is not all zeros")
        return False

    # Verify every site before writing any of them.
    for off, rid, stem, what in CURSOR_SITES:
        orig = bytes.fromhex(CURSOR_BLOCK_ORIG.replace(" ", "")) + bytes([rid])
        cur = bytes(data[off:off + CURSOR_BLOCK_LEN])
        if cur != orig:
            print(f"  MISMATCH 0x{off:06X}: found {cur.hex()}, expected "
                  f"{orig.hex()}  (LoadImageA block, {what})")
            return False
    for off, orig, _new, what in CURSOR_HINST_SITES:
        cur = bytes(data[off:off + len(orig)])
        if cur != orig:
            print(f"  MISMATCH 0x{off:06X}: found {cur.hex()}, expected "
                  f"{orig.hex()}  (hInstance fetch, {what})")
            return False

    data[slot_off:slot_off + len(blob)] = blob
    print(f"  0x{slot_off:06X}  {len(blob)} bytes of paths in .text tail "
          f"padding (VA 0x{slot_va:08X})")

    for off, rid, stem, what in CURSOR_SITES:
        block = (b"\x6a\x10"                       # push LR_LOADFROMFILE
                 + b"\x6a" + bytes([size])         # push cy
                 + b"\x6a" + bytes([size])         # push cx
                 + b"\x6a\x02"                     # push IMAGE_CURSOR
                 + b"\x68" + struct.pack("<I", path_va[stem]))
        assert len(block) == CURSOR_BLOCK_LEN
        data[off:off + CURSOR_BLOCK_LEN] = block
        print(f"  0x{off:06X}  resource 0x{rid:02X} -> "
              f'"{CURSOR_DIR}{stem}.cur" at {size}x{size}   {what}')

    for off, _orig, new, what in CURSOR_HINST_SITES:
        data[off:off + len(new)] = new
        print(f"  0x{off:06X}  hInstance -> NULL ({what})")

    print(f"  run make_cursors.py --size {size} so the seven files exist; "
          "a missing file leaves the pointer unchanged, it does not crash")
    return True


# --------------------------------------------------------------------------
# --hud-scale: the in-game HUD script follows the resolution
# --------------------------------------------------------------------------
#
# Spec: docs/superpowers/specs/2026-12-04-hud-scale-tiers-design.md, "The getter".
#
# Every load of the in-game HUD -- entering the game, re-entering it, and the
# live reload after an Options resolution change -- asks the in-game screen's
# GetScriptName, vtable 0x004F4E78 slot +0x18 = 0x004E9CE0, and nothing calls
# it directly:
#
#     mov eax,[0x5BB02C] ; mov ecx,[eax+0x54] ; cmp dword [ecx+0x3C],5
#     mov eax,"data/script/gui/GUI.PIS" ; jne +5
#     mov eax,"data/script/gui/GUI_Polish.PIS" ; ret
#
# Its head becomes a jmp to a stub in .text's tail padding that returns one of
# six names, GUI[_Polish][15|20].PIS. [[0x5BB02C]+0x54] is the settings object:
# Settings::SetResolution 0x004E6960 writes width +0x2C / height +0x30 before
# every HUD load, +0x3C is the language, and +4 is the INI path the settings
# constructor builds (GetCurrentDirectoryA + "\" + "BeachLife.ini", 0x004E6445
# .. 0x004E651B) and the INI loader 0x004E7C40 passes as lpFileName. The stub
# passes that same pointer, so it reads the game's own BeachLife.ini by full
# path, never a relative name (which GetPrivateProfileString would look up in
# the Windows directory).
#
#   tier  = 20 at >= 2560x1440, 15 at >= 1920x1080, else 0      (hud_tier.tier_for)
#   cap   = [Video] HudScale: "1" -> 0, "1.25" -> 15, "1.75" -> 20, else 99
#           (auto); the first build's "1.5" / "2" are kept as aliases of 15 / 20
#   tier  = min(tier, cap)  -- the override can lower the tier, never raise it
#
# HudScale is NOT read by the getter. The game's two settings savers rewrite
# the whole INI ("wt", then every key the 2002 game knows), and one of them
# runs in the in-game screen's setup BEFORE the first HUD load, so by then
# the key is gone (Q1). apply_hud_ini (below) reads it once, right after the
# startup INI load, into HUD_INI_VALUE, and makes both savers write it back.
# The getter matches that stored value.
#
# Every state dword lives in .data's tail, which is PAST the section's raw
# data (VirtualSize 0x10F344 > SizeOfRawData 0x8D000): the loader
# zero-fills it and the file cannot initialise it. So the override cache uses
# 0 for "not matched yet" and holds cap + 1 once matched (1/16/21/100).
# HUD_TIER_STATE holds the tier the getter last chose (0/15/20); the sprite
# and dialog hooks read it.
#
# Space: the .text tail is shared (see CAMERA_CAVE_VA). On the shipping build
# the cave holds camera 0..233, loadbar 256..386, loadscreen 400..483,
# controls 512..720 and cursors 1024..1186. The stub and its name table take
# cave+736.., the strings cave+1192..; both slots are asserted zero first.
HUD_GETTER_VA = 0x004E9CE0
HUD_GETTER_ORIG = bytes.fromhex("a12cb05b008b485483793c05b8147f58007505b8f47e5800c3")
HUD_VTABLE_SLOT = 0x004F4E90         # in-game screen vtable 0x004F4E78, +0x18
HUD_APP_PTR = 0x005BB02C             # [app+0x54] -> the settings object
HUD_GUI_NAME_VA = 0x00587F14         # "data/script/gui/GUI.PIS"
HUD_POLISH_NAME_VA = 0x00587EF4      # "data/script/gui/GUI_Polish.PIS"
HUD_VIDEO_VA = 0x00586B7C            # "Video", the loader's own section name
GET_PROFILE_STRING_IAT = 0x004F306C  # KERNEL32!GetPrivateProfileStringA
HUD_TIER_STATE = 0x0060BFF0          # .data tail (zero-filled): 0 / 15 / 20
HUD_OVERRIDE_STATE = 0x0060BFF4      # .data tail: 0 = not matched yet, else cap + 1
HUD_INI_VALUE = 0x0060BFE0           # .data tail: [Video] HudScale as read at launch,
                                     # 8 bytes: up to 7 characters and a NUL
HUD_INI_STATE = 0x0060BFE8           # .data tail: 0 = not read yet, 1 = read, the
                                     # key absent, 2 = read, the key present
HUD_CODE_SLOT, HUD_CODE_END = 736, 1024     # cave offsets: stub + name table
HUD_STR_SLOT, HUD_STR_END = 1192, 1374      # cave offsets: the strings
HUD_INI_KEY = "HudScale"
HUD_INI_ABSENT = b"\x01"             # lpDefault: no line of an INI file can be it
HUD_INI_BUF = 8
HUD_TIERS = (15, 20)


def _cstr_at(data, va):
    off = va - 0x400000
    return bytes(data[off:data.index(b"\0", off)])


def build_hud_getter_stub(va, names):
    """The getter's replacement: returns names[tier_index + 3*polish] in eax.
    names = six VAs: GUI, GUI15, GUI20, GUI_Polish, GUI_Polish15, GUI_Polish20.
    Preserves every register but eax and ecx, as the original does (and edx
    too). The six-pointer table follows the code. The override is the
    HudScale value apply_hud_ini's load hook stored at launch."""
    def body(table_va):
        a = _Asm(va)
        a.emit("52")                                # push edx
        a.emit("56")                                # push esi
        a.emit("a1", HUD_APP_PTR)                   # mov eax,[app]
        a.emit("8b7054")                            # mov esi,[eax+0x54]  settings
        a.emit("a1", HUD_OVERRIDE_STATE)            # mov eax,[override cache]
        a.emit("85c0")                              # test eax,eax
        a.jcc8(0x75, "have")                        # jnz have: already matched
        # the 8 bytes GetPrivateProfileStringA wrote at launch (all zero, ""
        # -> auto, if the key was absent or the load hook never ran)
        a.emit("a1", HUD_INI_VALUE)                 # mov eax,[value]    buf[0..3]
        a.emit("8b15", HUD_INI_VALUE + 4)           # mov edx,[value+4]  buf[4..7]
        # An exact string match, value and terminator compared together, so
        # nothing depends on the buffer past the NUL: "1" and "2" by
        # their first word ("1",NUL), "1.5" by the first dword ("1.5",NUL),
        # "1.25" / "1.75" by the first dword and buf[4] == NUL (dl). So
        # "1.5x", "10", "1.50", "1.250" and "1.25x" are all auto.
        a.emit("8aca")                              # mov cl,dl    buf[4]
        a.emit("ba", 1)                             # mov edx,1    "1"    -> 0 + 1
        a.emit("6683f831")                          # cmp ax,"1",NUL
        a.jcc8(0x74, "store")
        a.emit("b210")                              # mov dl,16    tier 15 + 1
        a.emit("3d", 0x00352E31)                    # cmp eax,"1.5",NUL  (first build)
        a.jcc8(0x74, "store")
        a.emit("b215")                              # mov dl,21    tier 20 + 1
        a.emit("6683f832")                          # cmp ax,"2",NUL     (first build)
        a.jcc8(0x74, "store")
        a.emit("84c9")                              # test cl,cl: a 4-character
        a.jcc8(0x75, "auto")                        # value ends at buf[4]
        a.emit("b210")                              # mov dl,16
        a.emit("3d", 0x35322E31)                    # cmp eax,"1.25"
        a.jcc8(0x74, "store")
        a.emit("b215")                              # mov dl,21
        a.emit("3d", 0x35372E31)                    # cmp eax,"1.75"
        a.jcc8(0x74, "store")
        a.label("auto")
        a.emit("b264")                              # mov dl,100   else  -> 99 + 1
        a.label("store")
        a.emit("8915", HUD_OVERRIDE_STATE)          # mov [override cache],edx
        a.emit("8bc2")                              # mov eax,edx
        a.label("have")
        a.emit("48")                                # dec eax: the cap, 0/15/20/99
        a.emit("33d2")                              # xor edx,edx: size tier 0
        a.emit("817e2c", 1920)                      # cmp [esi+0x2C] (width),1920
        a.jcc8(0x7C, "sized")                       # jl
        a.emit("817e30", 1080)                      # cmp [esi+0x30] (height),1080
        a.jcc8(0x7C, "sized")
        a.emit("b20f")                              # mov dl,15
        a.emit("817e2c", 2560)
        a.jcc8(0x7C, "sized")
        a.emit("817e30", 1440)
        a.jcc8(0x7C, "sized")
        a.emit("b214")                              # mov dl,20
        a.label("sized")
        a.emit("3bc2")                              # cmp eax,edx
        a.jcc8(0x7E, "capped")                      # jle: the cap is lower
        a.emit("8bc2")                              # mov eax,edx
        a.label("capped")
        a.emit("a3", HUD_TIER_STATE)                # mov [tier],eax
        a.emit("c1e803")                            # shr eax,3: 0/15/20 -> 0/1/2
        a.emit("837e3c05")                          # cmp dword [esi+0x3C],5 (Polish)
        a.jcc8(0x75, "named")
        a.emit("83c003")                            # add eax,3
        a.label("named")
        a.emit("8b0485", table_va)                  # mov eax,[table+eax*4]
        a.emit("5e")                                # pop esi
        a.emit("5a")                                # pop edx
        a.emit("c3")                                # ret
        return a.bytes()

    n = len(body(0))                                # every instruction is fixed-size
    code = body(va + n)
    assert len(code) == n
    return code + b"".join(struct.pack("<I", p) for p in names)


def _hud_name_blob(data, cave_va):
    """The getter's strings, laid out from cave+HUD_STR_SLOT. Returns (blob,
    the six script-name VAs in table order, key_va, absent_va): the INI key
    and the lpDefault apply_hud_ini's load hook reads it with."""
    blob = bytearray()
    named = {}
    for base_va in (HUD_GUI_NAME_VA, HUD_POLISH_NAME_VA):
        stem = _cstr_at(data, base_va)[:-len(b".PIS")]
        for t in HUD_TIERS:
            named[(base_va, t)] = cave_va + HUD_STR_SLOT + len(blob)
            blob += stem + str(t).encode() + b".PIS\0"
    key_va = cave_va + HUD_STR_SLOT + len(blob)
    blob += HUD_INI_KEY.encode() + b"\0"
    absent_va = cave_va + HUD_STR_SLOT + len(blob)
    blob += HUD_INI_ABSENT + b"\0"
    names = [HUD_GUI_NAME_VA, named[(HUD_GUI_NAME_VA, 15)], named[(HUD_GUI_NAME_VA, 20)],
             HUD_POLISH_NAME_VA, named[(HUD_POLISH_NAME_VA, 15)],
             named[(HUD_POLISH_NAME_VA, 20)]]
    return bytes(blob), names, key_va, absent_va


def hud_script_names(data):
    """The six script-name VAs the --hud-scale getter can return, read back
    from an image apply_hud_scale has patched. Raises ValueError otherwise."""
    text = text_tail_padding(data)
    if text is None:
        raise ValueError("no .text tail padding found")
    blob, names, _, _ = _hud_name_blob(data, text[1])
    off = text[0] + HUD_STR_SLOT
    if bytes(data[off:off + len(blob)]) != blob:
        raise ValueError("the HUD getter's script names are not in the .text "
                         "cave (apply_hud_scale first)")
    return names


def apply_hud_scale(data):
    """Point the in-game HUD's script-name getter at the tier stub. Raises
    ValueError, writing nothing, if any site is not as expected."""
    off = HUD_GETTER_VA - 0x400000
    if bytes(data[off:off + len(HUD_GETTER_ORIG)]) != HUD_GETTER_ORIG:
        raise ValueError(f"0x{off:06X}: the script-name getter does not hold "
                         "its pristine bytes")
    if struct.unpack_from("<I", data, HUD_VTABLE_SLOT - 0x400000)[0] != HUD_GETTER_VA:
        raise ValueError("the in-game screen's vtable slot +0x18 is not the getter")
    stock = {HUD_GUI_NAME_VA: b"data/script/gui/GUI.PIS",
             HUD_POLISH_NAME_VA: b"data/script/gui/GUI_Polish.PIS",
             HUD_VIDEO_VA: b"Video"}
    for va, want in stock.items():
        if _cstr_at(data, va) != want:
            raise ValueError(f"VA 0x{va:08X} does not hold {want.decode()!r}")
    hint = struct.unpack_from("<I", data, GET_PROFILE_STRING_IAT - 0x400000)[0]
    if _cstr_at(data, 0x400000 + hint + 2) != b"GetPrivateProfileStringA":
        raise ValueError(f"IAT 0x{GET_PROFILE_STRING_IAT:08X} is not "
                         "GetPrivateProfileStringA")

    tail = data_tail_padding(data)
    if tail is None:
        raise ValueError("no writable .data tail for the HUD state")
    lo = wide_state_va(data) + ST_SIZE               # clear of --wide-zoom's block
    for va, n in ((HUD_TIER_STATE, 4), (HUD_OVERRIDE_STATE, 4),
                  (HUD_INI_VALUE, HUD_INI_BUF), (HUD_INI_STATE, 4)):
        if not (lo <= va and va + n <= tail[0] + tail[1]):
            raise ValueError(f"state at 0x{va:08X} is outside .data's free tail")

    text = text_tail_padding(data)
    if text is None:
        raise ValueError("no .text tail padding found")
    cave_off, cave_va, cave_len = text
    if HUD_STR_END > cave_len:
        raise ValueError(f"string slot ends at cave+{HUD_STR_END}, cave is {cave_len}")

    blob, names, _, _ = _hud_name_blob(data, cave_va)
    stub_va = cave_va + HUD_CODE_SLOT
    code = build_hud_getter_stub(stub_va, names)
    if HUD_CODE_SLOT + len(code) > HUD_CODE_END:
        raise ValueError(f"stub is {len(code)} bytes, slot holds "
                         f"{HUD_CODE_END - HUD_CODE_SLOT}")
    if HUD_STR_SLOT + len(blob) > HUD_STR_END:
        raise ValueError(f"strings are {len(blob)} bytes, slot holds "
                         f"{HUD_STR_END - HUD_STR_SLOT}")
    for slot, length in ((HUD_CODE_SLOT, HUD_CODE_END - HUD_CODE_SLOT),
                         (HUD_STR_SLOT, HUD_STR_END - HUD_STR_SLOT)):
        if any(data[cave_off + slot:cave_off + slot + length]):
            raise ValueError(f"cave+{slot}..{slot + length} is not all zeros")

    data[cave_off + HUD_CODE_SLOT:cave_off + HUD_CODE_SLOT + len(code)] = code
    data[cave_off + HUD_STR_SLOT:cave_off + HUD_STR_SLOT + len(blob)] = blob
    jmp = b"\xe9" + _rel32(stub_va, HUD_GETTER_VA + 5)
    data[off:off + len(HUD_GETTER_ORIG)] = jmp + b"\x90" * (len(HUD_GETTER_ORIG) - 5)
    print(f"  0x{off:06X}  GetScriptName 0x{HUD_GETTER_VA:08X} -> jmp 0x{stub_va:08X}")
    print(f"  0x{cave_off + HUD_CODE_SLOT:06X}  {len(code)}-byte stub + name table "
          f"in .text tail padding")
    print(f"  0x{cave_off + HUD_STR_SLOT:06X}  {len(blob)} bytes of names "
          f"(GUI[_Polish]15/20.PIS, HudScale, the absent-key default)")
    print(f"  tier at 0x{HUD_TIER_STATE:08X}, override cache at "
          f"0x{HUD_OVERRIDE_STATE:08X}, from the HudScale read at launch at "
          f"0x{HUD_INI_VALUE:08X} (.data tail)")


# --------------------------------------------------------------------------
# Run-time pictures (--hud-scale): VariableImage widgets draw sprites the exe
# picks while playing (building thumbnails, staff photos, smileys, stars...).
# No script names them, so the tier script cannot rename them.
#
# The mechanism (docs/reference/hud.md, "Run-time pictures (VariableImage)"):
# a VariableImage keeps its variable NAME (+0x44). Its draw methods, vtable
# 0x004F4CB4 slots +0x0C (0x004CB9E0) and +0x1C (0x004CC450), and the two star
# helpers they call (0x004CD630, 0x004CD7B0) strcmp that name, then look a
# sprite up BY NAME every frame -- `mov ecx,[0x5A8920]` (the sprite archive),
# push a name, call 0x00417C30 (or its forwarder 0x00417C20) -- blit it with
# 0x00412C30 and release it. 0x00417C30 has 130 callers, world sprites
# included, so the hook is on the 33 call sites below, never in the lookup.
#
# Each call is re-pointed at a stub with the lookup's own contract (thiscall,
# ecx = archive, one name argument, ret 4). At tier 0 the stub's first
# instruction jumps straight into the original function, stack untouched. At
# 15/20 it builds scaled_sprite_name(name, tier) on its stack, and if the
# archive holds it (the lookup's own _stricmp walk, but without the "dummy"
# fallback) looks THAT up; otherwise the stock name.
HUDSC_NAME = b".hudsc"
HUDSC_SIZE = 0x4000                  # Task 6 uses 0..HUDSC_PICTURES_END
HUDSC_PICTURES_END = 0x400           # Task 7 appends from here
SPRITE_ARCHIVE_PTR = 0x005A8920      # [ptr] -> the BLSprite archive object
LOOKUP_VA = 0x00417C30               # thiscall Archive::Get(name), ret 4
LOOKUP_FWD_VA = 0x00417C20           # thiscall forwarder to it, ret 4
STRICMP_IAT = 0x004F31D4             # msvcrt!_stricmp, cdecl
BLIT_VA = 0x00412C30                 # thiscall Sprite::Blit(x, y, a, b), ret 0x10
VARIMG_VTABLE = 0x004F4CB4

# (call-site VA, lookup it calls, stock names it can ask for, what it is).
# Names given as "[0x58xxxx]" are read through that pointer cell.
HUD_PICTURE_SITES = [
    (0x004CBA3E, LOOKUP_VA, ["UI3_Bar_Filler"], "UI3_PANEL_REPEAT toolbar filler"),
    (0x004CBAD0, LOOKUP_FWD_VA, ["[0x582084]"], "BUILD_LARGE_PREVIEW"),
    (0x004CBB48, LOOKUP_FWD_VA, ["[0x582084]"], "BUILD_SCENERY_PREVIEW"),
    (0x004CBBC0, LOOKUP_FWD_VA, ["[0x582088]"], "BUILD_THUMB"),
    (0x004CBDDA, LOOKUP_FWD_VA, ["[0x58208C]"], "MALE_APPEAL_ICON"),
    (0x004CBE78, LOOKUP_FWD_VA, ["[0x582090]"], "FEMALE_APPEAL_ICON"),
    (0x004CBF13, LOOKUP_FWD_VA, ["[0x582094]"], "BI_MALE_APPEAL_ICON"),
    (0x004CBF97, LOOKUP_FWD_VA, ["[0x582098]"], "BI_FEMALE_APPEAL_ICON"),
    (0x004CC026, LOOKUP_FWD_VA, ["[0x5820A4]"], "OBJ_ICON_n"),
    (0x004CC110, LOOKUP_FWD_VA, ["[0x5820A8]"], "STAFF_PHOTO cleaner"),
    (0x004CC127, LOOKUP_FWD_VA, ["[0x5820AC]"], "STAFF_PHOTO builder"),
    (0x004CC13E, LOOKUP_FWD_VA, ["[0x5820B0]"], "STAFF_PHOTO handyman"),
    (0x004CC165, LOOKUP_FWD_VA, ["[0x5820B8]"], "STAFF_PHOTO rep, male"),
    (0x004CC17C, LOOKUP_FWD_VA, ["[0x5820BC]"], "STAFF_PHOTO rep, female"),
    (0x004CC1A3, LOOKUP_FWD_VA, ["[0x5820C0]"], "STAFF_PHOTO lifeguard, male"),
    (0x004CC1BA, LOOKUP_FWD_VA, ["[0x5820C4]"], "STAFF_PHOTO lifeguard, female"),
    (0x004CC1D0, LOOKUP_FWD_VA, ["[0x5820B4]"], "STAFF_PHOTO security"),
    (0x004CC28F, LOOKUP_VA, ["ui3_gp_guests"], "GUEST_PHOTO"),
    (0x004CC776, LOOKUP_VA, ["UI2_POWERBAR"], "POWERBAR"),
    (0x004CC830, LOOKUP_VA, ["UI3_POWERBAR"], "POWERBAR3"),
    (0x004CC92A, LOOKUP_VA, ["UI3_POWERBAR", "UI2_POWERBAR"], "POWER_OUTPUT"),
    (0x004CCA5D, LOOKUP_VA, ["UI3_POWERBAR", "UI2_POWERBAR"], "POWER_USE"),
    (0x004CCC48, LOOKUP_VA, ["UI3_gp_smile"], "GUEST_SMILEY"),
    (0x004CCCFB, LOOKUP_VA, ["UI3_gp_smile"], "STAFF_SMILEY"),
    (0x004CCD82, LOOKUP_VA, ["UI3_ob_listsmiles"], "BROWSER_SMILEY"),
    (0x004CCE09, LOOKUP_VA, ["UI3_ob_listsmiles"], "STAFF_BROWSER_SMILEY"),
    (0x004CCE89, LOOKUP_FWD_VA, ["[0x5820A0]"], "POWERGEN_STATUS"),
    (0x004CCF13, LOOKUP_FWD_VA, ["[0x58209C]"],
     "MP3_VOL_PIPS (its 12-px step: HUD_GEOMETRY_SITES)"),
    (0x004CD260, LOOKUP_VA, ["ui3_fe_is_pics_small"], "SCENARIO_PIC_LOAD"),
    (0x004CD2E5, LOOKUP_VA, ["ui3_fe_is_pics_small"], "SCENARIO_PIC_SAVE"),
    (0x004CD4F2, LOOKUP_VA, ["ui3_progress_i_tick"], "WATERCLN/STORE/CLUB2_BUILT"),
    # the star helpers: the name is their first argument (see their callers)
    (0x004CD648, LOOKUP_VA, ["UI3_BAR_STARS", "UI2_BAR_STARS", "UI3_STARS"],
     "star row helper 0x004CD630 (STAR_RATING_*, *_STARS, SP_ITEM_RATING)"),
    (0x004CD7C8, LOOKUP_VA, ["UI3_STARS", "UI3_bi_stars"],
     "star row helper 0x004CD7B0 (*_INTENSITY, BI_*_APPEAL_STARS, EVENT_*)"),
]

# Lookups in the same methods that are deliberately NOT hooked.
HUD_PICTURE_SKIPPED = [
    (0x004CC219, "SCENARIO_PIC_LARGE: front-end (MainMenu) only"),
    (0x004CC3E1, "SANDBOX_TITLE: front-end (MainMenu) only"),
]

# UI3_PANEL_REPEAT tiles UI3_Bar_Filler at a fixed 32 px (the stock width):
# x = x1, x1+32, ... while x < x2-32, then once at x2-32. A wider filler would
# run 16/32 px past x2 into the right-hand panel, so at tier 15/20 the block
# is re-run with the drawn sprite's own width. Tier 0 runs the stock bytes.
REPEAT_SITE_VA = 0x004CBA43
REPEAT_SITE_ORIG = bytes.fromhex("8b4b0c" "8b7304")       # mov ecx,[ebx+0xC]; mov esi,[ebx+4]
REPEAT_RESUME_VA = 0x004CBA49
REPEAT_TAIL_VA = 0x004CC3FA          # mov ecx,[ebx+0x64]; push edx; call blit; release; ret
REPEAT_BLOCK = (0x004CBA43, bytes.fromhex(
    "8b4b0c8b730483e9203bf1894364 7d24"
    "8b53088b4b6468f0237449 68ffff0000 5256 e8c671f4ff"
    "8b430c83c62083e8203bf07cdc"
    "8b4b088b530c68f0237449 68ffff0000 5183ea20 e96a090000".replace(" ", "")))

# The front-end shares SCENARIO_PIC_LOAD and outlives the in-game HUD, so the
# tier must not outlive it either. Every GUI script load goes through
# 0x004AEDF0 (thiscall gui, name): from 0x004E3C98 (a screen's first load)
# and 0x004E3A69 (a reload). Any name other than the getter's six resets the
# tier to 0; the getter sets it again right before each in-game load.
GUI_LOAD_VA = 0x004AEDF0
GUI_LOAD_ORIG = bytes.fromhex("6aff" "683b134f00")        # push -1; push 0x4F133B
GUI_LOAD_RESUME_VA = 0x004AEDF7


def _jabs(a, op, target):
    """Emit a rel32 jump/call/jcc (op: e9, e8 or 0f8x) to an absolute VA."""
    op = bytes.fromhex(op)
    a.b += op + struct.pack("<i", target - (a.va + len(a.b) + len(op) + 4))


def build_hud_lookup_stub(va):
    """Two entries, (va of the 0x417C20 entry, va of the 0x417C30 entry), and
    the code. Each is a drop-in for the lookup it replaces."""
    a = _Asm(va)
    a.label("e20")
    a.emit("833d", HUD_TIER_STATE)
    a.emit("00")                                # cmp dword [tier],0
    _jabs(a, "0f84", LOOKUP_FWD_VA)             # je 0x417C20: the stock call
    a.jcc8(0xEB, "scaled")
    a.label("e30")
    a.emit("833d", HUD_TIER_STATE)
    a.emit("00")
    _jabs(a, "0f84", LOOKUP_VA)                 # je 0x417C30
    a.label("scaled")
    a.emit("53" "56" "57")                      # push ebx/esi/edi
    a.emit("8bd9")                              # mov ebx,ecx       the archive
    a.emit("83ec40")                            # sub esp,64        name buffer
    a.emit("8b742450")                          # mov esi,[esp+0x50] the stock name
    a.emit("a1", HUD_TIER_STATE)                # mov eax,[tier]
    a.emit("ba", 0x5F353175)                    # mov edx,"u15_"
    a.emit("83f80f")                            # cmp eax,15
    a.jcc8(0x74, "prefix")
    a.emit("ba", 0x5F303275)                    # mov edx,"u20_"
    a.emit("83f814")                            # cmp eax,20
    a.jcc8(0x75, "stock")                       # neither: stock
    a.label("prefix")
    a.emit("8bfc")                              # mov edi,esp
    a.emit("8917")                              # mov [edi],edx
    a.emit("83c704")                            # add edi,4
    a.emit("8b06")                              # mov eax,[esi]
    a.emit("0d", 0x00002020)                    # or eax,0x2020  "UI"/"ui" -> "ui"
    a.emit("3d", 0x5F336975)                    # cmp eax,"ui3_"
    a.jcc8(0x75, "copy")
    a.emit("83c604")                            # add esi,4: drop "ui3_"
    a.label("copy")
    a.emit("b9", 59)                            # mov ecx,59: 4 + 59 <= 64
    a.label("byte")
    a.emit("ac")                                # lodsb
    a.emit("aa")                                # stosb
    a.emit("84c0")                              # test al,al
    a.jcc8(0x74, "built")
    a.jcc8(0xE2, "byte")                        # loop
    a.jcc8(0xEB, "stock")                       # too long: stock
    a.label("built")
    a.emit("33f6")                              # xor esi,esi
    a.label("find")
    a.emit("3b730c")                            # cmp esi,[ebx+0xC]  count
    a.jcc8(0x7D, "stock")                       # jge: not in the archive
    a.emit("8b4310")                            # mov eax,[ebx+0x10] entries
    a.emit("8b04b0")                            # mov eax,[eax+esi*4]
    a.emit("8bcc")                              # mov ecx,esp
    a.emit("51")                                # push ecx        the scaled name
    a.emit("ff30")                              # push [eax]      the entry's name
    a.emit("ff15", STRICMP_IAT)                 # call [_stricmp]
    a.emit("83c408")                            # add esp,8
    a.emit("85c0")                              # test eax,eax
    a.jcc8(0x74, "found")
    a.emit("46")                                # inc esi
    a.jcc8(0xEB, "find")
    a.label("found")
    a.emit("8bc4")                              # mov eax,esp
    a.emit("50")                                # push eax
    a.emit("8bcb")                              # mov ecx,ebx
    a.call(LOOKUP_VA)                           # the scaled sprite
    a.emit("83c440")                            # add esp,64
    a.emit("5f" "5e" "5b")                      # pop edi/esi/ebx
    a.emit("c20400")                            # ret 4
    a.label("stock")
    a.emit("8bcb")                              # mov ecx,ebx
    a.emit("83c440")
    a.emit("5f" "5e" "5b")
    _jabs(a, "e9", LOOKUP_VA)                   # tail call, stock name on the stack
    code = a.bytes()
    return va + a.labels["e20"], va + a.labels["e30"], code


def build_hud_repeat_stub(va):
    """The UI3_PANEL_REPEAT tiler, by the drawn sprite's width at tier 15/20.
    Entered by a jmp from REPEAT_SITE_VA with eax = the sprite instance."""
    a = _Asm(va)
    a.emit("833d", HUD_TIER_STATE)
    a.emit("00")                                # cmp dword [tier],0
    a.jcc8(0x75, "scaled")
    a.emit(REPEAT_SITE_ORIG.hex())              # the replaced instructions
    _jabs(a, "e9", REPEAT_RESUME_VA)
    a.label("scaled")
    a.emit("894364")                            # mov [ebx+0x64],eax
    a.emit("8b4830")                            # mov ecx,[eax+0x30]   archive entry
    a.emit("8b490c")                            # mov ecx,[ecx+0xC]    frame table
    a.emit("8b5010")                            # mov edx,[eax+0x10]   stream index
    a.emit("8b0c91")                            # mov ecx,[ecx+edx*4]
    a.emit("0fb7790e")                          # movzx edi,word [ecx+0xE]  width
    a.emit("85ff")                              # test edi,edi
    a.jcc8(0x75, "w")
    a.emit("bf", 32)                            # mov edi,32: never loop on 0
    a.label("w")
    a.emit("8b7304")                            # mov esi,[ebx+4]      x1
    a.label("loop")
    a.emit("8b430c")                            # mov eax,[ebx+0xC]    x2
    a.emit("2bc7")                              # sub eax,edi
    a.emit("3bf0")                              # cmp esi,eax
    a.jcc8(0x7D, "last")                        # jge
    a.emit("68", 0x497423F0)
    a.emit("68", 0xFFFF)
    a.emit("ff7308")                            # push [ebx+8]         y1
    a.emit("56")                                # push esi
    a.emit("8b4b64")                            # mov ecx,[ebx+0x64]
    a.call(BLIT_VA)
    a.emit("03f7")                              # add esi,edi
    a.jcc8(0xEB, "loop")
    a.label("last")
    a.emit("8b530c")                            # mov edx,[ebx+0xC]
    a.emit("2bd7")                              # sub edx,edi          x2 - width
    a.emit("68", 0x497423F0)
    a.emit("68", 0xFFFF)
    a.emit("ff7308")                            # push [ebx+8]
    _jabs(a, "e9", REPEAT_TAIL_VA)              # push edx; blit; release; ret
    return a.bytes()


def build_hud_reset_stub(va, names):
    """GUI script load: reset the tier unless the name is one of the getter's."""
    a = _Asm(va)
    a.emit("8b442404")                          # mov eax,[esp+4]  the script name
    for n in names:
        a.emit("3d", n)                         # cmp eax,name
        a.jcc8(0x74, "keep")
    a.emit("8325", HUD_TIER_STATE)
    a.emit("00")                                # and dword [tier],0
    a.label("keep")
    a.emit(GUI_LOAD_ORIG.hex())                 # the replaced instructions
    _jabs(a, "e9", GUI_LOAD_RESUME_VA)
    return a.bytes()


def hud_section(data):
    """(file_off, va, raw size) of .hudsc, adding it after the last section if
    the image has none yet. Task 6 owns 0..HUDSC_PICTURES_END."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
    table = pe + 24 + optsz
    for i in range(nsec):
        o = table + i * 40
        if data[o:o + 8].rstrip(b"\0") == HUDSC_NAME:
            _, va, rs, rp = struct.unpack_from("<4I", data, o + 8)
            return rp, base + va, rs
    off, va = add_section(data, HUDSC_NAME, HUDSC_SIZE)
    return off, va, HUDSC_SIZE


def _site_calls(data, va, target):
    off = va - 0x400000
    return (data[off] == 0xE8
            and struct.unpack_from("<i", data, off + 1)[0] + va + 5 == target)


def apply_hud_pictures(data):
    """Hook the VariableImage lookups, the PANEL_REPEAT tiler and the GUI
    script load (see above). Code goes in .hudsc at 0. Raises ValueError,
    writing nothing, if any site is not as expected. Needs apply_hud_scale
    first (its script names). Returns the bytes of .hudsc used."""
    names = hud_script_names(data)
    for va, target, _, what in HUD_PICTURE_SITES:
        if not _site_calls(data, va, target):
            raise ValueError(f"0x{va:08X} ({what}) is not a call to 0x{target:08X}")
        off = va - 0x400000
        if b"\x8b\x0d" + struct.pack("<I", SPRITE_ARCHIVE_PTR) not in data[off - 24:off]:
            raise ValueError(f"0x{va:08X} ({what}): no archive load before the call")
    for va, orig, what in ((REPEAT_BLOCK[0], REPEAT_BLOCK[1], "PANEL_REPEAT block"),
                           (GUI_LOAD_VA, GUI_LOAD_ORIG, "GUI script load")):
        off = va - 0x400000
        if bytes(data[off:off + len(orig)]) != orig:
            raise ValueError(f"0x{va:08X}: the {what} does not hold its pristine bytes")

    sec_off, sec_va, sec_len = hud_section(data)
    if any(data[sec_off:sec_off + HUDSC_PICTURES_END]):
        raise ValueError(".hudsc's picture slot is not all zeros")
    e20, e30, lookup = build_hud_lookup_stub(sec_va)
    repeat_va = sec_va + len(lookup)
    repeat = build_hud_repeat_stub(repeat_va)
    reset_va = repeat_va + len(repeat)
    reset = build_hud_reset_stub(reset_va, names)
    code = lookup + repeat + reset
    if len(code) > HUDSC_PICTURES_END:
        raise ValueError(f"picture stubs are {len(code)} bytes, slot holds "
                         f"{HUDSC_PICTURES_END}")

    data[sec_off:sec_off + len(code)] = code
    for va, target, _, _ in HUD_PICTURE_SITES:
        entry = e20 if target == LOOKUP_FWD_VA else e30
        struct.pack_into("<i", data, va - 0x400000 + 1, entry - (va + 5))
    off = REPEAT_SITE_VA - 0x400000
    data[off:off + 6] = b"\xe9" + _rel32(repeat_va, REPEAT_SITE_VA + 5) + b"\x90"
    off = GUI_LOAD_VA - 0x400000
    data[off:off + 7] = b"\xe9" + _rel32(reset_va, GUI_LOAD_VA + 5) + b"\x90\x90"
    print(f"  {len(HUD_PICTURE_SITES)} VariableImage sprite lookups -> scaled-name "
          f"stub at 0x{e30:08X} (0x417C20 sites: 0x{e20:08X})")
    print(f"  0x{REPEAT_SITE_VA - 0x400000:06X}  UI3_PANEL_REPEAT tiles by the "
          f"sprite's width at 0x{repeat_va:08X}")
    print(f"  0x{GUI_LOAD_VA - 0x400000:06X}  GUI script load resets the tier for "
          f"non-HUD scripts at 0x{reset_va:08X}")
    print(f"  section {HUDSC_NAME.decode()} at file 0x{sec_off:X} / VA 0x{sec_va:08X}, "
          f"{len(code)} bytes used")
    return len(code)


# --------------------------------------------------------------------------
# Exe code that assumes stock HUD sizes (--hud-scale). The audit, with every
# site looked at and its verdict, is docs/reference/hud.md, "Fixed HUD sizes
# in the exe (audit)". apply_hud_geometry patches what must follow the tier;
# its code goes in .hudsc from HUDSC_PICTURES_END.
#
#   - saved dialog positions: GUI::OpenDialog (0x004B1320) drops a saved
#     [Dialog] position that runs off the right/bottom edge. At 15/20 it is
#     clamped on screen instead (a position saved at 1x commonly overflows
#     once the dialog is 1.25x / 1.75x bigger); tier 0 keeps the stock test.
#   - MP3_VOL_PIPS steps a fixed 12 px; at 15/20 it steps by the pip's height.
#   - the tooltip box (0x004C1170) is measured from the text, but its line
#     height, padding, inset and wrap width are stock constants.
#   - toolbar buttons whose picture the exe swaps (UI3_sc_in/out, the ticker
#     history arrow, the ferry/coach blobs) are handed a stock name; a button
#     the tier script scaled takes the scaled copy instead.
#   - the build palette (ImageList) builds its items from stock names: the
#     items and the cell size take the scaled copies; the highlight frame's
#     (-2, -2) offset and the item label box (x+3, 50 x 15) scale.
#   - the progress panel (PROGRESS_DIALOG) is created once, at start-up (so
#     at tier 0), at (9, screenH - 190) from stock ui3_progress_* art, into a
#     surface sized then. Its reposition (0x004B0D80, run on every GUI load
#     and resolution change) re-applies the current tier first: x, the frame
#     (released and looked up again), the button's picture, size and x, the
#     hit rect, and the surface size. Its y and offsets scale in place.
#   - the toolbar is drawn into a surface screenW x [gui+0xA8] at
#     (0, screenH - [gui+0xA8]); 0x004B2600 sets [gui+0xA8] = 94 on every GUI
#     load and resizes the surface to it. At 15/20 it is sc(94, f), or the
#     scaled toolbar overruns the surface. The save-game loader's 0x004B2470
#     also writes 94, without the resize: at 15/20 it runs 0x004B2600.
# The drawing code clips to the screen only, never to its target surface, so
# every one of these keeps "what is drawn fits the surface it is drawn into".
# At tier 0 the stubs replay the original bytes, except the progress panel's
# re-apply, which must also run at tier 0 (the tier can drop from 20 to 0 at
# run time) and there computes the stock values: see its comment.
HUDSC_GEOMETRY_END = 0x1000          # .hudsc: Task 7's code, HUDSC_PICTURES_END..here

DIALOG_CLAMP_VA = 0x004B148A         # after GetDialogPos (0x004E68B0) returned true
DIALOG_CLAMP_ORIG = bytes.fromhex("8b4c2418" "8d1439")    # mov ecx,[esp+0x18]; lea edx,[ecx+edi]
DIALOG_MOVE_VA = 0x004B14B3          # move the dialog to ([esp+0x18], [esp+0x14])

PIPS_A = (0x004CCF34, bytes.fromhex("83ee0c" "dfe0"))     # sub esi,12; fnstsw ax
PIPS_A_RESUME = 0x004CCF39
PIPS_B = (0x004CCF9C, bytes.fromhex("83ee0c" "4d" "75e6"))  # sub esi,12; dec ebp; jne
PIPS_B_LOOP, PIPS_B_EXIT = 0x004CCF88, 0x004CCFA2
PIPS_C = (0x004CCFC4, bytes.fromhex("83ee0c" "4f" "75e6"))  # sub esi,12; dec edi; jne
PIPS_C_LOOP, PIPS_C_EXIT = 0x004CCFB0, 0x004CCFCA
PIPS_STOCK_STEP = 12

TIP_SIZE_VA = 0x004C119B             # in Tooltip::SetText, eax = the measured width
TIP_SIZE_ORIG = bytes.fromhex("3da0000000" "7640")         # cmp eax,160; jbe one-line
TIP_ONE_LINE_VA, TIP_WRAPPED_VA = 0x004C11E2, 0x004C11A2
TIP_WRAP_VA = 0x0049FBC0             # thiscall font (text, width, 5) -> wrapped width
TIP_LINES_VA = 0x0049FAA0            # thiscall font (text, width, 5) -> lines
TIP_INSET_VA = 0x004C1276            # in Tooltip::Draw: DrawText(5, 3, text)
TIP_INSET_ORIG = bytes.fromhex("8b4608" "50" "6a03" "6a05")
TIP_INSET_RESUME = 0x004C127E
# the stock constants, scaled with sc(v, f) at tier 15/20
TIP_WRAP_W, TIP_PAD, TIP_LINE_H, TIP_VPAD, TIP_TEXT_H, TIP_BOX_H = 160, 10, 12, 6, 15, 21
TIP_INSET = (5, 3)

SET_IMAGE_VA = 0x004A15C0            # Button::SetImage(command, sprite name), ret 8
SET_IMAGE_ORIG = bytes.fromhex("51" "8b542408")             # push ecx; mov edx,[esp+8]
SET_IMAGE_RESUME = 0x004A15C5

IMAGE_CTOR_VA = 0x004C3BB0           # Image::Image(rect by value, name), ret 0x14
IMAGE_SET_NAME_VA = 0x004C3E30       # Image::SetName(name), ret 4
PALETTE_ITEM_CALL = 0x004B47D0       # ImageList layout: an Image per item
PALETTE_NAME_CALL = 0x004B4AC6       # ImageList refresh: SetName per item
PALETTE_CELL_CALL = 0x004B46E9       # ImageList layout: the first item's size

PROGRESS_LOOKUP_CALLS = [0x004B1061, 0x004B10AA]  # the toggle (0x004B1010): its frame
PROGRESS_FRAME_CELL = 0x0057FB7C     # -> "ui3_progress_paneldown" (expanded)
PROGRESS_UP_FRAME_CELL = 0x0057FB80  # -> "ui3_progress_panelup"   (collapsed)
PROGRESS_UP_BUTTON_CELL = 0x0057FB84     # -> "ui3_progress_upbutton"   (collapsed)
PROGRESS_DOWN_BUTTON_CELL = 0x0057FB88   # -> "ui3_progress_downbutton" (expanded)
PROGRESS_TOGGLE_COMMAND = 0x0057E110     # "ToggleProgressSize", the button's command
PROGRESS_APPLY_VA = 0x004B0D80       # the panel's reposition, entry
PROGRESS_APPLY_ORIG = bytes.fromhex("83ec10" "56" "8bf1")   # sub esp,0x10; push esi; mov esi,ecx
PROGRESS_APPLY_RESUME = 0x004B0D86
TOOLBAR_RELOAD_VA = 0x004B2470       # the save-game loader's [gui+0xA8] = 94, entry
TOOLBAR_RELOAD_ORIG = bytes.fromhex("8bc1" "83b82801000006")  # mov eax,ecx; cmp [eax+0x128],6
TOOLBAR_RELOAD_RESUME = 0x004B2479
GUI_LAYOUT_VA = 0x004B2600           # [gui+0xA8], then the toolbar surface resized to it
RELEASE_VA = 0x00417D10              # thiscall archive (instance), ret 4
RESIZE_SURFACE_VA = 0x0040E3D0       # thiscall display (index, w, h), ret 0xC


def _call_bytes(va, target):
    return b"\xe8" + struct.pack("<i", target - (va + 5))


def _i8(v):
    return struct.pack("<b", v)


def _i32(v):
    return struct.pack("<i", v)


# Constants in place: (VA, original bytes, resume VA, bytes for scale f, what).
# The stub replays the original bytes at tier 0 and the f bytes at 15/20,
# then jumps to the resume VA. None of the replaced instructions is a branch
# or a branch target, and none reads flags.
HUD_CONST_SITES = [
    (0x004B0D98, bytes.fromhex("05be000000"), 0x004B0D9D,
     lambda f: b"\x05" + _i32(hud_sc(190, f)),
     "progress panel (reposition): y = screenH - 190"),
    (0x004B0DBF, bytes.fromhex("8d4745" "50" "8d4c240c"), 0x004B0DC7,
     lambda f: bytes.fromhex("8d87") + _i32(hud_sc(0x45, f)) + bytes.fromhex("50" "8d4c240c"),
     "progress panel (reposition): button at y + 69"),
    (0x004B0DEC, bytes.fromhex("b809000000"), 0x004B0DF1,
     lambda f: b"\xb8" + _i32(hud_sc(9, f)),
     "progress panel (reposition): surface at x 9"),
    (0x004B0EE6, bytes.fromhex("83c306" "83c105"), 0x004B0EEC,
     lambda f: bytes.fromhex("83c3") + _i8(hud_sc(6, f)) + bytes.fromhex("83c1") + _i8(hud_sc(5, f)),
     "progress panel: its dialog at (x + 5, y + 6)"),
    (0x004B0F9E, bytes.fromhex("83c141" "51" "52"), 0x004B0FA3,
     lambda f: bytes.fromhex("81c1") + _i32(hud_sc(84, f) - hud_sc(19, f)) + bytes.fromhex("5152"),
     "progress panel: collapsed bar at y + 65 (paneldown - panelup height)"),
    (0x004B3A98, bytes.fromhex("83c1fe" "51" "8b4d50" "83c0fe" "50" "89742424"), 0x004B3AA7,
     lambda f: bytes.fromhex("83c1") + _i8(-hud_sc(2, f)) + bytes.fromhex("51" "8b4d50" "83c0")
     + _i8(-hud_sc(2, f)) + bytes.fromhex("50" "89742424"),
     "build palette: highlight frame at item - (2, 2)"),
    (0x004B494D, bytes.fromhex("c7869000000032000000"), 0x004B4957,
     lambda f: bytes.fromhex("c78690000000") + _i32(hud_sc(50, f)),
     "build palette: item label 50 wide"),
    (0x004B4963, bytes.fromhex("83c103" "8d542460"), 0x004B496A,
     lambda f: bytes.fromhex("83c1") + _i8(hud_sc(3, f)) + bytes.fromhex("8d542460"),
     "build palette: item label at x + 3"),
    (0x004B3B0A, bytes.fromhex("6a0f" "51" "52" "50"), 0x004B3B0F,
     lambda f: b"\x6a" + _i8(hud_sc(15, f)) + bytes.fromhex("515250"),
     "build palette: item label 15 high"),
    (0x004B2617, bytes.fromhex("c786a80000005e000000"), 0x004B2621,
     lambda f: bytes.fromhex("c786a8000000") + _i32(hud_sc(94, f)),
     "toolbar surface: screenW x 94 at screenH - 94"),
]


# (file offset, original bytes, what). The call sites keep their length and
# change only their target; the others become a jmp plus nops.
HUD_GEOMETRY_SITES = [
    (DIALOG_CLAMP_VA - 0x400000, DIALOG_CLAMP_ORIG,
     "GUI::OpenDialog: clamp the saved [Dialog] position on screen"),
    (PIPS_A[0] - 0x400000, PIPS_A[1], "MP3_VOL_PIPS: first pip, y2 - pip height"),
    (PIPS_B[0] - 0x400000, PIPS_B[1], "MP3_VOL_PIPS: lit pips step by the pip height"),
    (PIPS_C[0] - 0x400000, PIPS_C[1], "MP3_VOL_PIPS: unlit pips step by the pip height"),
    (TIP_SIZE_VA - 0x400000, TIP_SIZE_ORIG,
     "Tooltip::SetText: wrap width, padding, line and box heights"),
    (TIP_INSET_VA - 0x400000, TIP_INSET_ORIG, "Tooltip::Draw: text inset (5, 3)"),
    (SET_IMAGE_VA - 0x400000, SET_IMAGE_ORIG,
     "Button::SetImage: a scaled button takes the scaled copy"),
    (PALETTE_ITEM_CALL - 0x400000, _call_bytes(PALETTE_ITEM_CALL, IMAGE_CTOR_VA),
     "ImageList: build palette items use the scaled copy"),
    (PALETTE_NAME_CALL - 0x400000, _call_bytes(PALETTE_NAME_CALL, IMAGE_SET_NAME_VA),
     "ImageList: an item's picture change uses the scaled copy"),
    (PALETTE_CELL_CALL - 0x400000, _call_bytes(PALETTE_CELL_CALL, LOOKUP_FWD_VA),
     "ImageList: the cell size is the scaled copy's"),
    (PROGRESS_APPLY_VA - 0x400000, PROGRESS_APPLY_ORIG,
     "progress panel: re-apply the tier (x, frame, button, surface) on every GUI load"),
    (TOOLBAR_RELOAD_VA - 0x400000, TOOLBAR_RELOAD_ORIG,
     "save-game load: [gui+0xA8] with the toolbar surface resized (0x004B2600)"),
] + [(va - 0x400000, _call_bytes(va, LOOKUP_FWD_VA), "progress panel: its frame is the scaled copy")
     for va in PROGRESS_LOOKUP_CALLS] + [
    (va - 0x400000, orig, what) for va, orig, _, _, what in HUD_CONST_SITES]

# Original addresses the geometry stubs may branch to.
HUD_GEOMETRY_TARGETS = [DIALOG_MOVE_VA, PIPS_A_RESUME, PIPS_B_LOOP, PIPS_B_EXIT,
                        PIPS_C_LOOP, PIPS_C_EXIT, TIP_ONE_LINE_VA, TIP_WRAPPED_VA,
                        TIP_WRAP_VA, TIP_LINES_VA, TIP_INSET_RESUME, SET_IMAGE_RESUME,
                        IMAGE_CTOR_VA, IMAGE_SET_NAME_VA, DIALOG_CLAMP_VA + 7,
                        LOOKUP_FWD_VA, LOOKUP_VA, RELEASE_VA, RESIZE_SURFACE_VA, SET_IMAGE_VA,
                        PROGRESS_APPLY_RESUME, TOOLBAR_RELOAD_RESUME, GUI_LAYOUT_VA,
                        ] + [r for _, _, r, _, _ in HUD_CONST_SITES]

# Every stock name the SetImage and palette hooks can be handed (lower case):
# the toggles the exe pushes for MainItem buttons (0x004A2519, 0x004A255A,
# 0x004A26BE/C5, 0x004AE868, 0x004AEAD0, 0x004AF149.., UI2_ ones are the
# 640 toolbar, tier 0 only) and the ImageList item names (cells
# 0x0057FD30..0x0057FD54). make_hud_tier.RUNTIME_SPRITES includes them.
HUD_SWAP_SPRITES = sorted([
    "ui3_bar_blob_coach", "ui3_bar_blob_ship", "ui3_bar_message_down",
    "ui3_bar_message_up", "ui3_bp_thumb", "ui3_bp_thumb_grey", "ui3_sc_in",
    "ui3_sc_out", "ui3_sc_thumb_bill", "ui3_sc_thumb_flower", "ui3_sc_thumb_furn",
    "ui3_sc_thumb_grass", "ui3_sc_thumb_orn", "ui3_sc_thumb_path",
    "ui3_sc_thumb_plant", "ui3_sc_thumb_tree",
])

# The progress panel's art (cells 0x0057FB7C..0x0057FB88): its frame
# expanded/collapsed and its button down/up. Also in RUNTIME_SPRITES.
# Stock sizes: paneldown 103 x 84, panelup 103 x 19, the buttons 95 x 13.
PROGRESS_FRAME_W, PROGRESS_FRAME_H, PROGRESS_UP_H = 103, 84, 19
HUD_PROGRESS_SPRITES = ["ui3_progress_downbutton", "ui3_progress_paneldown",
                        "ui3_progress_panelup", "ui3_progress_upbutton"]


def _call_label(a, label):
    a.b += b"\xe8"
    a.fix.append((len(a.b), label, 4))
    a.b += bytes(4)


def _jcc_label32(a, op, label):
    """A rel32 jmp (e9) or jcc (0f8x) to a label."""
    a.b += bytes.fromhex(op)
    a.fix.append((len(a.b), label, 4))
    a.b += bytes(4)


def _emit_scaled_name(a):
    """scaled_name: esi = a stock sprite name, edi = a 64-byte buffer. Returns
    eax = the buffer holding hud_tier.scaled_sprite_name(name, tier) if the
    archive has that sprite (the lookup's _stricmp walk), else esi. Keeps
    ebx, esi, edi, ebp; clobbers ecx, edx."""
    a.label("scaled_name")
    a.emit("53" "56" "57" "55")                 # push ebx/esi/edi/ebp
    a.emit("a1", HUD_TIER_STATE)                # mov eax,[tier]
    a.emit("ba", 0x5F353175)                    # mov edx,"u15_"
    a.emit("83f80f")                            # cmp eax,15
    a.jcc8(0x74, "sn_prefix")
    a.emit("ba", 0x5F303275)                    # mov edx,"u20_"
    a.emit("83f814")                            # cmp eax,20
    a.jcc8(0x75, "sn_stock")
    a.label("sn_prefix")
    a.emit("8bef")                              # mov ebp,edi        the buffer
    a.emit("8917")                              # mov [edi],edx
    a.emit("83c704")                            # add edi,4
    a.emit("8b06")                              # mov eax,[esi]
    a.emit("0d", 0x00002020)                    # or eax,0x2020      "UI"/"ui" -> "ui"
    a.emit("3d", 0x5F336975)                    # cmp eax,"ui3_"
    a.jcc8(0x75, "sn_copy")
    a.emit("83c604")                            # add esi,4: drop "ui3_"
    a.label("sn_copy")
    a.emit("b9", 59)                            # mov ecx,59: 4 + 59 + nul <= 64
    a.label("sn_byte")
    a.emit("ac" "aa")                           # lodsb; stosb
    a.emit("84c0")                              # test al,al
    a.jcc8(0x74, "sn_built")
    a.jcc8(0xE2, "sn_byte")                     # loop
    a.jcc8(0xEB, "sn_stock")                    # too long: stock
    a.label("sn_built")
    a.emit("8b1d", SPRITE_ARCHIVE_PTR)          # mov ebx,[archive]
    a.emit("33f6")                              # xor esi,esi
    a.label("sn_find")
    a.emit("3b730c")                            # cmp esi,[ebx+0xC]  count
    a.jcc8(0x7D, "sn_stock")                    # jge: not in the archive
    a.emit("8b4310")                            # mov eax,[ebx+0x10] entries
    a.emit("8b04b0")                            # mov eax,[eax+esi*4]
    a.emit("55")                                # push ebp           the scaled name
    a.emit("ff30")                              # push [eax]         the entry's name
    a.emit("ff15", STRICMP_IAT)                 # call [_stricmp]
    a.emit("83c408")                            # add esp,8
    a.emit("85c0")                              # test eax,eax
    a.jcc8(0x74, "sn_found")
    a.emit("46")                                # inc esi
    a.jcc8(0xEB, "sn_find")
    a.label("sn_found")
    a.emit("8bc5")                              # mov eax,ebp
    a.jcc8(0xEB, "sn_out")
    a.label("sn_stock")
    a.emit("8b442408")                          # mov eax,[esp+8]    the saved esi
    a.label("sn_out")
    a.emit("5d" "5f" "5e" "5b")                 # pop ebp/edi/esi/ebx
    a.emit("c3")


def _emit_tip_size(a, tier):
    """Tooltip::SetText's tail with every constant scaled for tier 15/20.
    eax = the measured width, esi = the tooltip, edi = its font."""
    f = hud_factor(tier)
    wrap, pad, line, vpad, text_h, box_h = (hud_sc(v, f) for v in (
        TIP_WRAP_W, TIP_PAD, TIP_LINE_H, TIP_VPAD, TIP_TEXT_H, TIP_BOX_H))
    one = f"tip_one{tier}"
    a.label(f"tip{tier}")
    a.emit("3d", wrap)                          # cmp eax,wrap
    a.jcc8(0x76, one)                           # jbe: one line
    a.emit("8b4608")                            # mov eax,[esi+8]    the text
    a.emit("6a05")                              # push 5             at most 5 lines
    a.emit("68", wrap)                          # push wrap
    a.emit("50")                                # push eax
    a.emit("8bcf")                              # mov ecx,edi
    a.call(TIP_WRAP_VA)                         # -> the wrapped width
    a.emit("8b4e08")                            # mov ecx,[esi+8]
    a.emit("05", pad)                           # add eax,pad
    a.emit("6a05")                              # push 5
    a.emit("50")                                # push eax
    a.emit("51")                                # push ecx
    a.emit("8bcf")                              # mov ecx,edi
    a.emit("89460c")                            # mov [esi+0xC],eax
    a.call(TIP_LINES_VA)                        # -> lines
    a.emit("8b560c")                            # mov edx,[esi+0xC]
    a.emit("69c0", line)                        # imul eax,eax,line
    a.emit("894610")                            # mov [esi+0x10],eax text height
    a.emit("05", vpad)                          # add eax,vpad
    a.emit("895614")                            # mov [esi+0x14],edx box width
    a.emit("894618")                            # mov [esi+0x18],eax box height
    a.emit("5f" "5e" "c20400")                  # pop edi; pop esi; ret 4
    a.label(one)
    a.emit("89460c")                            # mov [esi+0xC],eax
    a.emit("05", pad)                           # add eax,pad
    a.emit("c74610", text_h)                    # mov dword [esi+0x10],text_h
    a.emit("894614")                            # mov [esi+0x14],eax
    a.emit("c74618", box_h)                     # mov dword [esi+0x18],box_h
    a.emit("5f" "5e" "c20400")


def hud_sc(v, f):
    """hud_tier.sc: floor(v * f + 0.5), also for a negative v (int() would
    truncate toward zero). hud_factor already imports hud_tier."""
    import hud_tier
    return hud_tier.sc(v, f)


def hud_factor(tier):
    """The scale of tier 15 or 20. hud_tier.TIERS is the one source: the
    stubs never derive it from the tier id."""
    import hud_tier
    return hud_tier.TIERS[str(tier)]


def _emit_tier_mov(a, reg, value, tag, state=HUD_TIER_STATE):
    """mov reg, value(f) for the tier in `state` (the current tier unless
    given): value(1) at tier 0, else value(hud_factor(tier)). Clobbers the
    flags."""
    op = {"eax": "b8", "ecx": "b9", "edx": "ba", "ebx": "bb",
          "ebp": "bd", "esi": "be", "edi": "bf"}[reg]
    a.emit(op, value(1))
    for t in HUD_TIERS:
        a.emit("833d", state)
        a.emit(f"{t:02x}")                      # cmp dword [tier],15|20
        a.jcc8(0x75, f"{tag}_{t}")
        a.emit(op, value(hud_factor(t)))
        a.label(f"{tag}_{t}")


_REG = {"eax": 0, "ecx": 1, "edx": 2, "ebx": 3, "ebp": 5, "esi": 6, "edi": 7}


def _emit_const_sites(a, sites, prefix, tier_at=None):
    """One stub per constant site (VA, orig, resume, scaled(f), what), entry
    label f"{prefix}{k}": the tier's scaled(f) bytes at 15/20, the original
    bytes at tier 0, then a jmp to the resume VA. tier_at: {site VA: (reg,
    offset)}, a site that reads its tier from [reg + offset] (the widget's
    build tier) instead of HUD_TIER_STATE."""
    for k, (site, orig, resume, scaled, _) in enumerate(sites):
        a.label(f"{prefix}{k}")
        for t in HUD_TIERS:
            if tier_at and site in tier_at:
                reg, off = tier_at[site]
                a.emit(f"83{0xB8 | _REG[reg]:02x}", off)   # cmp dword [reg+off],15|20
            else:
                a.emit("833d", HUD_TIER_STATE)
            a.emit(f"{t:02x}")                  # cmp dword [tier],15|20
            a.jcc8(0x74, f"{prefix}{k}_{t}")
        a.emit(orig.hex())                      # tier 0: the stock bytes
        _jabs(a, "e9", resume)
        for t in HUD_TIERS:
            a.label(f"{prefix}{k}_{t}")
            a.emit(scaled(hud_factor(t)).hex())
            _jabs(a, "e9", resume)


def _emit_name_wrapper(a, label, target, nargs, name_arg):
    """A drop-in for `call target` (thiscall, nargs dword arguments, the
    name_arg-th of them a sprite name): at tier 15/20 it calls target with
    the name's tier copy if the archive has one (scaled_name)."""
    a.label(label)
    a.emit("833d", HUD_TIER_STATE)
    a.emit("00")
    _jabs(a, "0f84", target)                    # tier 0: the call as it was
    a.emit("53" "56" "57" "8bd9" "83ec40")      # push ebx/esi/edi; ebx = this; 64 bytes
    base = 0x4C                                 # arg k is at [esp + base + 4k]
    a.emit("8b7424" + f"{base + 4 * name_arg:02x}")   # mov esi,[esp+..]  the name
    a.emit("8bfc")                              # mov edi,esp
    _call_label(a, "scaled_name")
    for pushed, k in enumerate(range(nargs, 0, -1)):
        if k == name_arg:
            a.emit("50")                        # push eax: the name to use
        else:
            a.emit("ff7424" + f"{base + 4 * k + 4 * pushed:02x}")   # push the argument
    a.emit("8bcb")                              # mov ecx,ebx
    a.call(target)
    a.emit("83c440" "5f" "5e" "5b")             # add esp,64; pop edi/esi/ebx
    a.emit("c2" + struct.pack("<H", 4 * nargs).hex())


def build_hud_geometry(va, e20):
    """The geometry stubs at va; e20 is Task 6's tier lookup (the 0x417C20
    entry). Returns (code, {site VA: entry VA})."""
    a = _Asm(va)
    tier = HUD_TIER_STATE
    a.labels["e20"] = e20 - va                  # an outside label, for rel32 calls

    # -- saved dialog position: x = max(0, min(x, W - w)), y likewise ------
    # Tier 0 replays the stock test (it drops an overflowing position).
    a.label("clamp")
    a.emit("833d", tier)
    a.emit("00")                                # cmp dword [tier],0
    a.jcc8(0x75, "clamp_scaled")
    a.emit(DIALOG_CLAMP_ORIG.hex())             # the stock bytes
    _jabs(a, "e9", DIALOG_CLAMP_VA + len(DIALOG_CLAMP_ORIG))
    a.label("clamp_scaled")
    a.emit("8b0d", DISPLAY_OBJ)                 # mov ecx,[display]
    for slot, size_reg, off in (("x", "c7", 0x18), ("y", "c3", 0x14)):
        a.emit("8b41" + ("04" if slot == "x" else "08"))   # mov eax,[ecx+4|8]  W|H
        a.emit("2b" + size_reg)                 # sub eax,edi|ebx    - w|h
        a.emit("8b5424" + f"{off:02x}")         # mov edx,[esp+off]  saved x|y
        a.emit("3bd0")                          # cmp edx,eax
        a.jcc8(0x7E, f"c_{slot}1")              # jle
        a.emit("8bd0")                          # mov edx,eax
        a.label(f"c_{slot}1")
        a.emit("85d2")                          # test edx,edx
        a.jcc8(0x7D, f"c_{slot}2")              # jge
        a.emit("33d2")                          # xor edx,edx
        a.label(f"c_{slot}2")
        a.emit("895424" + f"{off:02x}")         # mov [esp+off],edx
    _jabs(a, "e9", DIALOG_MOVE_VA)

    # -- MP3_VOL_PIPS: step = the pip's height at 15/20, 12 at 0 ----------
    a.label("pipstep")
    a.emit("b8", PIPS_STOCK_STEP)               # mov eax,12
    a.emit("833d", tier)
    a.emit("00")                                # cmp dword [tier],0
    a.jcc8(0x74, "ps_done")
    a.emit("51" "52")                           # push ecx/edx
    a.emit("8b4364")                            # mov eax,[ebx+0x64]  the pip instance
    a.emit("8b4830")                            # mov ecx,[eax+0x30]  archive entry
    a.emit("8b490c")                            # mov ecx,[ecx+0xC]   frame table
    a.emit("8b5010")                            # mov edx,[eax+0x10]  stream index
    a.emit("8b0c91")                            # mov ecx,[ecx+edx*4]
    a.emit("0fb74110")                          # movzx eax,word [ecx+0x10]  height
    a.emit("5a" "59")                           # pop edx/ecx
    a.emit("85c0")                              # test eax,eax
    a.jcc8(0x75, "ps_done")
    a.emit("b8", PIPS_STOCK_STEP)               # never step 0
    a.label("ps_done")
    a.emit("c3")
    a.label("pips_a")
    _call_label(a, "pipstep")
    a.emit("2bf0")                              # sub esi,eax
    a.emit("dfe0")                              # fnstsw ax
    _jabs(a, "e9", PIPS_A_RESUME)
    for name, dec, loop, exit_ in (("pips_b", "4d", PIPS_B_LOOP, PIPS_B_EXIT),
                                   ("pips_c", "4f", PIPS_C_LOOP, PIPS_C_EXIT)):
        a.label(name)
        _call_label(a, "pipstep")
        a.emit("2bf0")                          # sub esi,eax
        a.emit(dec)                             # dec ebp|edi
        _jabs(a, "0f85", loop)                  # jne the loop
        _jabs(a, "e9", exit_)

    # -- tooltip box ------------------------------------------------------
    a.label("tip")
    a.emit("833d", tier)
    a.emit("0f")                                # cmp dword [tier],15
    _jcc_label32(a, "0f84", "tip15")
    a.emit("833d", tier)
    a.emit("14")                                # cmp dword [tier],20
    _jcc_label32(a, "0f84", "tip20")
    a.emit("3d", TIP_WRAP_W)                    # the stock bytes
    _jabs(a, "0f86", TIP_ONE_LINE_VA)
    _jabs(a, "e9", TIP_WRAPPED_VA)
    _emit_tip_size(a, 15)
    _emit_tip_size(a, 20)
    a.label("inset")
    a.emit("8b4608" "50")                       # mov eax,[esi+8]; push eax
    for t in (15, 20):
        a.emit("833d", tier)
        a.emit(f"{t:02x}")
        a.jcc8(0x74, f"inset{t}")
    a.emit("6a%02x" % TIP_INSET[1] + "6a%02x" % TIP_INSET[0])
    _jabs(a, "e9", TIP_INSET_RESUME)
    for t in (15, 20):
        a.label(f"inset{t}")
        a.emit("6a%02x" % hud_sc(TIP_INSET[1], hud_factor(t))
               + "6a%02x" % hud_sc(TIP_INSET[0], hud_factor(t)))
        _jabs(a, "e9", TIP_INSET_RESUME)

    # -- Button::SetImage on a scaled button ------------------------------
    a.label("setimg")
    a.emit("833d", tier)
    a.emit("00")
    a.jcc8(0x74, "si_orig")
    a.emit("8b4170")                            # mov eax,[ecx+0x70]  current name
    a.emit("85c0")
    a.jcc8(0x74, "si_orig")
    a.emit("8b00")                              # mov eax,[eax]
    a.emit("83c820")                            # or eax,0x20         "U" -> "u"
    a.emit("3d", 0x5F353175)                    # cmp eax,"u15_"
    a.jcc8(0x74, "si_scale")
    a.emit("3d", 0x5F303275)                    # cmp eax,"u20_"
    a.jcc8(0x75, "si_orig")
    a.label("si_scale")
    a.emit("53" "56" "57")                      # push ebx/esi/edi
    a.emit("8bd9")                              # mov ebx,ecx
    a.emit("83ec40")                            # sub esp,64
    a.emit("8b742454")                          # mov esi,[esp+0x54]  the sprite name
    a.emit("8bfc")                              # mov edi,esp
    _call_label(a, "scaled_name")
    a.emit("50")                                # push eax            sprite
    a.emit("ff742454")                          # push [esp+0x54]     command
    a.emit("8bcb")                              # mov ecx,ebx
    _call_label(a, "si_orig")
    a.emit("83c440" "5f" "5e" "5b")             # add esp,64; pop edi/esi/ebx
    a.emit("c20800")                            # ret 8
    a.label("si_orig")
    a.emit(SET_IMAGE_ORIG.hex())
    _jabs(a, "e9", SET_IMAGE_RESUME)

    # -- calls handed a stock sprite name: the build palette's items. Tier 0
    # jumps to the original, stack untouched.
    _emit_name_wrapper(a, "item", IMAGE_CTOR_VA, 5, 5)
    _emit_name_wrapper(a, "itemname", IMAGE_SET_NAME_VA, 1, 1)

    # -- the save-game loader's [gui+0xA8] = 94 (0x004B2470) ----------------
    # It writes the toolbar surface's height without resizing the surface.
    # At 15/20 it runs 0x004B2600 instead: the same writes (with the tier's
    # height, by the const site there), then the resize, which does nothing
    # when the surface already has that height. Tier 0: the stock code.
    a.label("tbreload")
    a.emit("833d", tier)
    a.emit("00")                                # cmp dword [tier],0
    a.jcc8(0x75, "tb_scaled")
    a.emit(TOOLBAR_RELOAD_ORIG.hex())           # mov eax,ecx; cmp [eax+0x128],6
    _jabs(a, "e9", TOOLBAR_RELOAD_RESUME)       # flags from the replayed cmp
    a.label("tb_scaled")
    _jabs(a, "e9", GUI_LAYOUT_VA)               # tail call, ecx = the GUI

    # -- the progress panel: re-apply the tier, entry of 0x004B0D80 --------
    # The panel is created once, at start-up, so at tier 0; every GUI load
    # and resolution change runs 0x004B0D80. Here, for the current tier:
    #   [gui+0x14C] x = sc(9);
    #   [gui+0x164] the frame: released, looked up again (Task 6's lookup)
    #     for the state, expanded (paneldown) or collapsed (panelup);
    #   [gui+0x154] the hit rect's right edge = x + paneldown height (the
    #     stock code's own w/h mix-up, kept);
    #   the button: its picture (SetImage, when the name changes), its rect
    #     = (x + sc(4), y1) + the picture's size; 0x004B0D80 then moves it to
    #     y + sc(69), keeping the size;
    #   the surface [gui+0xB8]: resized to cover everything drawn into it,
    #     max(both frames, the button, sc(103) x sc(84)); [gui+0x15E] = 1
    #     (redraw) when that changed its size.
    # It runs at every tier: after a drop from tier 20 to 0 the panel must
    # go back. At tier 0 it computes the stock values: x 9, the stock frame
    # and button, rect 95 x 13 at x 13, hit edge 93, surface 103 x 84 (the
    # start-up size, so the resize does nothing).
    a.label("progapply")
    a.emit("53" "56" "57" "55")                 # push ebx/esi/edi/ebp
    a.emit("8bf1")                              # mov esi,ecx        the GUI
    a.emit("83ec40")                            # sub esp,64         a name buffer
    _emit_tier_mov(a, "ebx", lambda f: hud_sc(9, f), "pa_x")
    a.emit("899e4c010000")                      # mov [esi+0x14C],ebx  x
    a.emit("8b8664010000")                      # mov eax,[esi+0x164]  the frame
    a.emit("85c0")
    a.jcc8(0x74, "pa_up")
    a.emit("50" "8b0d", SPRITE_ARCHIVE_PTR)     # push eax; mov ecx,[archive]
    a.call(RELEASE_VA)
    a.label("pa_up")
    a.emit("ff35", PROGRESS_UP_FRAME_CELL)      # push [panelup]
    a.emit("8b0d", SPRITE_ARCHIVE_PTR)
    _jcc_label32(a, "e8", "e20")                # the tier lookup
    _call_label(a, "pa_dims")                   # ecx = w, edx = h
    a.emit("8bf9")                              # mov edi,ecx        surface w
    _emit_tier_mov(a, "ebp", lambda f: hud_sc(PROGRESS_FRAME_H, f) - hud_sc(PROGRESS_UP_H, f),
                   "pa_upy")
    a.emit("03ea")                              # add ebp,edx        surface h
    a.emit("80be5d01000000")                    # cmp byte [esi+0x15D],0  expanded?
    a.jcc8(0x75, "pa_up_drop")
    a.emit("898664010000")                      # mov [esi+0x164],eax  collapsed: keep it
    a.jcc8(0xEB, "pa_down")
    a.label("pa_up_drop")
    a.emit("50" "8b0d", SPRITE_ARCHIVE_PTR)
    a.call(RELEASE_VA)
    a.label("pa_down")
    a.emit("ff35", PROGRESS_FRAME_CELL)         # push [paneldown]
    a.emit("8b0d", SPRITE_ARCHIVE_PTR)
    _jcc_label32(a, "e8", "e20")
    _call_label(a, "pa_dims")
    a.emit("3bcf" "7e02" "8bf9")                # edi = max(edi, w)
    a.emit("3bd5" "7e02" "8bea")                # ebp = max(ebp, h)
    a.emit("8d0c13")                            # lea ecx,[ebx+edx]
    a.emit("898e54010000")                      # mov [esi+0x154],ecx  hit rect right
    a.emit("80be5d01000000")
    a.jcc8(0x74, "pa_down_drop")
    a.emit("898664010000")                      # expanded: keep it
    a.jcc8(0xEB, "pa_button")
    a.label("pa_down_drop")
    a.emit("50" "8b0d", SPRITE_ARCHIVE_PTR)
    a.call(RELEASE_VA)

    a.label("pa_button")
    a.emit("8b8e60010000")                      # mov ecx,[esi+0x160]  the button
    a.emit("85c9")
    a.jcc32(0x74, "pa_surface")
    a.emit("a1", PROGRESS_DOWN_BUTTON_CELL)     # mov eax,[downbutton]  expanded
    a.emit("80be5d01000000")
    a.jcc8(0x75, "pa_named")
    a.emit("a1", PROGRESS_UP_BUTTON_CELL)       # mov eax,[upbutton]    collapsed
    a.label("pa_named")
    a.emit("56" "57")                           # push esi/edi
    a.emit("8bf0" "8d7c2408")                   # mov esi,eax; lea edi,[esp+8]  the buffer
    _call_label(a, "scaled_name")               # eax = the tier copy's name, or the stock
    a.emit("5f" "5e")                           # pop edi/esi
    a.emit("8bd8")                              # mov ebx,eax        the name
    a.emit("8b8e60010000" "8b4170")             # mov ecx,[esi+0x160]; mov eax,[ecx+0x70]
    a.emit("85c0")
    a.jcc8(0x74, "pa_set")
    a.emit("53" "50" "ff15", STRICMP_IAT)       # _stricmp(current, name)
    a.emit("83c408" "85c0")
    a.jcc8(0x74, "pa_size")                     # the same: leave the button alone
    a.label("pa_set")
    a.emit("53" "68", PROGRESS_TOGGLE_COMMAND)  # push name; push "ToggleProgressSize"
    a.emit("8b8e60010000")
    a.call(SET_IMAGE_VA)                        # Button::SetImage (hooked above)
    a.label("pa_size")
    a.emit("53" "8b0d", SPRITE_ARCHIVE_PTR)     # push name; mov ecx,[archive]
    a.call(LOOKUP_VA)
    _call_label(a, "pa_dims")                   # ecx = w, edx = h
    a.emit("52" "51" "50" "8b0d", SPRITE_ARCHIVE_PTR)
    a.call(RELEASE_VA)                          # release it (ret 4 takes the eax push)
    a.emit("59" "5a")                           # pop ecx/edx
    _emit_tier_mov(a, "ebx", lambda f: hud_sc(4, f), "pa_bx")
    a.emit("8d0419" "3bc7" "7e02" "8bf8")       # edi = max(edi, sc(4) + w)
    a.emit("039e4c010000")                      # add ebx,[esi+0x14C]  x1
    a.emit("8b8660010000")                      # mov eax,[esi+0x160]
    a.emit("895804")                            # mov [eax+4],ebx    x1
    a.emit("03d9" "89580c")                     # x2 = x1 + w
    a.emit("8b5808" "03da" "895810")            # y2 = y1 + h
    _emit_tier_mov(a, "ebx", lambda f: hud_sc(69, f), "pa_by")
    a.emit("03da" "3bdd" "7e02" "8beb")         # ebp = max(ebp, sc(69) + h)

    a.label("pa_surface")
    _emit_tier_mov(a, "eax", lambda f: hud_sc(PROGRESS_FRAME_W, f), "pa_fw")
    a.emit("3bf8" "7d02" "8bf8")                # edi = max(edi, sc(103))
    _emit_tier_mov(a, "eax", lambda f: hud_sc(PROGRESS_FRAME_H, f), "pa_fh")
    a.emit("3be8" "7d02" "8be8")                # ebp = max(ebp, sc(84))
    a.emit("55" "57" "ffb6b8000000")            # push h; push w; push [esi+0xB8]
    a.emit("8b0e")                              # mov ecx,[esi]      the display
    a.call(RESIZE_SURFACE_VA)                   # al = 0 when the size is unchanged
    a.emit("84c0")
    a.jcc8(0x74, "pa_done")
    a.emit("c6865e01000001")                    # mov byte [esi+0x15E],1  redraw
    a.label("pa_done")
    a.emit("8bce")                              # mov ecx,esi
    a.emit("83c440" "5d" "5f" "5e" "5b")        # add esp,64; pop ebp/edi/esi/ebx
    a.emit(PROGRESS_APPLY_ORIG.hex())           # the replaced instructions
    _jabs(a, "e9", PROGRESS_APPLY_RESUME)
    a.label("pa_dims")                          # eax = a sprite instance
    a.emit("8b4830" "8b490c" "8b5010" "8b0c91")   # its frame record
    a.emit("0fb75110")                          # movzx edx,word [ecx+0x10]  height
    a.emit("0fb7490e")                          # movzx ecx,word [ecx+0xE]   width
    a.emit("c3")

    # -- constants in place ------------------------------------------------
    _emit_const_sites(a, HUD_CONST_SITES, "const")

    _emit_scaled_name(a)
    code = a.bytes()
    L = a.labels
    entries = {DIALOG_CLAMP_VA: va + L["clamp"], PIPS_A[0]: va + L["pips_a"],
               PIPS_B[0]: va + L["pips_b"], PIPS_C[0]: va + L["pips_c"],
               TIP_SIZE_VA: va + L["tip"], TIP_INSET_VA: va + L["inset"],
               SET_IMAGE_VA: va + L["setimg"], PALETTE_ITEM_CALL: va + L["item"],
               PALETTE_NAME_CALL: va + L["itemname"],
               PROGRESS_APPLY_VA: va + L["progapply"],
               TOOLBAR_RELOAD_VA: va + L["tbreload"]}
    for k, (site, _, _, _, _) in enumerate(HUD_CONST_SITES):
        entries[site] = va + L[f"const{k}"]
    # helpers the radar's stubs call (apply_hud_radar)
    entries["scaled_name"] = va + L["scaled_name"]
    entries["item"] = va + L["item"]
    return code, entries


def _find_section(data, name):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
    for i in range(nsec):
        o = pe + 24 + optsz + i * 40
        if data[o:o + 8].rstrip(b"\0") == name:
            _, va, rs, rp = struct.unpack_from("<4I", data, o + 8)
            return rp, base + va, rs
    return None


def apply_hud_geometry(data):
    """The geometry hooks above. Needs apply_hud_pictures first (its .hudsc
    and lookup stub). Raises ValueError, writing nothing, if any site does
    not hold its pristine bytes. Returns the bytes of .hudsc used."""
    sec = _find_section(data, HUDSC_NAME)
    if sec is None or not any(data[sec[0]:sec[0] + HUDSC_PICTURES_END]):
        raise ValueError("no .hudsc picture stubs (apply_hud_pictures first)")
    sec_off, sec_va, sec_len = sec
    if sec_len < HUDSC_GEOMETRY_END:
        raise ValueError(f".hudsc is {sec_len} bytes, the geometry slot ends at "
                         f"{HUDSC_GEOMETRY_END}")
    for off, orig, what in HUD_GEOMETRY_SITES:
        if bytes(data[off:off + len(orig)]) != orig:
            raise ValueError(f"0x{off + 0x400000:08X} ({what}) does not hold its "
                             "pristine bytes")
    if any(data[sec_off + HUDSC_PICTURES_END:sec_off + HUDSC_GEOMETRY_END]):
        raise ValueError(".hudsc's geometry slot is not all zeros")
    e20, _, _ = build_hud_lookup_stub(sec_va)
    if not _site_calls(data, PALETTE_CELL_CALL, LOOKUP_FWD_VA):
        raise ValueError("the ImageList cell-size lookup is not a call to 0x417C20")

    code_va = sec_va + HUDSC_PICTURES_END
    code, entries = build_hud_geometry(code_va, e20)
    if len(code) > HUDSC_GEOMETRY_END - HUDSC_PICTURES_END:
        raise ValueError(f"geometry stubs are {len(code)} bytes, slot holds "
                         f"{HUDSC_GEOMETRY_END - HUDSC_PICTURES_END}")

    o = sec_off + HUDSC_PICTURES_END
    data[o:o + len(code)] = code
    for off, orig, what in HUD_GEOMETRY_SITES:
        va = off + 0x400000
        if orig[0] == 0xE8:                     # a call: re-point it
            target = (e20 if va in (PALETTE_CELL_CALL, *PROGRESS_LOOKUP_CALLS)
                      else entries[va])
            data[off:off + 5] = _call_bytes(va, target)
        else:                                   # jmp to the stub, then nops
            data[off:off + len(orig)] = (b"\xe9" + _rel32(entries[va], va + 5)
                                         + b"\x90" * (len(orig) - 5))
        print(f"  0x{off:06X}  {what}")
    print(f"  {len(code)} bytes of geometry stubs at 0x{code_va:08X} (.hudsc)")
    return len(code)


# --------------------------------------------------------------------------
# THE MINIMAP (radar) follows the tier (--hud-scale). docs/reference/hud.md,
# "Radar (minimap)"; tests/test_hud_radar.py runs every hook below.
#
# The scenario loader (0x0043B520, the call at 0x0043C1E0) builds the radar
# with 0x004AFC90 (thiscall gui, RADAR_POSX, RADAR_POSY, RADAR_IMAGE):
#   - the frame ui3_scanner_paneldown at (x, y): [gui+0x104], rect
#     [gui+0xE8..0xF4];
#   - an Image of the RADAR_IMAGE picture (scannerN, 128 x 128: the map
#     averaged down) at (x + 5, y + 0x13): [gui+0xFC];
#   - the button ui3_scanner_upbutton at (x + 4, y): [gui+0x100];
#   - the camera rectangle [gui+0x108..0x114], from the Image's rect.
# Its offscreen surface [gui+0xB0] is made once, at start-up (0x004B2578), the
# frame's size, and positioned at (x, y) by the create. The camera rectangle,
# the dots and a click's world point are all proportional to the Image's own
# rect, so they follow the picture's size by themselves.
#
# The scenario loader runs BEFORE the in-game GUI load sets the tier, so a
# create-time patch alone would build the radar at the front end's tier 0.
# So:
#   - the create's entry records the radar's tier (the current one) and its
#     stock arguments, and scales the position; its frame lookup, picture,
#     button and offsets take the tier; its end resizes the surface to cover
#     everything ever drawn into it (frames up and down, both buttons, the
#     picture), and clears it when the size changed;
#   - every GUI load (the call at 0x004AF1E4) re-creates the radar from the
#     recorded stock arguments when the tier differs from the radar's and a
#     game is running ([0x005BABA8], the loader's own in-game test), and
#     collapses it again if it was;
#   - the toggle (0x004B0050) runs at the radar's tier: its frames and its
#     button's picture always match what the surface was sized for;
#   - the dots (FillRect, PutPixel; drawn on the screen) grow about their
#     centre by the radar's tier, clipped to the picture.
# At tier 0 every hook takes the stock path; the create's end then resizes
# the surface to the stock frame's size, which does nothing unless the radar
# was bigger before.
HUDSC_RADAR_END = 0x2000             # .hudsc: the radar's code, HUDSC_GEOMETRY_END..here

RADAR_CREATE_VA = 0x004AFC90
RADAR_CREATE_ORIG = bytes.fromhex("64a100000000")          # mov eax,fs:[0]
RADAR_CREATE_RESUME = 0x004AFC96
RADAR_FRAME_CALL = 0x004AFCED        # the create: call 0x417C20 (paneldown)
RADAR_IMAGE_SITE = 0x004AFD89        # the picture at (x + 5, y + 0x13)
RADAR_IMAGE_ORIG = bytes.fromhex("8d4d05" "890a" "8d4b13" "894a04")
RADAR_IMAGE_RESUME = 0x004AFD94
RADAR_IMAGE_CALL = 0x004AFDA4        # the create: call Image::Image
RADAR_BUTTON_SITE = 0x004AFFAD       # the button at x + 4 (edi: y2 + 4, unused)
RADAR_BUTTON_ORIG = bytes.fromhex("83c304" "83c704")
RADAR_BUTTON_RESUME = 0x004AFFB3
RADAR_BUTTON_CALL = 0x004AFFF7       # the create: call Button::Button
RADAR_END_SITE = 0x004B0038          # the create's end, esi = the GUI
RADAR_END_ORIG = bytes.fromhex("c6862201000000")           # mov byte [esi+0x122],0
RADAR_END_RESUME = 0x004B003F
RADAR_TOGGLE_VA = 0x004B0050
RADAR_TOGGLE_ORIG = bytes.fromhex("56" "8bf1" "8a86f8000000")
RADAR_TOGGLE_RESUME = 0x004B0059
RADAR_TOGGLE_LOOKUPS = [0x004B00A1, 0x004B00D8]            # call 0x417C20: up, down
RADAR_RELOAD_CALL = 0x004AF1E4       # the GUI load: call 0x004B0E40
PROGRESS_LOAD_VA = 0x004B0E40
# The dots (0x004B08D0, on the screen). A building is FillRect(X - B/4,
# Y - A, X + B/4, Y - A/2) from its footprint A x B (cells, [type+0x1D8] /
# [type+0x1D4]), not centred on (X, Y): its footprint is scaled where it is
# read, so the rect is the stock rect of a building sc(A) x sc(B). Staff are
# (X - 1, Y - 1, X + 1, Y + 1): the rect grows about its centre. Guests and
# kind 13 are one PutPixel: a sc(1)-square rect.
RADAR_FOOTPRINT_SITE = 0x004B09F1    # mov [esp+0x28],ecx; mov dword [esp+0x2C],0
RADAR_FOOTPRINT_ORIG = bytes.fromhex("894c2428" "c744242c00000000")
RADAR_FOOTPRINT_RESUME = 0x004B09FD  # ecx = A, edi = B (used at 0x004B0A1D)
RADAR_FILL_CALLS = [0x004B0B60]                            # staff
RADAR_PIXEL_CALLS = [0x004B0AE4, 0x004B0BC0]               # kind 13, guests
BUTTON_CTOR_VA = 0x004A0B40          # thiscall (rect by value, name, 3 more), ret 0x20
FILL_RECT_VA = 0x0040C0F0            # thiscall display (rect*, colour), ret 8
PUT_PIXEL_VA = 0x00410C40            # thiscall display (x, y, colour), ret 0xC
SURFACE_CLEAR_VA = 0x0040E0D0        # thiscall display (index), ret 4
SIM_PTR = 0x005BABA8                 # the running scenario; 0 outside a game
RADAR_UP_BUTTON_CELL = 0x0057FB68    # -> "ui3_scanner_upbutton"   (expanded)
RADAR_DOWN_BUTTON_CELL = 0x0057FB6C  # -> "ui3_scanner_downbutton" (collapsed)
RADAR_UP_FRAME_CELL = 0x0057FB70     # -> "ui3_scanner_panelup"    (collapsed)
RADAR_FRAME_CELL = 0x0057FB74        # -> "ui3_scanner_paneldown"  (expanded)
RADAR_IMAGE_DX, RADAR_IMAGE_DY, RADAR_BUTTON_DX = 5, 0x13, 4

# .data tail, below HUD_TIER_STATE: the radar's tier and its stock arguments
RADAR_TIER_STATE = 0x0060BFB0        # 0 / 15 / 20: the tier the radar was built at
RADAR_VALID_STATE = 0x0060BFB4       # 1 when the name below is whole
RADAR_POSX_STATE = 0x0060BFB8        # RADAR_POSX, stock
RADAR_POSY_STATE = 0x0060BFBC        # RADAR_POSY, stock
RADAR_NAME_STATE = 0x0060BFC0        # RADAR_IMAGE, a copy
RADAR_NAME_LEN = 32

# The radar's art: its frame and button (cells above), and the twelve
# scenarios' RADAR_IMAGE pictures. Also in make_hud_tier.RUNTIME_SPRITES;
# radar_art renders the pictures' copies from the maps.
HUD_RADAR_SPRITES = ["ui3_scanner_downbutton", "ui3_scanner_paneldown",
                     "ui3_scanner_panelup", "ui3_scanner_upbutton"]
RADAR_PICTURES = sorted(f"scanner{n}" for n in range(1, 13))

HUD_RADAR_SITES = [
    (RADAR_CREATE_VA - 0x400000, RADAR_CREATE_ORIG,
     "radar create: record the tier and stock arguments, scale the position"),
    (RADAR_FRAME_CALL - 0x400000, _call_bytes(RADAR_FRAME_CALL, LOOKUP_FWD_VA),
     "radar create: the frame is the tier copy"),
    (RADAR_IMAGE_SITE - 0x400000, RADAR_IMAGE_ORIG,
     "radar create: the picture at (x + sc(5), y + sc(19))"),
    (RADAR_IMAGE_CALL - 0x400000, _call_bytes(RADAR_IMAGE_CALL, IMAGE_CTOR_VA),
     "radar create: the picture is the tier copy"),
    (RADAR_BUTTON_SITE - 0x400000, RADAR_BUTTON_ORIG,
     "radar create: the button at x + sc(4)"),
    (RADAR_BUTTON_CALL - 0x400000, _call_bytes(RADAR_BUTTON_CALL, BUTTON_CTOR_VA),
     "radar create: the button's picture is the tier copy"),
    (RADAR_END_SITE - 0x400000, RADAR_END_ORIG,
     "radar create: the surface covers the radar"),
    (RADAR_TOGGLE_VA - 0x400000, RADAR_TOGGLE_ORIG,
     "radar toggle: runs at the radar's tier"),
    (RADAR_FOOTPRINT_SITE - 0x400000, RADAR_FOOTPRINT_ORIG,
     "radar dots: a building's footprint is sc(A) x sc(B)"),
] + [(va - 0x400000, _call_bytes(va, LOOKUP_FWD_VA), "radar toggle: the frame is the tier copy")
     for va in RADAR_TOGGLE_LOOKUPS] + [
    (RADAR_RELOAD_CALL - 0x400000, _call_bytes(RADAR_RELOAD_CALL, PROGRESS_LOAD_VA),
     "GUI load: re-create the radar when the tier changed"),
] + [(va - 0x400000, _call_bytes(va, FILL_RECT_VA), "radar dots: a rect grows by the tier")
     for va in RADAR_FILL_CALLS] + [
    (va - 0x400000, _call_bytes(va, PUT_PIXEL_VA), "radar dots: a pixel becomes a sc(1) rect")
    for va in RADAR_PIXEL_CALLS]

# Original addresses the radar's stubs may branch to.
HUD_RADAR_TARGETS = [RADAR_CREATE_VA, RADAR_CREATE_RESUME, RADAR_IMAGE_RESUME,
                     RADAR_BUTTON_RESUME, RADAR_END_RESUME, RADAR_TOGGLE_VA,
                     RADAR_FOOTPRINT_RESUME,
                     RADAR_TOGGLE_RESUME, PROGRESS_LOAD_VA, BUTTON_CTOR_VA,
                     FILL_RECT_VA, PUT_PIXEL_VA, SURFACE_CLEAR_VA, RESIZE_SURFACE_VA,
                     RELEASE_VA]


def radar_q10(tier):
    """The tier's factor in 1/1024ths: the stubs scale a run-time value v as
    (v * q + 512) >> 10, which is hud_tier.sc(v, f) exactly when f * 1024 is
    an integer (1.25, 1.5, 1.75, 2 all are)."""
    q = hud_factor(tier) * 1024
    if q != int(q):
        raise ValueError(f"tier {tier}: factor {hud_factor(tier)} is not a multiple of 1/1024")
    return int(q)


_REG = {"eax": 0, "ecx": 1, "edx": 2, "ebx": 3, "esp": 4, "ebp": 5, "esi": 6, "edi": 7}


def _emit_radar_scale(a, reg, tag):
    """reg = sc(reg, f) for the radar's tier (unchanged at tier 0). Flags clobbered."""
    r = _REG[reg]
    for t in HUD_TIERS:
        a.emit("833d", RADAR_TIER_STATE)
        a.emit(f"{t:02x}")                      # cmp dword [radar tier],t
        a.jcc8(0x75, f"{tag}_n{t}")
        a.emit("69" + f"{0xC0 | r << 3 | r:02x}", radar_q10(t))   # imul reg,reg,q
        a.jcc8(0xEB, f"{tag}_q")
        a.label(f"{tag}_n{t}")
    a.jcc8(0xEB, f"{tag}_end")                  # tier 0: as it is
    a.label(f"{tag}_q")
    a.emit("81" + f"{0xC0 | r:02x}", 512)       # add reg,512
    a.emit("c1" + f"{0xF8 | r:02x}" + "0a")     # sar reg,10
    a.label(f"{tag}_end")


def _emit_max(a, dst, src):
    """dst = max(dst, src), signed."""
    d, s = _REG[dst], _REG[src]
    a.emit("3b" + f"{0xC0 | d << 3 | s:02x}")   # cmp dst,src
    a.emit("7d02")                              # jge +2
    a.emit("8b" + f"{0xC0 | d << 3 | s:02x}")   # mov dst,src


def build_hud_radar(va, e20, sn, item):
    """The radar's stubs at va. e20: Task 6's tier lookup (the 0x417C20
    entry); sn, item: the geometry stubs' scaled_name helper and Image
    wrapper. Returns (code, {site VA: entry VA})."""
    a = _Asm(va)
    for name, at in (("e20", e20), ("scaled_name", sn), ("item", item)):
        a.labels[name] = at - va                # outside labels, for rel32 calls

    def const_site(label, orig, resume, scaled):
        """Tier 0 replays orig; the radar's tier its scaled(f) bytes."""
        a.label(label)
        for t in HUD_TIERS:
            a.emit("833d", RADAR_TIER_STATE)
            a.emit(f"{t:02x}")
            a.jcc8(0x74, f"{label}_{t}")
        a.emit(orig.hex())
        _jabs(a, "e9", resume)
        for t in HUD_TIERS:
            a.label(f"{label}_{t}")
            a.emit(scaled(hud_factor(t)).hex())
            _jabs(a, "e9", resume)

    # -- the create's entry (thiscall gui, x, y, name; ret 0xC) -------------
    a.label("create")
    a.emit("a1", HUD_TIER_STATE)                # mov eax,[tier]
    a.emit("a3", RADAR_TIER_STATE)              # the radar's tier
    a.emit("8b442404" "a3", RADAR_POSX_STATE)   # stock x
    a.emit("8b442408" "a3", RADAR_POSY_STATE)   # stock y
    a.emit("56" "57")                           # push esi/edi
    a.emit("8b742414")                          # mov esi,[esp+0x14]  the name
    a.emit("bf", RADAR_NAME_STATE)              # mov edi,name copy
    a.emit("8325", RADAR_VALID_STATE)
    a.emit("00")                                # valid = 0
    a.emit("3bf7")                              # cmp esi,edi: the re-create's own copy
    a.jcc8(0x74, "cr_whole")
    a.emit("51" "b9", RADAR_NAME_LEN)           # push ecx; mov ecx,32
    a.label("cr_copy")
    a.emit("ac" "aa" "84c0")                    # lodsb; stosb; test al,al
    a.jcc8(0x74, "cr_copied")
    a.jcc8(0xE2, "cr_copy")                     # loop
    a.emit("c605", RADAR_NAME_STATE + RADAR_NAME_LEN - 1)
    a.emit("00")                                # too long: cut, and never re-create
    a.emit("59")
    a.jcc8(0xEB, "cr_named")
    a.label("cr_copied")
    a.emit("59")                                # pop ecx
    a.label("cr_whole")
    a.emit("c705", RADAR_VALID_STATE, 1)
    a.label("cr_named")
    a.emit("5f" "5e")                           # pop edi/esi
    for k, arg in enumerate((4, 8)):            # the position, scaled
        a.emit(f"8b4424{arg:02x}")              # mov eax,[esp+arg]
        _emit_radar_scale(a, "eax", f"cr_pos{k}")
        a.emit(f"894424{arg:02x}")              # mov [esp+arg],eax
    a.emit(RADAR_CREATE_ORIG.hex())             # mov eax,fs:[0]
    _jabs(a, "e9", RADAR_CREATE_RESUME)

    # -- offsets in the create ---------------------------------------------
    const_site("img", RADAR_IMAGE_ORIG, RADAR_IMAGE_RESUME, lambda f: (
        bytes.fromhex("8d8d") + _i32(hud_sc(RADAR_IMAGE_DX, f)) + bytes.fromhex("890a")
        + bytes.fromhex("8d8b") + _i32(hud_sc(RADAR_IMAGE_DY, f)) + bytes.fromhex("894a04")))
    const_site("btn", RADAR_BUTTON_ORIG, RADAR_BUTTON_RESUME, lambda f: (
        bytes.fromhex("81c3") + _i32(hud_sc(RADAR_BUTTON_DX, f))
        + bytes.fromhex("81c7") + _i32(hud_sc(RADAR_BUTTON_DX, f))))

    # -- the create's button: Button::Button's 5th argument is its picture --
    _emit_name_wrapper(a, "button", BUTTON_CTOR_VA, 8, 5)

    # -- the create's end: size the surface to everything drawn into it ------
    # esi = the GUI. Tier 0: the frame's size (the start-up size). Otherwise
    # the largest of: both frames at (0, 0), the picture, the button, and the
    # other button picture at the button's origin, all relative to (x, y).
    a.label("end")
    a.emit("60")                                # pushad
    a.emit("8b8604010000")                      # mov eax,[esi+0x104]  the frame
    _call_label(a, "dims")
    a.emit("8bf9" "8bea")                       # edi = w, ebp = h
    a.emit("833d", RADAR_TIER_STATE)
    a.emit("00")
    a.jcc32(0x74, "end_resize")
    a.emit("ff35", RADAR_UP_FRAME_CELL)         # the other frame (collapsed)
    a.emit("8b0d", SPRITE_ARCHIVE_PTR)
    _jcc_label32(a, "e8", "e20")
    a.emit("50")                                # keep the instance
    _call_label(a, "dims")
    _emit_max(a, "edi", "ecx")
    _emit_max(a, "ebp", "edx")
    a.emit("8b0d", SPRITE_ARCHIVE_PTR)          # its instance is on the stack
    a.call(RELEASE_VA)
    a.emit("8b86fc000000")                      # mov eax,[esi+0xFC]  the picture
    a.emit("85c0")
    a.jcc8(0x74, "end_button")
    a.emit("8b480c" "2b8ee8000000")             # ecx = x2 - x
    a.emit("8b5010" "2b96ec000000")             # edx = y2 - y
    _emit_max(a, "edi", "ecx")
    _emit_max(a, "ebp", "edx")
    a.label("end_button")
    a.emit("8b9e00010000")                      # mov ebx,[esi+0x100]  the button
    a.emit("85db")
    a.jcc8(0x74, "end_resize")
    a.emit("8b4b0c" "2b8ee8000000")             # ecx = x2 - x
    a.emit("8b5310" "2b96ec000000")             # edx = y2 - y
    _emit_max(a, "edi", "ecx")
    _emit_max(a, "ebp", "edx")
    a.emit("ff35", RADAR_DOWN_BUTTON_CELL)      # the other picture at its origin
    a.emit("8b0d", SPRITE_ARCHIVE_PTR)
    _jcc_label32(a, "e8", "e20")
    a.emit("50")
    _call_label(a, "dims")
    a.emit("034b04" "2b8ee8000000")             # ecx += x1 - x
    a.emit("035308" "2b96ec000000")             # edx += y1 - y
    _emit_max(a, "edi", "ecx")
    _emit_max(a, "ebp", "edx")
    a.emit("8b0d", SPRITE_ARCHIVE_PTR)
    a.call(RELEASE_VA)
    a.label("end_resize")
    a.emit("55" "57" "ffb6b0000000")            # push h; push w; push [esi+0xB0]
    a.emit("8b0e")                              # mov ecx,[esi]  the display
    a.call(RESIZE_SURFACE_VA)                   # al = 0 when the size is unchanged
    a.emit("84c0")
    a.jcc8(0x74, "end_done")
    a.emit("ffb6b0000000" "8b0e")               # a new size: clear it, as start-up does
    a.call(SURFACE_CLEAR_VA)
    a.label("end_done")
    a.emit("61")                                # popad
    a.emit(RADAR_END_ORIG.hex())
    _jabs(a, "e9", RADAR_END_RESUME)
    a.label("dims")                             # eax = a sprite instance
    a.emit("8b4830" "8b490c" "8b5010" "8b0c91")   # its frame record
    a.emit("0fb75110")                          # movzx edx,word [ecx+0x10]  height
    a.emit("0fb7490e")                          # movzx ecx,word [ecx+0xE]   width
    a.emit("c3")

    # -- the toggle, at the radar's tier ------------------------------------
    a.label("toggle")
    a.emit("ff35", HUD_TIER_STATE)              # push [tier]
    a.emit("ff35", RADAR_TIER_STATE)
    a.emit("8f05", HUD_TIER_STATE)              # tier = the radar's
    _call_label(a, "toggle_body")
    a.emit("8f05", HUD_TIER_STATE)              # pop [tier]
    a.emit("c3")
    a.label("toggle_body")
    a.emit(RADAR_TOGGLE_ORIG.hex())             # push esi; mov esi,ecx; mov al,[esi+0xF8]
    _jabs(a, "e9", RADAR_TOGGLE_RESUME)

    # -- every GUI load: re-create the radar when the tier changed -----------
    a.label("reload")
    a.emit("56" "8bf1")                         # push esi; mov esi,ecx  the GUI
    a.call(PROGRESS_LOAD_VA)                    # the call it replaces
    a.emit("a1", HUD_TIER_STATE)
    a.emit("3b05", RADAR_TIER_STATE)            # the radar's tier already?
    a.jcc8(0x74, "rl_out")
    a.emit("833d", SIM_PTR)
    a.emit("00")                                # no game running
    a.jcc8(0x74, "rl_out")
    a.emit("83befc00000000")                    # no radar
    a.jcc8(0x74, "rl_out")
    a.emit("833d", RADAR_VALID_STATE)
    a.emit("00")
    a.jcc8(0x74, "rl_out")
    a.emit("0fb686f9000000" "50")               # push the expanded flag
    a.emit("0fb686f8000000" "50")               # push the shown flag
    a.emit("68", RADAR_NAME_STATE)              # push name
    a.emit("ff35", RADAR_POSY_STATE)
    a.emit("ff35", RADAR_POSX_STATE)
    a.emit("8bce")                              # mov ecx,esi
    a.call(RADAR_CREATE_VA)                     # through its hooked entry
    # the create sets +0xF8..+0xFA to 1. The toggle does nothing while the
    # radar is hidden (+0xF8 == 0), so collapse first, then hide it again:
    # photo mode (0x004A63B0) hides the radar with +0xF8 = 0
    a.emit("807c240400")                        # cmp byte [esp+4],0: expanded?
    a.jcc8(0x75, "rl_shown")
    a.emit("8bce")
    a.call(RADAR_TOGGLE_VA)                     # collapse it again
    a.label("rl_shown")
    a.emit("58" "8886f8000000")                 # pop eax; mov [esi+0xF8],al
    a.emit("58")                                # drop the expanded flag
    a.label("rl_out")
    a.emit("5e" "c3")

    # -- the dots: drawn on the screen, esi = the GUI -----------------------
    # a building's footprint: ecx = A, edi = B, scaled (as they are at tier 0)
    a.label("footprint")
    _emit_radar_scale(a, "ecx", "fp_a")
    _emit_radar_scale(a, "edi", "fp_b")
    a.emit(RADAR_FOOTPRINT_ORIG.hex())
    _jabs(a, "e9", RADAR_FOOTPRINT_RESUME)

    # clip: the rect at ebx to the picture's rect. Keeps ecx.
    a.label("clip")
    a.emit("8bbefc000000")                      # mov edi,[esi+0xFC]
    a.emit("85ff")
    a.jcc8(0x74, "clip_out")
    for slot, (lo, cmp_) in enumerate(((0x0, "7d"), (0x4, "7d"), (0x8, "7e"), (0xC, "7e"))):
        a.emit(f"8b43{lo:02x}")                 # mov eax,[ebx+lo]
        a.emit(f"3b47{lo + 4:02x}")             # cmp eax,[edi+4+lo]
        a.emit(cmp_ + "06")                     # jge / jle: inside, skip 6 bytes
        a.emit(f"8b47{lo + 4:02x}")             # mov eax,[edi+4+lo]
        a.emit(f"8943{lo:02x}")                 # mov [ebx+lo],eax
    a.label("clip_out")
    a.emit("c3")

    # FillRect(rect*, colour): w' = sc(w), centred, clipped
    a.label("fill")
    a.emit("833d", RADAR_TIER_STATE)
    a.emit("00")
    _jabs(a, "0f84", FILL_RECT_VA)              # tier 0: the call as it was
    a.emit("50" "52" "53" "57")                 # push eax/edx/ebx/edi
    a.emit("8b5c2414")                          # mov ebx,[esp+0x14]  the rect
    for k, (lo, hi) in enumerate(((0, 8), (4, 0xC))):
        a.emit(f"8b43{hi:02x}" f"2b43{lo:02x}")   # eax = w
        a.emit("8bd0")                          # edx = w
        _emit_radar_scale(a, "edx", f"fill{k}")   # edx = sc(w)
        a.emit("2bc2" "d1f8")                   # eax = (w - w') >> 1
        a.emit(f"0143{lo:02x}")                 # lo += it
        a.emit(f"8b43{lo:02x}" "03c2" f"8943{hi:02x}")   # hi = lo + w'
    _call_label(a, "clip")
    a.emit("5f" "5b" "5a" "58")
    _jabs(a, "e9", FILL_RECT_VA)

    # PutPixel(x, y, colour) -> FillRect of sc(1) square, centred, clipped
    a.label("pixel")
    a.emit("833d", RADAR_TIER_STATE)
    a.emit("00")
    _jabs(a, "0f84", PUT_PIXEL_VA)
    a.emit("53" "57" "50" "52")                 # push ebx/edi/eax/edx
    a.emit("83ec10" "8bdc")                     # sub esp,16; mov ebx,esp  the rect
    _emit_tier_mov(a, "edx", lambda f: hud_sc(1, f), "px_n", state=RADAR_TIER_STATE)
    a.emit("8d7aff" "d1ff")                     # edi = (n - 1) >> 1
    for lo, arg in ((0, 0x24), (4, 0x28)):
        a.emit(f"8b4424{arg:02x}" "2bc7")       # eax = x|y - (n - 1) / 2
        a.emit(f"8943{lo:02x}" "03c2" f"8943{lo + 8:02x}")
    _call_label(a, "clip")
    a.emit("ff74242c" "53")                     # push colour; push rect
    a.call(FILL_RECT_VA)                        # ecx: the display, kept
    a.emit("83c410" "5a" "58" "5f" "5b")
    a.emit("c20c00")

    code = a.bytes()
    L = a.labels
    entries = {RADAR_CREATE_VA: va + L["create"], RADAR_FRAME_CALL: e20,
               RADAR_IMAGE_SITE: va + L["img"], RADAR_IMAGE_CALL: item,
               RADAR_BUTTON_SITE: va + L["btn"], RADAR_BUTTON_CALL: va + L["button"],
               RADAR_END_SITE: va + L["end"], RADAR_TOGGLE_VA: va + L["toggle"],
               RADAR_RELOAD_CALL: va + L["reload"],
               RADAR_FOOTPRINT_SITE: va + L["footprint"]}
    for site in RADAR_TOGGLE_LOOKUPS:
        entries[site] = e20
    for site in RADAR_FILL_CALLS:
        entries[site] = va + L["fill"]
    for site in RADAR_PIXEL_CALLS:
        entries[site] = va + L["pixel"]
    # the Button::Button name wrapper, for the child widgets (apply_hud_controls)
    entries["button"] = va + L["button"]
    return code, entries


def apply_hud_radar(data):
    """The radar hooks above. Needs apply_hud_geometry first (its .hudsc, the
    lookup and the name helpers). Raises ValueError, writing nothing, if any
    site does not hold its pristine bytes. Returns the bytes of .hudsc used."""
    sec = _find_section(data, HUDSC_NAME)
    if sec is None:
        raise ValueError("no .hudsc section (apply_hud_pictures first)")
    sec_off, sec_va, sec_len = sec
    e20, _, _ = build_hud_lookup_stub(sec_va)
    geo, gent = build_hud_geometry(sec_va + HUDSC_PICTURES_END, e20)
    o = sec_off + HUDSC_PICTURES_END
    if bytes(data[o:o + len(geo)]) != geo:
        raise ValueError("no geometry stubs in .hudsc (apply_hud_geometry first)")
    if sec_len < HUDSC_RADAR_END:
        raise ValueError(f".hudsc is {sec_len} bytes, the radar slot ends at "
                         f"{HUDSC_RADAR_END}")
    for off, orig, what in HUD_RADAR_SITES:
        if bytes(data[off:off + len(orig)]) != orig:
            raise ValueError(f"0x{off + 0x400000:08X} ({what}) does not hold its "
                             "pristine bytes")
    if any(data[sec_off + HUDSC_GEOMETRY_END:sec_off + HUDSC_RADAR_END]):
        raise ValueError(".hudsc's radar slot is not all zeros")
    tail = data_tail_padding(data)
    lo = wide_state_va(data) + ST_SIZE
    if (tail is None or RADAR_TIER_STATE < lo
            or RADAR_NAME_STATE + RADAR_NAME_LEN > HUD_TIER_STATE
            or HUD_TIER_STATE + 8 > tail[0] + tail[1]):
        raise ValueError("the radar's state is outside .data's free tail")

    code_va = sec_va + HUDSC_GEOMETRY_END
    code, entries = build_hud_radar(code_va, e20, gent["scaled_name"], gent["item"])
    if len(code) > HUDSC_RADAR_END - HUDSC_GEOMETRY_END:
        raise ValueError(f"radar stubs are {len(code)} bytes, slot holds "
                         f"{HUDSC_RADAR_END - HUDSC_GEOMETRY_END}")

    o = sec_off + HUDSC_GEOMETRY_END
    data[o:o + len(code)] = code
    for off, orig, what in HUD_RADAR_SITES:
        va = off + 0x400000
        if orig[0] == 0xE8:                     # a call: re-point it
            data[off:off + 5] = _call_bytes(va, entries[va])
        else:                                   # jmp to the stub, then nops
            data[off:off + len(orig)] = (b"\xe9" + _rel32(entries[va], va + 5)
                                         + b"\x90" * (len(orig) - 5))
        print(f"  0x{off:06X}  {what}")
    print(f"  {len(code)} bytes of radar stubs at 0x{code_va:08X} (.hudsc); its "
          f"state at 0x{RADAR_TIER_STATE:08X} (.data tail)")
    return len(code)


# --------------------------------------------------------------------------
# THE CONTROLS THE EXE BUILDS INSIDE WIDGETS follow the tier (--hud-scale,
# Task 11). docs/reference/hud.md, "Exe-built controls"; the tests are
# tests/test_hud_controls.py.
#
# The tier scripts scale every widget's rect, but some widgets build their
# small controls themselves, from stock sprite names and stock pixel offsets:
#   - ComboBox (0x004A3360): its arrow, a Button of UI3_combobox_button[_w|_b]
#     (names in a table at 0x005BAEBC) at x2 - the arrow's width; its text
#     area, a Panel (style 1) to the arrow's left; the drop-down list, a
#     Panel (style 2 below, 3 above) of rows 2 x the font size, with a
#     scrollbar at x2 - 15 when the items do not fit;
#   - the scrollbar (0x004B4EE0, Table / ListBox / the drop-down): Buttons of
#     UI3_scrollbar_up/down (sized by a lookup), a track Panel (style 4,
#     UI3_scrollbar_back caps) and a thumb Panel (style 5,
#     UI3_SCROLLBAR_SLIDER caps) at x1 + 1 .. x1 + 13, at least 6 high;
#   - Slider (0x004B5B00): a track Panel (style 6) at y1 + 5, 3 high, and an
#     Image of UI3_slider_button (7 x 13) at the centre - 5, dragged up to x2 - 7;
#   - NumberAdjust (0x004C5E00, also every NUMADJ_ table cell): Images of
#     UI3_field_n_left (and _right) and Buttons of UI3_dec_flat / inc_flat at
#     x1 + 33 (+ 24), + 10; its value text boxes 23 x 13 (and 15 x 13);
#   - Table row cells (0x004B7250): Buttons of UI3_ob_goto, UI3_dec_flat and
#     UI3_inc_flat; a FILTER_ cell's bar 13 high;
#   - the MP3 playlist (0x004C2D90), the ticker history (0x004C8820) and
#     the load / save lists (0x004E4F00..0x004E5354): ListBox cells in
#     columns at stock x / widths, UI3_mp3_icon_* Images and the
#     UI3_bar_message_goto Button.
# The Panel class (0x004C73D0, vtable 0x004F4B60) draws its styles
# procedurally, from 1-px lines and fills at stock offsets
# (0x004C7990..0x004C8247). At 15/20 each style runs a replacement instead:
# the same stripes as bands [sc(r), sc(r + 1)) of the stock row/column r,
# from a table built here (PANEL_OPS), with its caps looked up by the tier
# lookup. Everything else is the patterns of the tasks before: the tier
# lookup (Task 6) for a size the code reads from a sprite, the Button /
# Image name wrappers (Tasks 7 and 9) for a child's picture, and constant
# sites for the offsets. A child built at tier t holds its tier's sizes. The
# code that runs after the build (draws, SetRange, the drop-down's open, a
# drag) uses the widget's recorded build tier, not the tier of the moment:
# see BUILD-TIER CONSISTENCY below.
HUDSC_CONTROLS_END = 0x3C00          # .hudsc: Task 11's code, HUDSC_RADAR_END..here
COLOUR_VA = 0x00411A60               # thiscall display (a, b, c) -> colour, ret 0xC
TEXTAREA_CAPS = 0x005BAEE0           # .bss: the text area's caps by style (0x004C73A0)
SCROLL_SLIDER_CELL = 0x00581670      # -> "UI3_SCROLLBAR_SLIDER" (the thumb's caps)
SCROLL_BACK_CELL = 0x00581674        # -> "UI3_scrollbar_back"   (the track's caps)

# Calls handed a sprite size: re-pointed at Task 6's tier lookup.
HUD_CONTROL_LOOKUPS = [
    (0x004A359A, "ComboBox: the arrow's width, for its x (x2 - w)"),
    (0x004B4F67, "scrollbar: the arrow's size, for the track and the buttons"),
]
# Calls handed a stock sprite name: (VA, constructor, what). Button::Button
# through the radar's name wrapper, Image::Image through the palette's.
HUD_CONTROL_NAMED = [
    (0x004A3625, BUTTON_CTOR_VA, "ComboBox: the arrow"),
    (0x004B5035, BUTTON_CTOR_VA, "scrollbar: the up arrow"),
    (0x004B509F, BUTTON_CTOR_VA, "scrollbar: the down arrow"),
    (0x004B75CD, BUTTON_CTOR_VA, "Table cell GOTO: ob_goto"),
    (0x004B7675, BUTTON_CTOR_VA, "Table cell GOTO_THOUGHT: ob_goto"),
    (0x004B771D, BUTTON_CTOR_VA, "Table cell GOTO_HOME: ob_goto"),
    (0x004B77C5, BUTTON_CTOR_VA, "Table cell STAFF_HOUR_DEC: dec_flat"),
    (0x004B786D, BUTTON_CTOR_VA, "Table cell STAFF_HOUR_INC: inc_flat"),
    (0x004C5FA0, BUTTON_CTOR_VA, "NumberAdjust: dec_flat"),
    (0x004C6018, BUTTON_CTOR_VA, "NumberAdjust: inc_flat"),
    (0x004C4FF3, BUTTON_CTOR_VA, "ticker history: the goto button"),
    (0x004C5ECA, IMAGE_CTOR_VA, "NumberAdjust: field_n_left"),
    (0x004C5F28, IMAGE_CTOR_VA, "NumberAdjust: field_n_right"),
    (0x004B5C0B, IMAGE_CTOR_VA, "Slider: the thumb"),
    (0x004C4DA4, IMAGE_CTOR_VA, "MP3 playlist: a cell's icon"),
]


def _i8b(v):
    return struct.pack("<b", v).hex()


def _i32b(v):
    return struct.pack("<i", v).hex()


# Constants in place, as HUD_CONST_SITES: (VA, original bytes, resume VA,
# bytes for scale f, what). tests/test_hud_controls.py checks that no branch
# lands inside one and that none holds a branch leaving it.
HUD_CONTROL_CONST_SITES = [
    # ComboBox: its text, the drop-down's rows, frame and scrollbar
    (0x004A4665, bytes.fromhex("83c006" "50" "8bcf"), 0x004A466B,
     lambda f: bytes.fromhex("83c0" + _i8b(hud_sc(6, f)) + "50" "8bcf"),
     "ComboBox: its text at x1 + 6"),
    (0x004A4677, bytes.fromhex("6a01" "6a00" "8bcf"), 0x004A467D,
     lambda f: bytes.fromhex("6a" + _i8b(hud_sc(1, f)) + "6a00" "8bcf"),
     "ComboBox: its text at y + 1"),
    (0x004A479A, bytes.fromhex("83c202" "50" "89542430"), 0x004A47A2,
     lambda f: bytes.fromhex("83c2" + _i8b(hud_sc(2, f)) + "50" "89542430"),
     "ComboBox list: the highlighted row from x1 + 2"),
    (0x004A47AD, bytes.fromhex("83e902" "894c2434"), 0x004A47B4,
     lambda f: bytes.fromhex("83e9" + _i8b(hud_sc(2, f)) + "894c2434"),
     "ComboBox list: the highlighted row to x2 - 2"),
    (0x004A481C, bytes.fromhex("6a01" "6a04" "8bcf"), 0x004A4822,
     lambda f: bytes.fromhex("6a" + _i8b(hud_sc(1, f)) + "6a" + _i8b(hud_sc(4, f)) + "8bcf"),
     "ComboBox list: the highlighted row's text at (4, 1)"),
    (0x004A4872, bytes.fromhex("6a01" "6a04" "8bcf"), 0x004A4878,
     lambda f: bytes.fromhex("6a" + _i8b(hud_sc(1, f)) + "6a" + _i8b(hud_sc(4, f)) + "8bcf"),
     "ComboBox list: a row's text at (4, 1)"),
    (0x004A4108, bytes.fromhex("8d44245c" "50" "83ed0f"), 0x004A4110,
     lambda f: bytes.fromhex("8d44245c" "50" "83ed" + _i8b(hud_sc(15, f))),
     "ComboBox list: its scrollbar at x2 - 15"),
    (0x004A41F3, bytes.fromhex("6a50" "8d7c1a02"), 0x004A41F9,
     lambda f: bytes.fromhex("6a50" "8d7c1a" + _i8b(hud_sc(2, f))),
     "ComboBox list (below): its frame the rows + 2 high"),
    (0x004A4240, bytes.fromhex("6a50" "83ef02"), 0x004A4245,
     lambda f: bytes.fromhex("6a50" "83ef" + _i8b(hud_sc(2, f))),
     "ComboBox list (above): its frame the rows + 2 high"),
    (0x004A4991, bytes.fromhex("83ee08" "85c0" "7403" "83ee0f"), 0x004A499B,
     lambda f: bytes.fromhex("83ee" + _i8b(hud_sc(8, f)) + "85c0" "7403"
                             "83ee" + _i8b(hud_sc(15, f))),
     "ComboBox list: a separator 8 narrower (and 15 with a scrollbar)"),
    (0x004A49AD, bytes.fromhex("83c004" "8944240c"), 0x004A49B4,
     lambda f: bytes.fromhex("83c0" + _i8b(hud_sc(4, f)) + "8944240c"),
     "ComboBox list: a separator at x + 4"),
    (0x004A49D2, bytes.fromhex("c744242402000000"), 0x004A49DA,
     lambda f: bytes.fromhex("c7442424" + _i32b(hud_sc(2, f))),
     "ComboBox list: a separator 2 high"),
    # the scrollbar's thumb
    (0x004B50B8, bytes.fromhex("47" "8d570c" "6a50"), 0x004B50BE,
     lambda f: bytes.fromhex("83c7" + _i8b(hud_sc(1, f))
                             + "8d57" + _i8b(hud_sc(13, f) - hud_sc(1, f)) + "6a50"),
     "scrollbar: the thumb from x1 + 1 to x1 + 13"),
    (0x004B5923, bytes.fromhex("83f806" "894674"), 0x004B5929,
     lambda f: bytes.fromhex("83f8" + _i8b(2 * hud_sc(3, f)) + "894674"),
     "scrollbar: the thumb at least 6 high (its two 3-px caps)"),
    (0x004B592B, bytes.fromhex("b906000000" "2bc8" "894e70" "c7467406000000"), 0x004B593C,
     lambda f: bytes.fromhex("b9" + _i32b(2 * hud_sc(3, f)) + "2bc8" "894e70"
                             "c74674" + _i32b(2 * hud_sc(3, f))),
     "scrollbar: the thumb at least 6 high (its two 3-px caps)"),
    # Slider
    (0x004B5B5A, bytes.fromhex("83c605" "8d5603"), 0x004B5B60,
     lambda f: bytes.fromhex("83c6" + _i8b(hud_sc(5, f)) + "8d56" + _i8b(hud_sc(3, f))),
     "Slider: its track at y1 + 5, 3 high"),
    (0x004B5BC4, bytes.fromhex("8d7c01fb" "8d4707"), 0x004B5BCB,
     lambda f: bytes.fromhex("8d7c01" + _i8b(-hud_sc(5, f)) + "8d47" + _i8b(hud_sc(7, f))),
     "Slider: its thumb at the centre - 5, 7 wide"),
    (0x004B5BD2, bytes.fromhex("8d5e0d" "89442440"), 0x004B5BD9,
     lambda f: bytes.fromhex("8d5e" + _i8b(hud_sc(13, f)) + "89442440"),
     "Slider: its thumb 13 high"),
    (0x004B5DCA, bytes.fromhex("83c0f9" "3bf8"), 0x004B5DCF,
     lambda f: bytes.fromhex("83c0" + _i8b(-hud_sc(7, f)) + "3bf8"),
     "Slider: a drag stops at x2 - 7 (the thumb's width)"),
    # NumberAdjust
    (0x004C5EE5, bytes.fromhex("83c621" "83f801"), 0x004C5EEB,
     lambda f: bytes.fromhex("83c6" + _i8b(hud_sc(33, f)) + "83f801"),
     "NumberAdjust: the next child at x1 + 33"),
    (0x004C5EED, bytes.fromhex("6a68" "8d7e11"), 0x004C5EF2,
     lambda f: bytes.fromhex("6a68" "8d7e" + _i8b(hud_sc(17, f))),
     "NumberAdjust: field_n_right's box 17 wide"),
    (0x004C5F43, bytes.fromhex("83c618" "3bc3"), 0x004C5F48,
     lambda f: bytes.fromhex("83c6" + _i8b(hud_sc(24, f)) + "3bc3"),
     "NumberAdjust: after field_n_right, + 24"),
    (0x004C5F53, bytes.fromhex("6880000000" "8d7e08"), 0x004C5F5B,
     lambda f: bytes.fromhex("6880000000" "8d7e" + _i8b(hud_sc(8, f))),
     "NumberAdjust: the dec button's box 8 wide"),
    (0x004C5FC8, bytes.fromhex("83c60a" "6880000000" "8d7e08"), 0x004C5FD3,
     lambda f: bytes.fromhex("83c6" + _i8b(hud_sc(10, f)) + "6880000000"
                             "8d7e" + _i8b(hud_sc(8, f))),
     "NumberAdjust: the inc button 10 to the right, its box 8 wide"),
    (0x004C655B, bytes.fromhex("6a0d" "6a17" "55"), 0x004C6560,
     lambda f: bytes.fromhex("6a" + _i8b(hud_sc(13, f)) + "6a" + _i8b(hud_sc(23, f)) + "55"),
     "NumberAdjust: the value's text box 23 x 13"),
    (0x004C65B1, bytes.fromhex("6a0d" "6a17" "83c502" "55" "83c309" "53"), 0x004C65BD,
     lambda f: bytes.fromhex("6a" + _i8b(hud_sc(13, f)) + "6a" + _i8b(hud_sc(23, f))
                             + "83c5" + _i8b(hud_sc(2, f)) + "55"
                             + "83c3" + _i8b(hud_sc(9, f)) + "53"),
     "NumberAdjust: the second text box at (x + 9, y + 2), 23 x 13"),
    (0x004C6616, bytes.fromhex("6a0d" "6a0f" "51" "50"), 0x004C661C,
     lambda f: bytes.fromhex("6a" + _i8b(hud_sc(13, f)) + "6a" + _i8b(hud_sc(15, f)) + "5150"),
     "NumberAdjust: field_n_right's text box 15 x 13"),
    # Table cells
    (0x004B64E2, bytes.fromhex("8d570d" "894c2424"), 0x004B64E9,
     lambda f: bytes.fromhex("8d57" + _i8b(hud_sc(13, f)) + "894c2424"),
     "Table FILTER_ cell: its bar 13 high"),
    # The ListBox columns the exe fills: SetCell (0x004C4780 / 0x004C4A40:
    # row, x, w, an unused 15, ...) and SetIcon (0x004C4CF0: row, x, name).
    # A column's edges scale, x' = sc(x) and w' = sc(x + w) - sc(x), so it
    # ends where the scaled list's stock edge is.
    # the MP3 playlist (PlayList, 318 wide): title 0..240, icons at 240 / 255,
    # the time 285..320
    (0x004C2E67, bytes.fromhex("6a0f" "68f0000000"), 0x004C2E6E,
     lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(240, f))),
     "MP3 playlist: the title 240 wide"),
    (0x004C2E80, bytes.fromhex("68f0000000" "57"), 0x004C2E86,
     lambda f: bytes.fromhex("68" + _i32b(hud_sc(240, f)) + "57"),
     "MP3 playlist: the repeat icon at x 240"),
    (0x004C2E99, bytes.fromhex("6a0f" "68f0000000"), 0x004C2EA0,
     lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(240, f))),
     "MP3 playlist: the title 240 wide"),
    (0x004C2ECE, bytes.fromhex("68ff000000" "57"), 0x004C2ED4,
     lambda f: bytes.fromhex("68" + _i32b(hud_sc(255, f)) + "57"),
     "MP3 playlist: the sun / moon icon at x 255"),
    (0x004C2F3E, bytes.fromhex("6a0f" "6a23" "681d010000"), 0x004C2F47,
     lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(320, f) - hud_sc(285, f))
                             + "68" + _i32b(hud_sc(285, f))),
     "MP3 playlist: the time at x 285, 35 wide"),
    # the ticker history (TickerListBox800, 434 wide; the 640 list is tier 0):
    # the text 5..405, the goto button at 410
    (0x004C8848, bytes.fromhex("bd90010000" "c74424109a010000"), 0x004C8855,
     lambda f: bytes.fromhex("bd" + _i32b(hud_sc(405, f) - hud_sc(5, f))
                             + "c7442410" + _i32b(hud_sc(410, f))),
     "ticker history: the text 400 wide, the goto button at x 410"),
    (0x004C8913, bytes.fromhex("6a0f" "55" "6a05" "50"), 0x004C8919,
     lambda f: bytes.fromhex("6a0f" "55" "6a" + _i8b(hud_sc(5, f)) + "50"),
     "ticker history: the text at x 5"),
    # the load / save lists (Load/SaveListBox, 505 wide): the empty slot
    # 0..260, the name 0..300, the date 279..385, the time 390..505; the
    # save's details (LoadInfoBox), five rows 0..350
    (0x004E4F34, bytes.fromhex("6a0f" "6804010000"), 0x004E4F3B,
     lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(260, f))),
     "save list: an empty slot 260 wide"),
    (0x004E500C, bytes.fromhex("6a0f" "682c010000"), 0x004E5013,
     lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(300, f))),
     "load / save list: the name 300 wide"),
    (0x004E5057, bytes.fromhex("6a0f" "6a6a" "6817010000"), 0x004E5060,
     lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(385, f) - hud_sc(279, f))
                             + "68" + _i32b(hud_sc(279, f))),
     "load / save list: the date at x 279, 106 wide"),
    (0x004E50C4, bytes.fromhex("6a0f" "6a73" "6886010000"), 0x004E50CD,
     lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(505, f) - hud_sc(390, f))
                             + "68" + _i32b(hud_sc(390, f))),
     "load / save list: the time at x 390, 115 wide"),
] + [(va, bytes.fromhex("6a0f" "685e010000"), va + 7,
      lambda f: bytes.fromhex("6a0f" "68" + _i32b(hud_sc(350, f))),
      f"save details: row {k} 350 wide")
     for k, va in enumerate((0x004E518F, 0x004E5256, 0x004E5296, 0x004E52FD, 0x004E5338))]

# The Panel's procedural styles: (entry VA, the bytes the jmp replaces).
# Each is cdecl (rect *, [style 1: the text area's style]).
PANEL_STYLE_SITES = {
    1: (0x004C7F50, bytes.fromhex("83ec10" "8b442418")),   # ComboBox text area
    2: (0x004C7990, bytes.fromhex("83ec10" "53" "56")),    # drop-down list, below
    3: (0x004C7A70, bytes.fromhex("83ec10" "53" "56")),    # drop-down list, above
    4: (0x004C7D20, bytes.fromhex("83ec10" "8b442414")),   # scrollbar track
    5: (0x004C7B50, bytes.fromhex("83ec18" "a170165800")),  # scrollbar thumb
    6: (0x004C7EC0, bytes.fromhex("8b442404" "53")),       # Slider track
    7: (0x004C8150, bytes.fromhex("83ec10" "53" "56")),    # tooltip box
}

# Each style's stripes, in the stock order: (colour, x0, y0, x1, y1), a
# FillRect [x0, x1) x [y0, y1) in the colour (the three arguments of
# 0x00411A60). A coordinate is (anchor, stock offset, raw offset): anchor +
# sc(stock) + raw. Anchors: the rect, and A / B, the edges a style's caps
# leave (style 1: A = x1 + the cap's width; style 5: A = y1 + the cap's
# height, B = A + the middle's height). A stock 1-px line at offset r is the
# band [r, r + 1), so it scales to [sc(r), sc(r + 1)); the raw +1 is a
# DrawLine's inclusive end. Read from 0x004C7990..0x004C8247.
PX1, PY1, PX2, PY2, PA, PB = range(6)


def _LINE_ROWS(c, r, x0, x1):
    """A horizontal stock line at row y1 + r, from x0 to x1."""
    return (c, x0, (PY1, r, 0), x1, (PY1, r + 1, 0))


def _COL(c, k, k2, y0, y1):
    """Stock columns x1 + k .. x1 + k2 - 1, rows y0 to y1."""
    return (c, (PX1, k, 0), y0, (PX1, k2, 0), y1)


_TRACK_LINE, _TRACK_FILL = ((PY1, 0, 0), (PY2, 0, 0)), ((PY1, 0, 0), (PY2, 0, -1))
_THUMB_LINE, _THUMB_FILL = ((PA, 0, 0), (PB, 0, 1)), ((PA, 0, 0), (PB, 0, 0))
PANEL_OPS = {
    1: [_LINE_ROWS((0x6D, 0x6B, 0x82), 0, (PA, 0, 0), (PX2, 0, 1)),
        _LINE_ROWS((0x9F, 0x9D, 0xB1), 1, (PA, 0, 0), (PX2, 0, 1)),
        _LINE_ROWS((0xD7, 0xD5, 0xE7), 2, (PA, 0, 0), (PX2, 0, 1)),
        ((0xEB, 0xE9, 0xF9), (PA, 0, 0), (PY1, 3, 0), (PX2, 0, -1), (PY1, 13, 0)),
        _LINE_ROWS((0xEE, 0xEC, 0xFA), 13, (PA, 0, 0), (PX2, 0, 1)),
        _LINE_ROWS((0xF2, 0xF0, 0xFB), 14, (PA, 0, 0), (PX2, 0, 1)),
        _LINE_ROWS((0xF3, 0xF2, 0xFB), 15, (PA, 0, 0), (PX2, 0, 1))],
    2: [((0x7A, 0x98, 0xFA), (PX1, 0, 0), (PY1, 0, 0), (PX1, 2, 0), (PY2, 0, 0)),
        ((0x7A, 0x98, 0xFA), (PX2, -2, 0), (PY1, 0, 0), (PX2, 0, 0), (PY2, 0, 0)),
        ((0x7A, 0x98, 0xFA), (PX1, 0, 0), (PY2, -2, 0), (PX2, 0, 0), (PY2, 0, 0)),
        ((0xEB, 0xE9, 0xF9), (PX1, 2, 0), (PY1, 0, 0), (PX2, -2, 0), (PY2, -2, 0))],
    3: [((0x7A, 0x98, 0xFA), (PX1, 0, 0), (PY1, 0, 0), (PX1, 2, 0), (PY2, 0, 0)),
        ((0x7A, 0x98, 0xFA), (PX2, -2, 0), (PY1, 0, 0), (PX2, 0, 0), (PY2, 0, 0)),
        ((0x7A, 0x98, 0xFA), (PX1, 0, 0), (PY1, -2, 0), (PX2, 0, 0), (PY1, 0, 0)),
        ((0xEB, 0xE9, 0xF9), (PX1, 2, 0), (PY1, 0, 0), (PX2, -2, 0), (PY2, -2, 0))],
    4: [_COL((0xB7, 0xCE, 0xFE), 0, 1, *_TRACK_LINE),
        _COL((0xB2, 0xC9, 0xFE), 1, 2, *_TRACK_LINE),
        _COL((0xA0, 0xBC, 0xFD), 2, 3, *_TRACK_LINE),
        _COL((0x93, 0xB2, 0xFD), 3, 11, *_TRACK_FILL),
        _COL((0x83, 0xA2, 0xFA), 11, 12, *_TRACK_LINE),
        _COL((0x5A, 0x7B, 0xF2), 12, 13, *_TRACK_LINE),
        _COL((0x2E, 0x51, 0xE9), 13, 14, *_TRACK_LINE)],
    5: [_COL((0x68, 0xA5, 0x7A), 0, 1, *_THUMB_LINE),
        _COL((0x42, 0x9F, 0x5A), 1, 2, *_THUMB_LINE),
        _COL((0x39, 0xB6, 0x64), 2, 3, *_THUMB_LINE),
        _COL((0x43, 0xC5, 0x73), 3, 9, *_THUMB_FILL),
        _COL((0x7A, 0xD8, 0x9E), 9, 10, *_THUMB_LINE),
        _COL((0xB3, 0xEB, 0xCB), 10, 11, *_THUMB_LINE),
        _COL((0x68, 0xA5, 0x7A), 11, 12, *_THUMB_LINE)],
    6: [_LINE_ROWS((0x25, 0x42, 0xBD), 0, (PX1, 1, 0), (PX2, -2, 1)),
        _LINE_ROWS((0x93, 0xB2, 0xFD), 1, (PX1, 1, 0), (PX2, -2, 1)),
        _LINE_ROWS((0xBB, 0xD0, 0xFF), 2, (PX1, 1, 0), (PX2, -2, 1))],
    7: [((0x7A, 0x98, 0xFA), (PX1, 0, 0), (PY1, 0, 0), (PX1, 2, 0), (PY2, 0, 0)),
        ((0x7A, 0x98, 0xFA), (PX2, -2, 0), (PY1, 0, 0), (PX2, 0, 0), (PY2, 0, 0)),
        ((0x7A, 0x98, 0xFA), (PX1, 0, 0), (PY2, -2, 0), (PX2, 0, 0), (PY2, 0, 0)),
        ((0x7A, 0x98, 0xFA), (PX1, 0, 0), (PY1, 0, 0), (PX2, 0, 0), (PY1, 2, 0)),
        ((0xEB, 0xE9, 0xF9), (PX1, 2, 0), (PY1, 2, 0), (PX2, -2, 0), (PY2, -2, 0))],
}
PANEL_OP_SIZE, PANEL_OPS_END = 12, 0xFF

# Their pictures: the arrows, buttons and caps above, and the MP3 icons. All
# in make_hud_tier.RUNTIME_SPRITES; a missing copy falls back to the stock one.
HUD_CONTROL_SPRITES = sorted([
    "ui3_bar_message_goto", "ui3_combobox_button", "ui3_combobox_button_b",
    "ui3_combobox_button_w", "ui3_combobox_textarea", "ui3_combobox_textarea_b",
    "ui3_combobox_textarea_w", "ui3_dec_flat", "ui3_field_n_left",
    "ui3_field_n_right", "ui3_inc_flat", "ui3_mp3_icon_moon",
    "ui3_mp3_icon_repeat", "ui3_mp3_icon_sun", "ui3_ob_goto",
    "ui3_scrollbar_back", "ui3_scrollbar_down", "ui3_scrollbar_slider",
    "ui3_scrollbar_up", "ui3_slider_button",
])

# BUILD-TIER CONSISTENCY. A widget's geometry is fixed when it is built,
# but some of the code above runs later (a draw, a drag, the drop-down's
# open, SetRange). If it read HUD_TIER_STATE then, a widget built at one tier
# and drawn after the tier changed (a GUI load, a resolution change) would
# draw at the other: a stock Panel drawn at 1.75x paints sc(16) rows into a
# 16-row rect, past its surface. So every widget class whose later code is
# tier-dependent records its build tier, and that code uses it:
#   - the record: operator new at each allocation of the class asks 4 more
#     bytes and writes the tier into the last 4 ([object + stock size]).
#     These allocations are the only constructor calls of the classes (every
#     direct caller of each constructor; no class derives from them);
#   - draws and SetRange run inside a scope: on entry HUD_TIER_STATE is set to
#     the object's build tier, on return it is restored. None of them can load
#     a GUI script (they draw, or move the thumb), so nothing inside sets the
#     tier;
#   - the ComboBox's and Slider's mouse handlers are not scoped (a selection
#     calls the GUI's settings, which may reach anything): their sites read the
#     build tier directly, and the drop-down's allocations and its scrollbar's
#     constructor take the ComboBox's;
#   - the tooltip is created once at start-up but sized by SetText at the
#     tier of the moment, so SetText re-records its Panel's tier, and its draw
#     is scoped by it.
NEW_VA = 0x004EE6FC                  # operator new (cdecl size), a jmp to the import
STAMPED = {"Panel": 0x50, "ComboBox": 0x90, "scrollbar": 0x78, "Slider": 0x64,
           "NumberAdjust": 0x70}     # the classes' stock sizes: the record's offset
COMBO_TIER = ("esi", STAMPED["ComboBox"])    # the ComboBox's, in its mouse handler

# (VA of the call to operator new, class, tier: None = HUD_TIER_STATE, else
# (reg, offset) of the owner's record, what)
HUD_CONTROL_ALLOCS = [
    (0x004A3651, "Panel", None, "ComboBox: its text area"),
    (0x004A41F9, "Panel", COMBO_TIER, "ComboBox: the drop-down below"),
    (0x004A4245, "Panel", COMBO_TIER, "ComboBox: the drop-down above"),
    (0x004A57C8, "Panel", None, "a DialogItem's panel"),
    (0x004ABA21, "Panel", None, "the script parser: a Panel"),
    (0x004ABB61, "Panel", None, "the script parser: a Panel"),
    (0x004B50CC, "Panel", None, "scrollbar: its track"),
    (0x004B5179, "Panel", None, "scrollbar: its thumb"),
    (0x004B5B7B, "Panel", None, "Slider: its track"),
    (0x004C110F, "Panel", None, "the tooltip's box (start-up; re-recorded by SetText)"),
    (0x004AC232, "ComboBox", None, "the script parser: a ComboBox"),
    (0x004A414C, "scrollbar", COMBO_TIER, "ComboBox: the drop-down's scrollbar"),
    (0x004B8407, "scrollbar", None, "Table: its scrollbar"),
    (0x004C565E, "scrollbar", None, "ListBox: its scrollbar"),
    (0x004ACA0F, "Slider", None, "the script parser: a Slider"),
    (0x004AD390, "NumberAdjust", None, "the script parser: a NumberAdjust"),
    (0x004B731C, "NumberAdjust", None, "a NUMADJ_ table cell"),
    (0x004B7372, "NumberAdjust", None, "a NUMADJ_ table cell"),
]
# Scoped functions, entered by a jmp at their first bytes: (entry VA, the
# bytes the jmp replaces, stack arguments (thiscall, callee pops), the build
# tier (reg, offset[, offset]): a chain of loads from the object, what).
HUD_CONTROL_SCOPES = [
    (0x004C7890, bytes.fromhex("56" "57" "8bf9" "8a4743"), 0, ("ecx", 0x50),
     "Panel: draw (its style's function, then its children)"),
    (0x004A45D0, bytes.fromhex("83ec24" "56" "8bf1"), 0, ("ecx", 0x90), "ComboBox: draw"),
    (0x004A46C0, bytes.fromhex("83ec6c" "56" "8bf1"), 0, ("ecx", 0x90),
     "ComboBox: the drop-down's draw (and its separators, 0x004A4940)"),
    (0x004C64C0, bytes.fromhex("83ec6c" "53" "55"), 0, ("ecx", 0x70), "NumberAdjust: draw"),
    (0x004B58E0, bytes.fromhex("83ec10" "55" "56"), 1, ("ecx", 0x78),
     "scrollbar: SetRange (the thumb's size and place)"),
    (0x004C1200, bytes.fromhex("64a100000000"), 0, ("ecx", 0x24, 0x50),
     "tooltip: draw (its box, the text inset)"),
]
# Scoped calls: (call VA, target, stack arguments, the tier, what).
HUD_CONTROL_SCOPED_CALLS = [
    (0x004A4191, 0x004B4EE0, 8, COMBO_TIER,
     "ComboBox: the drop-down's scrollbar, built at the ComboBox's tier"),
]
# Constant sites in the unscoped handlers: {VA: (reg, offset) of the tier}.
HUD_CONTROL_TIER_AT = {
    0x004A4108: COMBO_TIER, 0x004A41F3: COMBO_TIER, 0x004A4240: COMBO_TIER,
    0x004B5DCA: ("esi", STAMPED["Slider"]),
}
# Tooltip::SetText's entry (ecx = the tooltip, [+0x24] its Panel).
TIP_SET_TEXT = (0x004C1170, bytes.fromhex("8b442404" "56"))

# Original addresses the control stubs may branch to.
HUD_CONTROL_TARGETS = ([r for _, _, r, _, _ in HUD_CONTROL_CONST_SITES]
                       + [va + len(o) for va, o in PANEL_STYLE_SITES.values()]
                       + [va + len(o) for va, o, _, _, _ in HUD_CONTROL_SCOPES]
                       + [t for _, t, _, _, _ in HUD_CONTROL_SCOPED_CALLS]
                       + [TIP_SET_TEXT[0] + len(TIP_SET_TEXT[1]), NEW_VA]
                       + [COLOUR_VA, FILL_RECT_VA, BLIT_VA, RELEASE_VA])


def panel_ops(style, f):
    """The style's stripe table at scale f: 12 bytes an op (colour, a pad
    byte, then four (anchor, i8 offset) pairs), then an end marker."""
    out = bytearray()
    for colour, *coords in PANEL_OPS[style]:
        out += bytes(colour) + b"\0"
        for anchor, stock, raw in coords:
            off = hud_sc(stock, f) + raw
            if not -128 <= off <= 127:
                raise ValueError(f"style {style}: offset {off} does not fit a byte")
            out += struct.pack("<Bb", anchor, off)
    return bytes(out + bytes([0, 0, 0, PANEL_OPS_END]) + bytes(8))


def _emit_panel(a, style, tables):
    """A Panel style at tier 15/20 (cdecl rect *[, style]): its caps through
    the tier lookup, its stripes through panel_run. tables: {tier: VA}."""
    site, orig = PANEL_STYLE_SITES[style]
    p = f"pn{style}"
    a.label(p)
    a.emit("833d", HUD_TIER_STATE)
    a.emit("00")                                # cmp dword [tier],0
    a.jcc8(0x75, f"{p}_t")
    a.emit(orig.hex())                          # tier 0: the stock function
    _jabs(a, "e9", site + len(orig))
    a.label(f"{p}_t")
    a.emit("55" "8bec" "53" "56" "57")          # push ebp; mov ebp,esp; push ebx/esi/edi
    a.emit("83ec18" "8bdc")                     # sub esp,24; mov ebx,esp  the anchors
    a.emit("8b4508")                            # mov eax,[ebp+8]  the rect
    for k in range(4):
        a.emit(f"8b48{4 * k:02x}" f"894b{4 * k:02x}")   # anchors 0..3 = the rect
    a.emit("be", tables[15])                    # mov esi,the tier 15 table
    a.emit("833d", HUD_TIER_STATE)
    a.emit("14")                                # cmp dword [tier],20
    a.jcc8(0x75, f"{p}_ops")
    a.emit("be", tables[20])
    a.label(f"{p}_ops")
    if style in (2, 3, 6, 7):
        _call_label(a, "pn_run")
    elif style == 1:
        a.emit("56")                            # keep the table
        a.emit("8b450c")                        # mov eax,[ebp+0xC]  the text area's style
        a.emit("ff3485", TEXTAREA_CAPS)         # push [caps + eax*4]
        a.emit("8b0d", SPRITE_ARCHIVE_PTR)
        _jcc_label32(a, "e8", "e20")            # the tier lookup
        a.emit("8bf8")                          # mov edi,eax  the caps
        _call_label(a, "pn_dims")               # ecx = w
        a.emit("8b03" "03c1" "894310")          # A = x1 + w
        a.emit("33c0" "8b0b" "8b5304")          # frame 0 at (x1, y1)
        _call_label(a, "pn_blit")
        a.emit("5e")                            # pop esi  the table
        _call_label(a, "pn_run")
        _call_label(a, "pn_dims")
        a.emit("8b4308" "2bc1" "40" "8bc8")     # ecx = x2 - w + 1
        a.emit("8b5304" "b8", 1)                # frame 1 at (x2 - w + 1, y1)
        _call_label(a, "pn_blit")
        _call_label(a, "pn_release")
    elif style == 4:
        _call_label(a, "pn_run")
        a.emit("ff35", SCROLL_BACK_CELL)
        a.emit("8b0d", SPRITE_ARCHIVE_PTR)
        _jcc_label32(a, "e8", "e20")
        a.emit("8bf8")
        a.emit("33c0" "8b0b" "8b5304")          # frame 0 at (x1, y1)
        _call_label(a, "pn_blit")
        _call_label(a, "pn_dims")               # edx = h
        a.emit("8b430c" "2bc2" "8bd0")          # edx = y2 - h
        a.emit("8b0b" "b8", 1)                  # frame 1 at (x1, y2 - h)
        _call_label(a, "pn_blit")
        _call_label(a, "pn_release")
    elif style == 5:
        a.emit("56")
        a.emit("ff35", SCROLL_SLIDER_CELL)
        a.emit("8b0d", SPRITE_ARCHIVE_PTR)
        _jcc_label32(a, "e8", "e20")
        a.emit("8bf8")
        _call_label(a, "pn_dims")               # edx = h
        a.emit("8b4304" "03c2" "894310")        # A = y1 + h
        a.emit("8b4b0c" "2b4b04" "2bca" "2bca")  # ecx = y2 - y1 - 2h
        a.emit("7902" "33c9")                   # never below 0
        a.emit("03c8" "894b14")                 # B = A + the middle
        a.emit("33c0" "8b0b" "8b5304")          # frame 0 at (x1, y1)
        _call_label(a, "pn_blit")
        a.emit("5e")
        a.emit("8b4310" "3b4314")               # no middle: no stripes (as stock)
        a.jcc8(0x74, f"{p}_bottom")
        _call_label(a, "pn_run")
        a.label(f"{p}_bottom")
        a.emit("8b0b" "8b5314" "b8", 1)         # frame 1 at (x1, B)
        _call_label(a, "pn_blit")
        _call_label(a, "pn_release")
    a.emit("83c418" "5f" "5e" "5b" "5d" "c3")   # add esp,24; pop edi/esi/ebx/ebp; ret


def _emit_panel_helpers(a):
    # pn_run: esi = a stripe table, ebx = the six anchors. FillRect of each
    # op, in its colour. Keeps ebx, edi, ebp.
    a.label("pn_run")
    a.emit("807e03" + f"{PANEL_OPS_END:02x}")   # cmp byte [esi+3],end
    a.jcc8(0x74, "pr_done")
    for k in (2, 1, 0):
        a.emit(f"0fb646{k:02x}" "50")           # push the colour's arguments
    a.emit("8b0d", DISPLAY_OBJ)
    a.call(COLOUR_VA)                           # eax = the colour
    a.emit("83ec10")                            # the rect
    for k in range(4):
        a.emit(f"0fb64e{4 + 2 * k:02x}")        # movzx ecx,byte [esi+anchor]
        a.emit("8b148b")                        # mov edx,[ebx+ecx*4]
        a.emit(f"0fbe4e{5 + 2 * k:02x}")        # movsx ecx,byte [esi+offset]
        a.emit("03d1" + f"895424{4 * k:02x}")   # add edx,ecx; mov [esp+4k],edx
    a.emit("8bd4" "50" "52")                    # push colour; push rect
    a.emit("8b0d", DISPLAY_OBJ)
    a.call(FILL_RECT_VA)
    a.emit("83c410" "83c6" + f"{PANEL_OP_SIZE:02x}")
    a.jcc8(0xEB, "pn_run")
    a.label("pr_done")
    a.emit("c3")
    # pn_blit: edi = a sprite instance, eax = frame, ecx = x, edx = y
    a.label("pn_blit")
    a.emit("c7470803000000" "894714")           # mode 3; the frame
    a.emit("68", 0x497423F0)
    a.emit("6a00" "52" "51" "8bcf")
    a.call(BLIT_VA)
    a.emit("c3")
    # pn_dims: edi = a sprite instance -> ecx = w, edx = h
    a.label("pn_dims")
    a.emit("8b4730" "8b480c" "8b5710" "8b0c91")   # its frame record
    a.emit("0fb75110" "0fb7490e" "c3")
    # pn_release: edi = a sprite instance
    a.label("pn_release")
    a.emit("57" "8b0d", SPRITE_ARCHIVE_PTR)
    a.call(RELEASE_VA)
    a.emit("c3")


def _emit_load_tier(a, src, tag):
    """eax = a build tier: [reg + off] (then [eax + off2], 0 if eax is 0),
    and 0 unless it is 15 or 20. Clobbers eax and the flags only."""
    reg, off, *more = src
    a.emit(f"8b{0x80 | _REG[reg]:02x}", off)        # mov eax,[reg+off]
    for k, o in enumerate(more):
        a.emit("85c0")                              # test eax,eax
        a.jcc8(0x74, f"{tag}_z")
        a.emit("8b80", o)                           # mov eax,[eax+o]
    a.label(f"{tag}_z")
    a.emit("83f80f")                                # cmp eax,15
    a.jcc8(0x74, f"{tag}_ok")
    a.emit("83f814")                                # cmp eax,20
    a.jcc8(0x74, f"{tag}_ok")
    a.emit("33c0")
    a.label(f"{tag}_ok")


def _emit_scope(a, tag, nargs, src, target=None, orig=None, resume=None):
    """HUD_TIER_STATE = the object's build tier around a call (thiscall,
    nargs stack arguments): of target, or of the original function, whose
    first bytes (orig) are replayed before a jmp to resume."""
    a.label(tag)
    a.emit("ff35", HUD_TIER_STATE)                  # push dword [tier]: the caller's
    a.emit("50")
    _emit_load_tier(a, src, tag)
    a.emit("a3", HUD_TIER_STATE)                    # mov [tier],eax
    a.emit("58")
    for _ in range(nargs):
        a.emit("ff7424" + f"{4 + 4 * nargs:02x}")   # push the arguments again
    if target is None:
        _call_label(a, f"{tag}_fn")
    else:
        a.call(target)
    a.emit("8f05", HUD_TIER_STATE)                  # pop dword [tier]: restored
    a.emit("c2" + struct.pack("<H", 4 * nargs).hex() if nargs else "c3")
    if target is None:
        a.label(f"{tag}_fn")
        a.emit(orig.hex())
        _jabs(a, "e9", resume)


def _emit_stamps(a):
    """operator new for the stamped classes (cdecl size): size + 4 bytes,
    the tier in the last 4; at al_g HUD_TIER_STATE's, at al_combo the
    ComboBox's (esi). Clobbers ecx and edx, as operator new does. And
    tip_text: SetText's entry, which records the tier in the tooltip's Panel."""
    a.label("al_g")
    a.emit("a1", HUD_TIER_STATE)
    a.jcc8(0xEB, "al_new")
    a.label("al_combo")
    reg, off = COMBO_TIER
    a.emit(f"8b{0x80 | _REG[reg]:02x}", off)
    a.label("al_new")
    a.emit("50" "8b442408" "83c004" "50")           # push tier; push size + 4
    a.call(NEW_VA)
    a.emit("83c404" "5a" "85c0")                    # edx = the tier
    a.jcc8(0x74, "al_done")
    a.emit("8b4c2404" "891408")                     # mov [eax+size],edx
    a.label("al_done")
    a.emit("c3")
    a.label("tip_text")
    a.emit("50" "8b4124" "85c0")                    # eax = the tooltip's Panel
    a.jcc8(0x74, "tip_none")
    a.emit("52" "8b15", HUD_TIER_STATE)
    a.emit("895050" "5a")                           # [Panel + 0x50] = the tier
    a.label("tip_none")
    a.emit("58")
    a.emit(TIP_SET_TEXT[1].hex())
    _jabs(a, "e9", TIP_SET_TEXT[0] + len(TIP_SET_TEXT[1]))


def build_hud_controls(va, e20, item, button, tables_va=None):
    """The control stubs at va, then the Panel stripe tables. e20: Task 6's
    tier lookup; item, button: the Image / Button name wrappers. Returns
    (code + tables, {site VA: entry VA})."""
    def body(tvas):
        a = _Asm(va)
        a.labels["e20"] = e20 - va              # an outside label, for rel32 calls
        _emit_const_sites(a, HUD_CONTROL_CONST_SITES, "cc", HUD_CONTROL_TIER_AT)
        for style in sorted(PANEL_STYLE_SITES):
            _emit_panel(a, style, tvas[style])
        _emit_panel_helpers(a)
        for k, (site, orig, nargs, src, _) in enumerate(HUD_CONTROL_SCOPES):
            _emit_scope(a, f"sc{k}", nargs, src, orig=orig, resume=site + len(orig))
        for k, (site, target, nargs, src, _) in enumerate(HUD_CONTROL_SCOPED_CALLS):
            _emit_scope(a, f"scc{k}", nargs, src, target=target)
        _emit_stamps(a)
        return a
    dummy = {s: {15: 0, 20: 0} for s in PANEL_STYLE_SITES}
    n = len(body(dummy).bytes())                # every instruction is fixed-size
    tables, tvas, at = b"", {}, va + n
    for style in sorted(PANEL_STYLE_SITES):
        tvas[style] = {}
        for t in HUD_TIERS:
            blob = panel_ops(style, hud_factor(t))
            tvas[style][t] = at + len(tables)
            tables += blob
    a = body(tvas)
    code = a.bytes()
    assert len(code) == n
    L = a.labels
    entries = {}
    for k, (site, _, _, _, _) in enumerate(HUD_CONTROL_CONST_SITES):
        entries[site] = va + L[f"cc{k}"]
    for style, (site, _) in PANEL_STYLE_SITES.items():
        entries[site] = va + L[f"pn{style}"]
    for site, _ in HUD_CONTROL_LOOKUPS:
        entries[site] = e20
    for site, ctor, _ in HUD_CONTROL_NAMED:
        entries[site] = button if ctor == BUTTON_CTOR_VA else item
    for k, (site, _, _, _, _) in enumerate(HUD_CONTROL_SCOPES):
        entries[site] = va + L[f"sc{k}"]
    for k, (site, _, _, _, _) in enumerate(HUD_CONTROL_SCOPED_CALLS):
        entries[site] = va + L[f"scc{k}"]
    for site, _, src, _ in HUD_CONTROL_ALLOCS:
        entries[site] = va + L["al_g" if src is None else "al_combo"]
    entries[TIP_SET_TEXT[0]] = va + L["tip_text"]
    return code + tables, entries


# (file offset, original bytes, what), as HUD_GEOMETRY_SITES.
HUD_CONTROL_SITES = (
    [(va - 0x400000, _call_bytes(va, LOOKUP_FWD_VA), what) for va, what in HUD_CONTROL_LOOKUPS]
    + [(va - 0x400000, _call_bytes(va, ctor), what) for va, ctor, what in HUD_CONTROL_NAMED]
    + [(va - 0x400000, orig, what) for va, orig, _, _, what in HUD_CONTROL_CONST_SITES]
    + [(va - 0x400000, orig, f"Panel style {s}: its stripes and caps at the tier")
       for s, (va, orig) in sorted(PANEL_STYLE_SITES.items())]
    + [(va - 0x400000, _call_bytes(va, NEW_VA), f"{cls}: record its build tier ({what})")
       for va, cls, _, what in HUD_CONTROL_ALLOCS]
    + [(va - 0x400000, orig, f"scope: {what}") for va, orig, _, _, what in HUD_CONTROL_SCOPES]
    + [(va - 0x400000, _call_bytes(va, t), f"scope: {what}")
       for va, t, _, _, what in HUD_CONTROL_SCOPED_CALLS]
    + [(TIP_SET_TEXT[0] - 0x400000, TIP_SET_TEXT[1],
        "tooltip: SetText records its Panel's tier")])
# The sites re-pointed by a call (the others are a jmp, then nops).
HUD_CONTROL_CALL_SITES = ({va for va, _ in HUD_CONTROL_LOOKUPS}
                          | {va for va, _, _ in HUD_CONTROL_NAMED}
                          | {va for va, _, _, _ in HUD_CONTROL_ALLOCS}
                          | {va for va, _, _, _, _ in HUD_CONTROL_SCOPED_CALLS})


def apply_hud_controls(data):
    """The child-widget hooks above. Needs apply_hud_radar first (its .hudsc
    slot and the Button wrapper). Raises ValueError, writing nothing, if any
    site does not hold its pristine bytes. Returns the bytes of .hudsc used."""
    sec = _find_section(data, HUDSC_NAME)
    if sec is None:
        raise ValueError("no .hudsc section (apply_hud_pictures first)")
    sec_off, sec_va, sec_len = sec
    e20, _, _ = build_hud_lookup_stub(sec_va)
    geo, gent = build_hud_geometry(sec_va + HUDSC_PICTURES_END, e20)
    radar, rent = build_hud_radar(sec_va + HUDSC_GEOMETRY_END, e20,
                                  gent["scaled_name"], gent["item"])
    o = sec_off + HUDSC_GEOMETRY_END
    if bytes(data[o:o + len(radar)]) != radar:
        raise ValueError("no radar stubs in .hudsc (apply_hud_radar first)")
    if sec_len < HUDSC_CONTROLS_END:
        raise ValueError(f".hudsc is {sec_len} bytes, the controls' slot ends at "
                         f"{HUDSC_CONTROLS_END}")
    for off, orig, what in HUD_CONTROL_SITES:
        if bytes(data[off:off + len(orig)]) != orig:
            raise ValueError(f"0x{off + 0x400000:08X} ({what}) does not hold its "
                             "pristine bytes")
    if any(data[sec_off + HUDSC_RADAR_END:sec_off + HUDSC_CONTROLS_END]):
        raise ValueError(".hudsc's controls slot is not all zeros")

    code_va = sec_va + HUDSC_RADAR_END
    code, entries = build_hud_controls(code_va, e20, gent["item"], rent["button"])
    if len(code) > HUDSC_CONTROLS_END - HUDSC_RADAR_END:
        raise ValueError(f"control stubs are {len(code)} bytes, slot holds "
                         f"{HUDSC_CONTROLS_END - HUDSC_RADAR_END}")

    o = sec_off + HUDSC_RADAR_END
    data[o:o + len(code)] = code
    for off, orig, what in HUD_CONTROL_SITES:
        va = off + 0x400000
        if va in HUD_CONTROL_CALL_SITES:        # a call: re-point it
            data[off:off + 5] = _call_bytes(va, entries[va])
        else:                                   # jmp to the stub, then nops
            data[off:off + len(orig)] = (b"\xe9" + _rel32(entries[va], va + 5)
                                         + b"\x90" * (len(orig) - 5))
    print(f"  {len(HUD_CONTROL_LOOKUPS)} sprite-size lookups -> the tier lookup; "
          f"{len(HUD_CONTROL_NAMED)} child constructors -> the name wrappers")
    print(f"  {len(HUD_CONTROL_CONST_SITES)} constant sites (ComboBox, scrollbar, "
          f"Slider, NumberAdjust, Table, MP3 playlist, ticker history, load / save lists)")
    print(f"  {len(PANEL_STYLE_SITES)} Panel styles draw their stripes and caps at "
          "the tier")
    print(f"  {len(HUD_CONTROL_ALLOCS)} allocations record their widget's build tier; "
          f"{len(HUD_CONTROL_SCOPES) + len(HUD_CONTROL_SCOPED_CALLS)} draws / calls run "
          "at it")
    print(f"  {len(code)} bytes of control stubs and tables at 0x{code_va:08X} (.hudsc)")
    return len(code)


# --------------------------------------------------------------------------
# BeachLife.ini [Video] HudScale survives the game's own settings saves
# (--hud-scale). docs/reference/hud.md, "HUD scale tiers": the override.
#
# The settings object ([[0x5BB02C]+0x54]) has two routines that rewrite the
# whole INI: Settings::Save 0x004E6760 and the settings destructor
# 0x004E6540. Each fopen()s [this+4] (the INI's full path) "wt", which
# truncates it, closes it, then writes every key the 2002 game knows with
# WritePrivateProfileStringA, and nothing else. They are the only users of
# the "wt" string (0x00573644). Save is called at 0x004E9AD7 (the in-game
# screen's setup, right after SetResolution and before its GUI load, so
# before the HUD getter), 0x004C2840 (Options) and 0x004A1CA9 (a tail jmp);
# the destructor at 0x004E2E67 (the app's shutdown 0x004E2E00, from WinMain
# 0x004A0ADE).
#
# The order that matters: WinMain creates the app (0x004A09F1 -> 0x004E2530),
# whose constructor creates the settings object (0x004E2605 -> 0x004E6330)
# and only then stores it at [app+0x54] (0x004E260E), the pointer every saver
# call goes through. The settings constructor's last call is Settings::Load
# 0x004E6D10 (at 0x004E651F), the startup INI load: every
# GetPrivateProfileStringA site from 0x004E6D20 to 0x004E7C50 is in it or
# the loaders it calls (0x004E7430 Sound, 0x004E6FE0 Dialog, 0x004E7C40
# Video). So the startup load runs before any rewrite, on every launch path
# -- first run, front end -> scenario, loading a save -- because all of them
# run inside WinMain's loop, after the app exists.
#
# So:
#   load     the constructor's `call Settings::Load` calls a stub that runs the
#            load, then reads [Video] HudScale ONCE into HUD_INI_VALUE (8
#            bytes, GetPrivateProfileStringA's nSize) with an lpDefault no
#            INI line can hold ("\x01"), and sets HUD_INI_STATE to 2
#            (present) or 1 (absent; the value is then zeroed, ""). It
#            returns Load's al, as the constructor expects.
#   save     Save's epilogue (0x004E681E) jumps to a stub that writes
#            [Video] HudScale=<stored value> back when the state is 2, then
#            runs the epilogue.
#   dtor     the destructor's first instruction after its last INI write
#            (0x004E6623, push 0x4209C0) jumps to the same write, then
#            resumes at 0x004E6628. That is before it frees [this+4].
# The getter (build_hud_getter_stub) matches HUD_INI_VALUE instead of reading
# the file. So an INI edited while the game runs counts from the next launch,
# and the game's next save (at the latest, its exit) writes back the value
# read at launch. With no key at launch the files the savers write are the
# stock game's, byte for byte (the installer adds HudScale=auto).
SETTINGS_LOAD_VA = 0x004E6D10        # thiscall Settings::Load(), no arguments, al
SETTINGS_LOAD_SITE = 0x004E651F      # the settings constructor's call to it
SETTINGS_SAVE_VA = 0x004E6760
SAVE_TAIL_VA = 0x004E681E            # Save's epilogue, after its last INI write
SAVE_TAIL_ORIG = bytes.fromhex("5f" "5e" "5b" "81c480000000" "c3")
SETTINGS_DTOR_VA = 0x004E6540
DTOR_SITE_VA = 0x004E6623            # the destructor, after its last INI write
DTOR_SITE_ORIG = bytes.fromhex("68c0094200")                # push 0x4209C0
DTOR_RESUME_VA = 0x004E6628
WRITE_PROFILE_STRING_IAT = 0x004F3070   # KERNEL32!WritePrivateProfileStringA
HUDSC_INI_END = 0x4000               # .hudsc: these stubs, HUDSC_CONTROLS_END..here
HUD_INI_SITES = [(SETTINGS_LOAD_SITE, _call_bytes(SETTINGS_LOAD_SITE, SETTINGS_LOAD_VA)),
                 (SAVE_TAIL_VA, SAVE_TAIL_ORIG),
                 (DTOR_SITE_VA, DTOR_SITE_ORIG)]
CALL_EDI = bytes.fromhex("ffd7")     # each saver's last WritePrivateProfileStringA


def build_hud_ini_stubs(va, key_va, absent_va):
    """The load hook, the shared write-back and the two saver tails (see
    above). Returns (code, {"load", "writeback", "save", "dtor": va})."""
    a = _Asm(va)
    # load: in place of `call Settings::Load`, ecx = the settings object
    a.label("load")
    a.emit("51")                                # push ecx         this
    a.call(SETTINGS_LOAD_VA)                    # the startup INI load
    a.emit("59")                                # pop ecx
    a.emit("50")                                # push eax         its result (al)
    a.emit("833d", HUD_INI_STATE)
    a.emit("00")                                # cmp dword [state],0
    a.jcc8(0x75, "loaded")                      # jne: read once
    # GetPrivateProfileStringA("Video", "HudScale", "\x01", value, 8, [ecx+4])
    a.emit("ff7104")                            # push [ecx+4]     the INI's full path
    a.emit("6a" + f"{HUD_INI_BUF:02x}")         # push 8
    a.emit("68", HUD_INI_VALUE)                 # push value
    a.emit("68", absent_va)                     # push "\x01"
    a.emit("68", key_va)                        # push "HudScale"
    a.emit("68", HUD_VIDEO_VA)                  # push "Video"
    a.emit("ff15", GET_PROFILE_STRING_IAT)      # call [GetPrivateProfileStringA]
    a.emit("b8", 1)                             # mov eax,1        absent
    a.emit("66813d", HUD_INI_VALUE)
    a.emit("0100")                              # cmp word [value],"\x01",NUL
    a.jcc8(0x75, "present")
    a.emit("8325", HUD_INI_VALUE)
    a.emit("00")                                # and dword [value],0: ""
    a.jcc8(0xEB, "state")
    a.label("present")
    a.emit("40")                                # inc eax          2: present
    a.label("state")
    a.emit("a3", HUD_INI_STATE)                 # mov [state],eax
    a.label("loaded")
    a.emit("58")                                # pop eax
    a.emit("c3")                                # ret
    # writeback: esi = the settings object. Every register kept.
    a.label("writeback")
    a.emit("833d", HUD_INI_STATE)
    a.emit("02")                                # cmp dword [state],2
    a.jcc8(0x75, "kept")                        # absent: the stock file
    a.emit("60")                                # pushad
    a.emit("ff7604")                            # push [esi+4]     the INI's full path
    a.emit("68", HUD_INI_VALUE)                 # push value
    a.emit("68", key_va)                        # push "HudScale"
    a.emit("68", HUD_VIDEO_VA)                  # push "Video"
    a.emit("ff15", WRITE_PROFILE_STRING_IAT)    # call [WritePrivateProfileStringA]
    a.emit("61")                                # popad
    a.label("kept")
    a.emit("c3")                                # ret
    # save: jmp from SAVE_TAIL_VA, esi = this
    a.label("save")
    a.call(va + a.labels["writeback"])
    a.emit(SAVE_TAIL_ORIG.hex())                # pop edi/esi/ebx; add esp,0x80; ret
    # dtor: jmp from DTOR_SITE_VA, esi = this
    a.label("dtor")
    a.call(va + a.labels["writeback"])
    a.emit(DTOR_SITE_ORIG.hex())                # push 0x4209C0
    _jabs(a, "e9", DTOR_RESUME_VA)
    code = a.bytes()
    return code, {k: va + a.labels[k] for k in ("load", "writeback", "save", "dtor")}


def apply_hud_ini(data):
    """HudScale read once at the startup INI load and written back by both
    settings savers (see above). Needs apply_hud_scale (its strings) and
    apply_hud_controls (the .hudsc slot before this one) first. Raises
    ValueError, writing nothing, if any site is not as expected. Returns the
    bytes of .hudsc used."""
    sec = _find_section(data, HUDSC_NAME)
    if sec is None:
        raise ValueError("no .hudsc section (apply_hud_pictures first)")
    sec_off, sec_va, sec_len = sec
    if sec_len < HUDSC_INI_END:
        raise ValueError(f".hudsc is {sec_len} bytes, the INI slot ends at "
                         f"{HUDSC_INI_END}")
    hud_script_names(data)                      # the getter's strings are there
    _, _, key_va, absent_va = _hud_name_blob(data, text_tail_padding(data)[1])
    for va, orig in HUD_INI_SITES:
        off = va - 0x400000
        if bytes(data[off:off + len(orig)]) != orig:
            raise ValueError(f"0x{va:08X} does not hold its pristine bytes")
    for va in (SAVE_TAIL_VA, DTOR_SITE_VA):
        if bytes(data[va - 0x400000 - 2:va - 0x400000]) != CALL_EDI:
            raise ValueError(f"0x{va:08X} does not follow the last INI write")
    for iat, name in ((GET_PROFILE_STRING_IAT, b"GetPrivateProfileStringA"),
                      (WRITE_PROFILE_STRING_IAT, b"WritePrivateProfileStringA")):
        hint = struct.unpack_from("<I", data, iat - 0x400000)[0]
        if _cstr_at(data, 0x400000 + hint + 2) != name:
            raise ValueError(f"IAT 0x{iat:08X} is not {name.decode()}")
    if any(data[sec_off + HUDSC_CONTROLS_END:sec_off + HUDSC_INI_END]):
        raise ValueError(".hudsc's INI slot is not all zeros")

    code_va = sec_va + HUDSC_CONTROLS_END
    code, ent = build_hud_ini_stubs(code_va, key_va, absent_va)
    if len(code) > HUDSC_INI_END - HUDSC_CONTROLS_END:
        raise ValueError(f"INI stubs are {len(code)} bytes, slot holds "
                         f"{HUDSC_INI_END - HUDSC_CONTROLS_END}")

    o = sec_off + HUDSC_CONTROLS_END
    data[o:o + len(code)] = code
    off = SETTINGS_LOAD_SITE - 0x400000
    data[off:off + 5] = _call_bytes(SETTINGS_LOAD_SITE, ent["load"])
    off = SAVE_TAIL_VA - 0x400000
    data[off:off + len(SAVE_TAIL_ORIG)] = (b"\xe9" + _rel32(ent["save"], SAVE_TAIL_VA + 5)
                                           + b"\x90" * (len(SAVE_TAIL_ORIG) - 5))
    off = DTOR_SITE_VA - 0x400000
    data[off:off + 5] = b"\xe9" + _rel32(ent["dtor"], DTOR_SITE_VA + 5)
    print(f"  0x{SETTINGS_LOAD_SITE - 0x400000:06X}  the startup INI load reads "
          f"[Video] HudScale once, at 0x{ent['load']:08X}")
    print(f"  0x{SAVE_TAIL_VA - 0x400000:06X}  Settings::Save writes it back "
          f"(0x{ent['save']:08X})")
    print(f"  0x{DTOR_SITE_VA - 0x400000:06X}  the exit save writes it back "
          f"(0x{ent['dtor']:08X})")
    print(f"  value at 0x{HUD_INI_VALUE:08X}, state at 0x{HUD_INI_STATE:08X} (.data "
          f"tail); {len(code)} bytes at 0x{code_va:08X} (.hudsc)")
    return len(code)

# --------------------------------------------------------------------------
# Multi-core rendering  (--fast-render)
#
# Spec: docs/superpowers/specs/2026-12-06-fast-render-design.md, "Hooks",
# "Phase 2: batching the background tiles" and "Phase 3".
# BeachLifeRender.dll, beside the exe, holds exact multi-core ports of the
# hot software-render passes. The exe loads it once, at startup, through new
# imports, and routes the passes through the pointers its blr_init hands
# back; without the DLL (or when blr_init declines) the pointers stay 0 and
# the original code runs. The background hooks only queue each tile's copy,
# and the flush runs the queue at the tile loop's only exit (0x0041B319).
# Interface version 3 adds four pointers, through more_out: the zoom 0/1
# background copy (0x0040C533, queued like the zoom-2 one), the zoom-0 lit
# conversion (0x0040FE83) and the heat haze at zoom 1/2 (0x00410753) and
# zoom 0 (0x00410206). Those three conversion hooks return 1 (done) or 0 (a
# precondition failed: the thunk replays the original as if there were no
# hook). Interface version 4 adds the night lights, through night_out: the
# two light-map stamps (0x004073A0 at zoom 2, 0x00407110 at zoom 0/1; four
# calls) only queue the stamp; the light sync flush runs the queue before
# each of the light map's two order-dependent writers (the calls at
# 0x0040895E and 0x0045F69A), and the end-of-frame flush runs it at the
# world draw's last call (0x0043C9D2), before anything reads the light map.
# The four night slots are one group: an A/B tool toggles them together (the
# stamps only queue, so stamps without both flushes would be applied late or
# not at all). Interface version 5 adds the zoom-2 background cache, through
# ground_out: the dirty hook, called before each of the thirteen calls of a
# function that writes ground-tile pixels, and the unmap hook, before each
# of the three calls of the unmap function 0x0049EF40. Their sixteen sites
# go through eleven frame thunks (one per target) that pass the hook a
# pointer to the saved frame (pushad's registers, the flags, the call's
# return address and its arguments), then jump to the target with every
# register and the flags as the call left them. blr_init sets all thirteen
# slots or none, and the stub clears all thirteen when it declines.
# Interface version 6 adds the zoom-2 sprite port, through sprite_out: the
# one call of the sprite blitter 0x00405B20 (0x004089B9) goes to a copy
# thunk, so the hook (blr_sprite2, the same 14 cdecl arguments, drawing at
# once on the calling thread) replaces the original. Nothing else references
# 0x00405B20 (apply_fast_render checks e8 / e9 / jcc rel32 in every
# executable section and every dword of the image).
#
# Interface version 7 adds the two LightEffects-off conversions, through
# unlit_out (blr_init's eighth argument): the zoom 1/2 loops in 0x004104D0
# (site 0x00410538) and the zoom-0 loops inline in 0x0040F820 (site
# 0x0040F8F7) get FAST_V3 thunks, as the zoom-0 lit conversion's, calling
# blr_convertu / blr_convert0u with seven arguments.
#
# Interface version 8 adds the zoom 0/1 sprite port, through sprite01_out
# (blr_init's ninth argument): the one call of each zoom 0/1 blitter, both
# in the dispatcher 0x00408910 (0x00408A5F calls 0x00403F60, every type-3
# sprite; 0x00408A10 calls 0x00402880, the same with keylines), goes to a
# copy thunk, as the zoom-2 blitter's, so the hook (blr_sprite01 /
# blr_sprite01k, the same 14 cdecl arguments, drawing at once on the calling
# thread) replaces the original. Nothing else references either blitter
# (apply_fast_render checks, as for 0x00405B20). The stub clears all
# eighteen slots when it declines.
#
# A section, .fastr (read-execute):
#   0x000  the import directory: the 9 original descriptors, copied, a 10th
#          for KERNEL32.dll, and a null one. The 10th's OriginalFirstThunk is
#          an INT in .fastr, its FirstThunk the IAT at FAST_IAT_VA. Data
#          directory 1 points here.
#   0x0E0  the INT; 0x200 its hint/name entries and the strings;
#   0x400  the loader stub, 0x500 the background thunk, 0x540 the conversion
#          thunk, 0x5A0 the flush thunk; version 3: 0x5E0 the zoom 0/1
#          background thunk, 0x600 the zoom-0 conversion thunk, 0x680 the
#          zoom 1/2 haze thunk, 0x700 the zoom-0 haze thunk; version 4: 0x780
#          the zoom-2 stamp thunk, 0x7A0 the zoom 0/1 stamp thunk, 0x7C0 and
#          0x7E0 the light sync thunks (before the flagged sprites' and the
#          buildings' writers), 0x800 the end-of-frame light thunk; version
#          5: 0x820..0x97F the eleven frame thunks, 0x20 apart, in
#          FAST_GROUND_SITES' order; version 6: 0x980..0x98F the sprite
#          thunk; version 7: 0x990 the zoom 1/2 unlit conversion thunk,
#          0xA10 the zoom-0 one (0x80 rooms, as the other V3 thunks, to
#          0xA8F); version 8: 0xA90..0xA9F the 0x00403F60 thunk,
#          0xAA0..0xAAF the 0x00402880 one. The rest is zero.
#
# The IAT goes where the 2002 linker put the exe's own: in .rdata, inside
# data directory 12, holding a copy of the INT on disk. Measured with the
# real loader (tests/test_fast_render_patch.py, loadcheck's imports mode), a
# Windows 11 loader only snaps an IAT that (1) holds non-zero entries on disk
# -- it stops at the first zero FirstThunk entry, so an IAT in .data's
# zero-filled tail (no file bytes) is silently left all zero -- and (2) is
# writable while it snaps: it unprotects data directory 12's range only, so
# an IAT in a read-only section outside that range kills the process before
# it starts. So the IAT sits at the 16-aligned start of .rdata's tail
# padding (file-backed zeros past VirtualSize, never referenced), and
# directory 12 grows from the original IAT (0x4F3000, 0x314) to end just
# past it. .rdata is read-only throughout, so the loader's
# unprotect-then-restore over the wider range puts back exactly what was
# there. .fastr stays read-execute.
FAST_SECTION_NAME = b".fastr"
FAST_SECTION_SIZE = 0x1000
FAST_IAT_VA = 0x004FB6B0             # .rdata tail: LoadLibraryA, GetProcAddress,
FAST_IAT_SIZE = 5 * 4                #   GetCurrentThread, SetThreadAffinityMask, 0
FAST_IAT_DIR = (0x000F3000, 0x314)   # pristine data directory 12
FAST_STATE_VA = 0x0060BF00           # .data tail, 0x4C bytes, every dword used:
FAST_STATE_SIZE = 0x4C
FAST_MORE = 0x0060BF00               #   +0x00 blr_init's more_out (version 3):
FAST_HOOK_BG1 = 0x0060BF00           #   +0x00 blr_bg1_copy, or 0
FAST_HOOK_CONV0 = 0x0060BF04         #   +0x04 blr_convert0, or 0
FAST_HOOK_HAZE = 0x0060BF08          #   +0x08 blr_haze, or 0
FAST_HOOK_HAZE0 = 0x0060BF0C         #   +0x0C blr_haze0, or 0
FAST_GROUND = 0x0060BF10             #   +0x10 blr_init's ground_out (version 5):
FAST_HOOK_DIRTY = 0x0060BF10         #   +0x10 blr_bg_dirty, or 0
FAST_HOOK_UNMAP = 0x0060BF14         #   +0x14 blr_bg_unmap, or 0
FAST_HOOK_BG = 0x0060BF18            #   +0x18 blr_bg_copy, or 0
FAST_HOOK_CONV = 0x0060BF1C          #   +0x1C blr_convert, or 0
FAST_STATUS = 0x0060BF20             #   +0x20 0 never ran, 1 no DLL, 2 declined, 3 active
FAST_HOOK_FLUSH = 0x0060BF24         #   +0x24 blr_bg_flush, or 0
FAST_NIGHT = 0x0060BF28              #   +0x28 blr_init's night_out (version 4):
FAST_HOOK_STAMP2 = 0x0060BF28        #   +0x28 blr_light_stamp2, or 0
FAST_HOOK_STAMP01 = 0x0060BF2C       #   +0x2C blr_light_stamp01, or 0
FAST_HOOK_LIGHT_END = 0x0060BF30     #   +0x30 blr_light_end_frame, or 0
FAST_HOOK_LIGHT_SYNC = 0x0060BF34    #   +0x34 blr_light_sync, or 0
FAST_SPRITE = 0x0060BF38             #   +0x38 blr_init's sprite_out (version 6):
FAST_HOOK_SPRITE2 = 0x0060BF38       #   +0x38 blr_sprite2, or 0
FAST_UNLIT = 0x0060BF3C              #   +0x3C blr_init's unlit_out (version 7):
FAST_HOOK_CONVU = 0x0060BF3C         #   +0x3C blr_convertu (zoom 1/2), or 0
FAST_HOOK_CONV0U = 0x0060BF40        #   +0x40 blr_convert0u (zoom 0), or 0
FAST_SPRITE01 = 0x0060BF44           #   +0x44 blr_init's sprite01_out (version 8):
FAST_HOOK_SPRITE01 = 0x0060BF44      #   +0x44 blr_sprite01 (0x00403F60), or 0
FAST_HOOK_SPRITE01K = 0x0060BF48     #   +0x48 blr_sprite01k (0x00402880), or 0
BLR_ABI = 8                          # blr_init(abi, &FAST_HOOK_BG, &FAST_HOOK_FLUSH,
                                     #          FAST_MORE, FAST_NIGHT, FAST_GROUND,
                                     #          FAST_SPRITE, FAST_UNLIT, FAST_SPRITE01)
FAST_DLL_NAME = b"BeachLifeRender.dll"
FAST_INIT_NAME = b"blr_init"
FAST_IMPORTS = (b"LoadLibraryA", b"GetProcAddress", b"GetCurrentThread",
                b"SetThreadAffinityMask")
FAST_IMPORT_DIR = (0x000FA618, 0xC8)  # pristine data directory 1: 9 descriptors + null
FAST_DIR_OFF, FAST_INT_OFF, FAST_NAMES_OFF = 0x000, 0x0E0, 0x200
FAST_LOADER_OFF, FAST_BG_OFF, FAST_CONV_OFF = 0x400, 0x500, 0x540
FAST_FLUSH_OFF = 0x5A0
FAST_BG1_OFF, FAST_CONV0_OFF, FAST_HAZE_OFF, FAST_HAZE0_OFF = 0x5E0, 0x600, 0x680, 0x700
FAST_STAMP2_OFF, FAST_STAMP01_OFF = 0x780, 0x7A0
FAST_SYNC_SPRITE_OFF, FAST_SYNC_BLD_OFF, FAST_LIGHT_END_OFF = 0x7C0, 0x7E0, 0x800
FAST_GROUND_OFF, FAST_GROUND_STRIDE = 0x820, 0x20  # the eleven frame thunks
FAST_SPRITE2_OFF = 0x980                           # the sprite thunk (16 bytes)
FAST_CONVU_OFF, FAST_CONV0U_OFF = 0x990, 0xA10      # the unlit thunks (0x80 rooms)
FAST_V3_ROOM = 0x80
FAST_SPRITE01_OFF, FAST_SPRITE01K_OFF = 0xA90, 0xAA0  # the zoom 0/1 sprite thunks
# every hook slot, in blr_init's order: what the stub clears when it declines
FAST_SLOTS = (FAST_HOOK_BG, FAST_HOOK_CONV, FAST_HOOK_FLUSH, FAST_HOOK_BG1,
              FAST_HOOK_CONV0, FAST_HOOK_HAZE, FAST_HOOK_HAZE0, FAST_HOOK_STAMP2,
              FAST_HOOK_STAMP01, FAST_HOOK_LIGHT_END, FAST_HOOK_LIGHT_SYNC,
              FAST_HOOK_DIRTY, FAST_HOOK_UNMAP, FAST_HOOK_SPRITE2,
              FAST_HOOK_CONVU, FAST_HOOK_CONV0U, FAST_HOOK_SPRITE01,
              FAST_HOOK_SPRITE01K)

LOADER_SITE_VA = 0x004A09F1          # WinMain: call App::App (thiscall, 2 stack args)
APP_CTOR_VA = 0x004E2530
BG_SITE_VA = 0x0040C503              # the only call of the zoom-2 background copy
BG_COPY_VA = 0x00401350              # cdecl, 11 arguments
CONV_SITE_VA = 0x0040FBD1            # cmp dword [esi+0x44],1 / jne 0x0040FCC0
CONV_555_VA = 0x0040FBDB             # the fall-through: the 555 loops
CONV_565_VA = 0x0040FCC0
CONV_END_VA = 0x0040FDA0             # rdtsc: both loops end here
CONV_END_ORIG = bytes.fromhex("0f31")
FLUSH_SITE_VA = 0x0041B319           # the background tile loop's only exit:
FLUSH_RESUME_VA = 0x0041B31E         #   lea ecx,[esp+0x38] / push ecx, then this
BG1_SITE_VA = 0x0040C533             # the only call of the zoom 0/1 background copy
BG1_COPY_VA = 0x00401550             # cdecl, the same 11 arguments
# The version-3 conversions, read from the pristine exe (docs/reference/
# render.md and the phase-3 research, sections B4 and C4). Each site is
# `cmp dword [esi+0x44],1` (the haze's with `mov [ebp-8],ecx` after it) and
# `jne` to the 565 loop; the 555 loop follows. Both loops end with emms and
# reach the resume point, an rdtsc. Every general register is dead there
# (eax / edx are rdtsc's, esi is reloaded from the frame, the rest are set
# before they are read); only ebp and esp are live.
#   kind: (site, 555 loop, 565 loop, resume, slot, the hook's arguments in C
#          order -- [ebp + off], "ecx" or "is555" -- and the replayed
#          instructions before the jne)
FAST_V3 = {
    # 0x0040FE10, the zoom-0 lit conversion: blr_convert0(dst, pitch, src,
    # light, lut, halfw, rows, is555)
    "conv0": (0x0040FE83, 0x0040FE8D, 0x0040FFC7, 0x004100FF, FAST_HOOK_CONV0,
              (-0x10, -0x24, -0x18, -0x4, -0x8, -0xC, -0x14, "is555"),
              "837e4401"),
    # 0x004106C0, the heat haze at zoom 1/2: blr_haze(dst, pitch, src, lut,
    # wave, width, rows, is555); the pitch is in ecx, stored at [ebp-8] by
    # the replaced bytes (nothing reads it after the resume point)
    "haze": (0x00410753, 0x00410760, 0x00410842, 0x0041091F, FAST_HOOK_HAZE,
             (-0x18, "ecx", -0x20, -0xC, -0x10, -0x14, -0x1C, "is555"),
             "837e4401" "894df8"),
    # 0x00410170, the heat haze at zoom 0: blr_haze0(dst, pitch, src, lut,
    # wave, halfw, rows, is555); the light map's clear after the resume
    # point stays the game's
    "haze0": (0x00410206, 0x00410210, 0x0041033E, 0x0041046D, FAST_HOOK_HAZE0,
              (-0x14, -0x28, -0x1C, -0x8, -0xC, -0x10, -0x18, "is555"),
              "837e4401"),
    # Version 7, the LightEffects-off conversions (docs/superpowers/plans/
    # 2026-12-07-unlit-conversion.md, "As read"). 0x004104D0, zoom 1/2:
    # blr_convertu(dst, pitch, src, lut, width, rows, is555); [ebp-0x1C]
    # (this) reloads esi after the resume point
    "convu": (0x00410538, 0x00410542, 0x004105E3, 0x0041067F, FAST_HOOK_CONVU,
              (-0x10, -0x4, -0x18, -0x8, -0xC, -0x14, "is555"),
              "837e4401"),
    # inline in 0x0040F820, zoom 0: blr_convert0u(dst, pitch, src, lut,
    # halfw, rows, is555); [ebp-0x18] (this) reloads esi after the resume
    # point
    "conv0u": (0x0040F8F7, 0x0040F901, 0x0040FA05, 0x0040FB0C, FAST_HOOK_CONV0U,
               (-0xC, -0x20, -0x14, -0x4, -0x8, -0x10, "is555"),
               "837e4401"),
}

# The night lights (version 4), read from the pristine exe (docs/reference/
# render.md, "The night-light stamps"). Every site is a 5-byte call; its
# rel32 is retargeted to a thunk in .fastr, which goes on to the call's
# original target. The stamps are cdecl with 12 arguments, popped by the
# caller (add esp,0x30), and nothing reads what they return; nothing else
# references any of the five targets (no jump, no pointer). Every stamp is
# drawn inside the world draw 0x0043C950 before its last call: the stamp
# calls are in the light callback 0x0041E2E0 (called only at 0x0041DE2F, in
# 0x0041DD50) and in 0x0045F6E0; those two are vt+0x3C of the world's
# objects, which take no stack argument (plain ret), and the only call
# [reg+0x3C] in .text that pushes nothing first is 0x00419611, in 0x004194E0,
# called only by the world draw (0x0043C97C / 0x0043C99A / 0x0043C9B8).
#   kind: (site, the call's original target, slot, .fastr offset)
STAMP2_VA, STAMP01_VA = 0x004073A0, 0x00407110
FAST_NIGHT_SITES = {
    "stamp2_light": (0x0041E47C, STAMP2_VA, FAST_HOOK_STAMP2, FAST_STAMP2_OFF),
    "stamp2_bld": (0x0045FD7A, STAMP2_VA, FAST_HOOK_STAMP2, FAST_STAMP2_OFF),
    "stamp01_light": (0x0041E4B0, STAMP01_VA, FAST_HOOK_STAMP01, FAST_STAMP01_OFF),
    "stamp01_bld": (0x0045FDA9, STAMP01_VA, FAST_HOOK_STAMP01, FAST_STAMP01_OFF),
    # the flagged sprites' writer (plain 2 / 4) 0x004087B0's only call
    "sync_sprite": (0x0040895E, 0x004087B0, FAST_HOOK_LIGHT_SYNC, FAST_SYNC_SPRITE_OFF),
    # the buildings' zero-mask writer 0x00408CE0's only call
    "sync_bld": (0x0045F69A, 0x00408CE0, FAST_HOOK_LIGHT_SYNC, FAST_SYNC_BLD_OFF),
    # the world draw's last call (call 0x0043A160): after every stamp and
    # store, before the conversion reads the light map
    "light_end": (0x0043C9D2, 0x0043A160, FAST_HOOK_LIGHT_END, FAST_LIGHT_END_OFF),
}

# The zoom-2 background cache (version 5), read from the pristine exe
# (docs/superpowers/specs/2026-12-06-background-cache-design.md). Every site
# is a 5-byte call; its rel32 is retargeted to its target's frame thunk
# (build_fast_frame_thunk), which goes on to the call's original target. The
# thirteen dirty sites call the functions that write ground-tile pixels (the
# six bakes, the restores); their return addresses, in this order, are
# blr_bg_dirty's site indices 0..12 (dll.c DIRTY_RET). The three unmap sites
# call 0x0049EF40, whose one stack argument is the view being unmapped (the
# unmap hook reads it from the frame). apply_fast_render checks that nothing
# else calls, jumps to or points at any of the eleven targets.
#   kind: (site, the call's original target, slot, .fastr offset)
_GROUND_ROWS = (
    ("bake_scenery", 0x0041445C, 0x00414470, FAST_HOOK_DIRTY),
    ("bake_obj_a", 0x004151E1, 0x004146F0, FAST_HOOK_DIRTY),
    ("bake_obj_b", 0x004151F2, 0x00415210, FAST_HOOK_DIRTY),
    ("bake_load_a", 0x00414BFE, 0x00414C10, FAST_HOOK_DIRTY),
    ("bake_bld_a", 0x0041587E, 0x00415890, FAST_HOOK_DIRTY),
    ("bake_bld_b", 0x0041585C, 0x00415C40, FAST_HOOK_DIRTY),
    ("bake_load_b1", 0x004324DF, 0x00416060, FAST_HOOK_DIRTY),
    ("bake_load_b2", 0x0043254D, 0x00416060, FAST_HOOK_DIRTY),
    ("bake_load_b3", 0x00432586, 0x00416060, FAST_HOOK_DIRTY),
    ("bake_load_b4", 0x004325FD, 0x00416060, FAST_HOOK_DIRTY),
    ("restore_load", 0x0041A11E, 0x0041A130, FAST_HOOK_DIRTY),
    ("restore_tile", 0x00418AE8, 0x00419D50, FAST_HOOK_DIRTY),
    ("restore_rect", 0x0041F2AA, 0x00419EA0, FAST_HOOK_DIRTY),
    ("unmap_a", 0x0041A712, 0x0049EF40, FAST_HOOK_UNMAP),
    ("unmap_b", 0x0041AC8F, 0x0049EF40, FAST_HOOK_UNMAP),
    ("unmap_c", 0x0041B642, 0x0049EF40, FAST_HOOK_UNMAP),
)
FAST_GROUND_TARGETS = tuple(dict.fromkeys(t for _, _, t, _ in _GROUND_ROWS))
FAST_GROUND_SITES = {
    kind: (site, target, slot,
           FAST_GROUND_OFF + FAST_GROUND_STRIDE * FAST_GROUND_TARGETS.index(target))
    for kind, site, target, slot in _GROUND_ROWS}

# The zoom-2 sprite port (version 6), read from the pristine exe
# (docs/superpowers/specs/2026-12-06-sprite-bands-research.md, sections 1, 2
# and 5.1): the blitter's one call, in the dispatcher 0x00408910, which pops
# the 14 arguments (add esp,0x38) and returns. Its rel32 is retargeted to a
# copy thunk (build_fast_copy_thunk): jmp to blr_sprite2, or to the blitter.
# eax is free at the blitter's entry: its first instruction is
# mov eax,[esp+0x18].
SPRITE2_SITE_VA = 0x004089B9
SPRITE2_VA = 0x00405B20
# The zoom 0/1 sprite port (version 8), read from the pristine exe (the same
# research, section 9; docs/superpowers/plans/2026-12-07-sprite01-port.md):
# each blitter's one call, in the same dispatcher, which pops the 14
# arguments after it (add esp,0x38) and returns. eax is free at both
# entries: each writes it (mov eax,ecx / mov eax,ebx) before reading it.
SPRITE01_SITE_VA, SPRITE01_VA = 0x00408A5F, 0x00403F60     # every type-3 sprite
SPRITE01K_SITE_VA, SPRITE01K_VA = 0x00408A10, 0x00402880   # the same, keylined
# kind: (site, the call's original target, slot, .fastr offset), each a
# build_fast_copy_thunk
FAST_SPRITE_SITES = {
    "sprite2": (SPRITE2_SITE_VA, SPRITE2_VA, FAST_HOOK_SPRITE2, FAST_SPRITE2_OFF),
    "sprite01": (SPRITE01_SITE_VA, SPRITE01_VA, FAST_HOOK_SPRITE01, FAST_SPRITE01_OFF),
    "sprite01k": (SPRITE01K_SITE_VA, SPRITE01K_VA, FAST_HOOK_SPRITE01K,
                  FAST_SPRITE01K_OFF),
}

# (file_off, original_bytes, kind)
FAST_SITES = [
    (LOADER_SITE_VA - 0x400000, bytes.fromhex("e83a1b0400"), "loader"),
    (BG_SITE_VA - 0x400000, bytes.fromhex("e8484effff"), "bg"),
    (CONV_SITE_VA - 0x400000, bytes.fromhex("837e44010f85e5000000"), "conv"),
    (FLUSH_SITE_VA - 0x400000, bytes.fromhex("8d4c243851"), "flush"),
    (BG1_SITE_VA - 0x400000, bytes.fromhex("e81850ffff"), "bg1"),
    (FAST_V3["conv0"][0] - 0x400000, bytes.fromhex("837e44010f853a010000"), "conv0"),
    (FAST_V3["haze"][0] - 0x400000, bytes.fromhex("837e4401894df80f85e2000000"),
     "haze"),
    (FAST_V3["haze0"][0] - 0x400000, bytes.fromhex("837e44010f852e010000"), "haze0"),
    (FAST_V3["convu"][0] - 0x400000, bytes.fromhex("837e44010f85a1000000"), "convu"),
    (FAST_V3["conv0u"][0] - 0x400000, bytes.fromhex("837e44010f8504010000"), "conv0u"),
    (0x0041E47C - 0x400000, bytes.fromhex("e81f8ffeff"), "stamp2_light"),
    (0x0045FD7A - 0x400000, bytes.fromhex("e82176faff"), "stamp2_bld"),
    (0x0041E4B0 - 0x400000, bytes.fromhex("e85b8cfeff"), "stamp01_light"),
    (0x0045FDA9 - 0x400000, bytes.fromhex("e86273faff"), "stamp01_bld"),
    (0x0040895E - 0x400000, bytes.fromhex("e84dfeffff"), "sync_sprite"),
    (0x0045F69A - 0x400000, bytes.fromhex("e84196faff"), "sync_bld"),
    (0x0043C9D2 - 0x400000, bytes.fromhex("e889d7ffff"), "light_end"),
    (0x0041445C - 0x400000, bytes.fromhex("e80f000000"), "bake_scenery"),
    (0x004151E1 - 0x400000, bytes.fromhex("e80af5ffff"), "bake_obj_a"),
    (0x004151F2 - 0x400000, bytes.fromhex("e819000000"), "bake_obj_b"),
    (0x00414BFE - 0x400000, bytes.fromhex("e80d000000"), "bake_load_a"),
    (0x0041587E - 0x400000, bytes.fromhex("e80d000000"), "bake_bld_a"),
    (0x0041585C - 0x400000, bytes.fromhex("e8df030000"), "bake_bld_b"),
    (0x004324DF - 0x400000, bytes.fromhex("e87c3bfeff"), "bake_load_b1"),
    (0x0043254D - 0x400000, bytes.fromhex("e80e3bfeff"), "bake_load_b2"),
    (0x00432586 - 0x400000, bytes.fromhex("e8d53afeff"), "bake_load_b3"),
    (0x004325FD - 0x400000, bytes.fromhex("e85e3afeff"), "bake_load_b4"),
    (0x0041A11E - 0x400000, bytes.fromhex("e80d000000"), "restore_load"),
    (0x00418AE8 - 0x400000, bytes.fromhex("e863120000"), "restore_tile"),
    (0x0041F2AA - 0x400000, bytes.fromhex("e8f1abffff"), "restore_rect"),
    (0x0041A712 - 0x400000, bytes.fromhex("e829480800"), "unmap_a"),
    (0x0041AC8F - 0x400000, bytes.fromhex("e8ac420800"), "unmap_b"),
    (0x0041B642 - 0x400000, bytes.fromhex("e8f9380800"), "unmap_c"),
    (SPRITE2_SITE_VA - 0x400000, bytes.fromhex("e862d1ffff"), "sprite2"),
    (SPRITE01_SITE_VA - 0x400000, bytes.fromhex("e8fcb4ffff"), "sprite01"),
    (SPRITE01K_SITE_VA - 0x400000, bytes.fromhex("e86b9effff"), "sprite01k"),
]
# (va, kind): each conversion's resume point, the loops' closing rdtsc
FAST_RESUMES = [(CONV_END_VA, "conv"),
                *((v[3], k) for k, v in FAST_V3.items())]


def rdata_tail_padding(data):
    """(file_off, va, length) of the file-backed padding after .rdata's
    virtual content, or None."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
    for i in range(nsec):
        o = pe + 24 + optsz + i * 40
        if data[o:o + 8].rstrip(b"\0") == b".rdata":
            vs, rva, rs, rp = struct.unpack_from("<4I", data, o + 8)
            if vs >= rs:
                return None
            return rp + vs, base + rva + vs, rs - vs
    return None


def build_fast_imports(data, sec_va):
    """.fastr's first 0x400 bytes: the import directory, the INT and the
    names; and the IAT's bytes on disk (a copy of the INT). Returns
    (blob, iat, {"dll": va, "init": va})."""
    base = 0x400000
    rva, size = FAST_IMPORT_DIR
    old = bytes(data[rva:rva + size])              # .rdata: file offset == RVA
    blob = bytearray(0x400)
    blob[FAST_DIR_OFF:FAST_DIR_OFF + size - 20] = old[:size - 20]
    names_at = FAST_NAMES_OFF
    hints = []
    for name in FAST_IMPORTS:
        hints.append(sec_va - base + names_at)
        entry = b"\0\0" + name + b"\0"
        entry += b"\0" * (len(entry) & 1)
        blob[names_at:names_at + len(entry)] = entry
        names_at += len(entry)
    strings = {}
    for key, s in (("k32", b"KERNEL32.dll"), ("dll", FAST_DLL_NAME),
                   ("init", FAST_INIT_NAME)):
        strings[key] = sec_va + names_at
        blob[names_at:names_at + len(s) + 1] = s + b"\0"
        names_at += (len(s) + 1 + 3) & ~3
    if names_at > FAST_LOADER_OFF:
        raise ValueError("import names overflow their slot")
    int_ = struct.pack(f"<{len(hints) + 1}I", *hints, 0)
    assert len(int_) == FAST_IAT_SIZE
    blob[FAST_INT_OFF:FAST_INT_OFF + len(int_)] = int_
    struct.pack_into("<5I", blob, FAST_DIR_OFF + size - 20,
                     sec_va - base + FAST_INT_OFF, 0, 0,
                     strings["k32"] - base, FAST_IAT_VA - base)
    return bytes(blob), int_, {"dll": strings["dll"], "init": strings["init"]}


def build_fast_loader(va, dll_name_va, init_name_va):
    """Reached by WinMain's call of App::App: ecx (this) and the stack are
    kept, so it ends with a jmp to App::App. LoadLibraryA the DLL; if found,
    GetProcAddress blr_init; if found, blr_init(BLR_ABI, &FAST_HOOK_BG,
    &FAST_HOOK_FLUSH, FAST_MORE, FAST_NIGHT, FAST_GROUND, FAST_SPRITE,
    FAST_UNLIT, FAST_SPRITE01). Sets FAST_STATUS to 1 (no DLL), 2 (no
    blr_init, or it declined: all eighteen hooks are zeroed, whatever it
    wrote) or 3. Unless 3, pins the main
    thread to one core itself (SetThreadAffinityMask(GetCurrentThread(),
    1)): with the multi-core
    option DDrawCompat's CpuAffinity is `app`, so this pin keeps the old
    game's timing protection when the DLL is missing or fails. At 3
    blr_init has pinned it."""
    iat = [FAST_IAT_VA + 4 * i for i in range(4)]
    a = _Asm(va)
    a.emit("51")                                   # push ecx
    a.emit("68", dll_name_va)                      # push "BeachLifeRender.dll"
    a.emit("ff15", iat[0])                         # call [LoadLibraryA]
    a.emit("85c0")                                 # test eax, eax
    a.jcc32(0x74, "no_dll")                        # past eighteen slot clears: near
    a.emit("68", init_name_va)                     # push "blr_init"
    a.emit("50")                                   # push eax (the module)
    a.emit("ff15", iat[1])                         # call [GetProcAddress]
    a.emit("85c0")
    a.jcc8(0x74, "declined")
    a.emit("68", FAST_SPRITE01)                    # push sprite01_out
    a.emit("68", FAST_UNLIT)                       # push unlit_out
    a.emit("68", FAST_SPRITE)                      # push sprite_out
    a.emit("68", FAST_GROUND)                      # push ground_out
    a.emit("68", FAST_NIGHT)                       # push night_out
    a.emit("68", FAST_MORE)                        # push more_out
    a.emit("68", FAST_HOOK_FLUSH)                  # push &flush
    a.emit("68", FAST_HOOK_BG)                     # push &hooks
    a.emit("6a" + f"{BLR_ABI:02x}")                # push BLR_ABI
    a.emit("ffd0")                                 # call eax (cdecl)
    a.emit("83c424")                               # add esp, 0x24 (nine arguments)
    a.emit("85c0")
    a.jcc8(0x74, "declined")
    a.emit("c705", FAST_STATUS, 3)                 # mov [status], 3
    a.jmp32("done")                                # past eighteen clears: near
    a.label("declined")
    a.emit("33c0")                                 # xor eax, eax (free here)
    for slot in FAST_SLOTS:                        # whatever blr_init wrote
        a.emit("a3", slot)                         # mov [slot], eax
    a.emit("c705", FAST_STATUS, 2)
    a.jcc8(0xEB, "pin")
    a.label("no_dll")
    a.emit("c705", FAST_STATUS, 1)
    a.label("pin")
    a.emit("ff15", iat[2])                         # call [GetCurrentThread]
    a.emit("6a01")                                 # push 1 (CPU 0)
    a.emit("50")                                   # push eax (the thread)
    a.emit("ff15", iat[3])                         # call [SetThreadAffinityMask]
    a.label("done")
    a.emit("59")                                   # pop ecx
    a.emit("e9")
    a.b += _rel32(APP_CTOR_VA, va + len(a.b) + 4)  # jmp App::App
    return a.bytes()


def build_fast_thunks(bg_va, conv_va):
    """(background thunk, conversion thunk).

    Background: the new target of the call at 0x0040C503, the stack exactly
    as the original sees it (return address, 11 cdecl arguments): jmp to the
    hook, or to 0x00401350. eax is free: 0x00401350 loads it first.

    Conversion: the 10 bytes at 0x0040FBD1 become jmp + 5 NOPs. With no hook
    it replays them (cmp [esi+0x44],1 / jne 0x0040FCC0 / else 0x0040FBDB).
    Otherwise it calls the hook with (dst, pitch, src, light, lut, width,
    rows, is555) from the frame, is555 = ([esi+0x44] == 1) as 0 or 1, and
    resumes at 0x0040FDA0. eax, ecx, edx are free at the site (both loops
    load them first) and after 0x0040FDA0 (rdtsc writes eax/edx, ecx is
    written before it is read, esi is reloaded from [ebp-0x20]); ebx, esi,
    edi and ebp survive the cdecl call."""
    bg = build_fast_copy_thunk(bg_va, FAST_HOOK_BG, BG_COPY_VA)

    a = _Asm(conv_va)

    def jmp(op, target):
        a.emit(op)
        a.b += _rel32(target, conv_va + len(a.b) + 4)

    a.emit("a1", FAST_HOOK_CONV)                   # mov eax, [hook]
    a.emit("85c0")
    a.jcc8(0x75, "hooked")
    a.emit("837e4401")                             # cmp dword [esi+0x44], 1
    jmp("0f85", CONV_565_VA)                       # jne 0x0040FCC0
    jmp("e9", CONV_555_VA)                         # jmp 0x0040FBDB
    a.label("hooked")
    a.emit("33c9")                                 # xor ecx, ecx
    a.emit("837e4401")                             # cmp dword [esi+0x44], 1
    a.emit("0f94c1")                               # sete cl
    a.emit("51")                                   # push is555
    a.emit("ff75e8")                               # push [ebp-0x18]  rows
    a.emit("ff75f0")                               # push [ebp-0x10]  width
    a.emit("ff75f4")                               # push [ebp-0xc]   lut
    a.emit("ff75fc")                               # push [ebp-4]     light
    a.emit("ff75e4")                               # push [ebp-0x1c]  src
    a.emit("ff75f8")                               # push [ebp-8]     pitch
    a.emit("ff75ec")                               # push [ebp-0x14]  dst
    a.emit("ffd0")                                 # call eax
    a.emit("83c420")                               # add esp, 0x20
    jmp("e9", CONV_END_VA)                         # jmp 0x0040FDA0
    return bg, a.bytes()


def build_fast_copy_thunk(va, slot, copy_va):
    """A background copy's thunk, the new target of its call: the stack
    exactly as the copy sees it (return address, 11 cdecl arguments). jmp to
    the hook in `slot`, or to the copy (copy_va) when the slot is 0. eax is
    free: 0x00401350 and 0x00401550 both load it before reading it, and
    0x0040C420, their caller, returns nothing its caller reads. The stamps
    and the sprite blitters (versions 4, 6 and 8) reuse this shape; each
    loads eax before reading it too."""
    a = _Asm(va)
    a.emit("a1", slot)                             # mov eax, [hook]
    a.emit("85c0")                                 # test eax, eax
    a.jcc8(0x74, "orig")
    a.emit("ffe0")                                 # jmp eax
    a.label("orig")
    a.emit("e9")
    a.b += _rel32(copy_va, va + len(a.b) + 4)
    return a.bytes()


def build_fast_v3_thunk(va, kind):
    """A version-3 conversion's thunk (FAST_V3[kind]), the target of the jmp
    that replaces the site's bytes (the rest of them become NOPs).

    It saves eax, ecx and edx first. With a hook in the slot it pushes the
    hook's arguments (eight for the lit conversion and the hazes, seven for
    the unlit conversions: the frame's values, the haze's pitch from ecx,
    is555 = ([esi+0x44] == 1) as 0 or 1), calls it (cdecl; ebx, esi, edi
    and ebp survive it) and pops exactly what it pushed, 4 * len(args), so
    esp is the site's again on both paths. Every push reads ebp or a
    register, never esp, so the growing stack does not move what the later
    pushes read. On 1 it drops the saved registers and resumes at the
    loops' closing rdtsc, where only ebp and esp are live. With no hook, or
    on 0 (a precondition failed, nothing written), it restores eax, ecx and
    edx and replays the replaced instructions -- cmp (and the haze's
    mov [ebp-8],ecx), jne to the 565 loop, else the 555 loop -- so the
    original runs with every register as it was at the site. The slot is
    read once, so an A/B tool clearing it meanwhile cannot make it call 0."""
    site, at555, at565, resume, slot, args, replay = FAST_V3[kind]
    a = _Asm(va)

    def jmp(op, target):
        a.emit(op)
        a.b += _rel32(target, va + len(a.b) + 4)

    a.emit("50" "51" "52")                         # push eax / ecx / edx
    a.emit("a1", slot)                             # mov eax, [hook]
    a.emit("85c0")                                 # test eax, eax
    a.jcc8(0x74, "orig")
    for arg in reversed(args):
        if arg == "is555":
            a.emit("33d2")                         # xor edx, edx
            a.emit("837e4401")                     # cmp dword [esi+0x44], 1
            a.emit("0f94c2")                       # sete dl
            a.emit("52")                           # push edx
        elif arg == "ecx":
            a.emit("51")                           # push ecx (the site's)
        else:
            assert -0x80 <= arg < 0
            a.emit("ff75" + f"{arg & 0xFF:02x}")   # push [ebp+arg]
    a.emit("ffd0")                                 # call eax
    assert 0 < 4 * len(args) < 0x80
    a.emit("83c4" + f"{4 * len(args):02x}")        # add esp, 4 * len(args)
    a.emit("85c0")                                 # test eax, eax
    a.jcc8(0x75, "done")
    a.label("orig")
    a.emit("5a" "59" "58")                         # pop edx / ecx / eax
    a.emit(replay)                                 # the replaced instructions
    jmp("0f85", at565)                             # jne the 565 loop
    jmp("e9", at555)                               # jmp the 555 loop
    a.label("done")
    a.emit("83c40c")                               # add esp, 0xC (dead now)
    jmp("e9", resume)                              # jmp the closing rdtsc
    return a.bytes()


def build_fast_flush_thunk(va):
    """The new target of the jmp at 0x0041B319, the background tile loop's
    only exit (the empty loop's jge at 0x0041B244 and the fall-through at
    0x0041B313 both reach it): call the flush hook, if any, which runs the
    queued tile copies; then replay the 5 replaced bytes (lea ecx,[esp+0x38];
    push ecx) and resume at 0x0041B31E. 0x0040CCB0 then draws into the same
    buffer, so the batch is complete before it runs.

    pushad/popad keep every general register, and pushfd/popfd the flags:
    the hook is C code, free to change any of them, and the thunk's own
    `test` changes the flags. (They are dead at the site anyway: the next
    flag reader, `test al,al` at 0x0041B329, follows a call.) After popfd esp
    is the site's again, so the replayed lea reads exactly what the original
    read, and the push leaves esp 4 lower, as the original did."""
    a = _Asm(va)
    a.emit("9c")                                   # pushfd
    a.emit("60")                                   # pushad
    a.emit("a1", FAST_HOOK_FLUSH)                  # mov eax, [flush]
    a.emit("85c0")                                 # test eax, eax
    a.jcc8(0x74, "skip")
    a.emit("ffd0")                                 # call eax (cdecl, no arguments)
    a.label("skip")
    a.emit("61")                                   # popad
    a.emit("9d")                                   # popfd
    a.emit("8d4c2438")                             # lea ecx, [esp+0x38]
    a.emit("51")                                   # push ecx
    a.emit("e9")
    a.b += _rel32(FLUSH_RESUME_VA, va + len(a.b) + 4)
    return a.bytes()


def build_fast_light_thunk(va, slot, target):
    """A night-light flush thunk (version 4), the new target of a call whose
    original target is `target`: call the hook in `slot` (the light sync or
    the end-of-frame flush), if any, then jmp to `target`. The call has
    pushed its return address, so `target` sees the stack exactly as the
    pristine call left it; pushad/popad keep every general register (the
    targets read their arguments and ecx, `this` at 0x0043A160) and
    pushfd/popfd the flags, as build_fast_flush_thunk does. The slot is read
    once, so an A/B tool clearing it meanwhile cannot make it call 0."""
    a = _Asm(va)
    a.emit("9c")                                   # pushfd
    a.emit("60")                                   # pushad
    a.emit("a1", slot)                             # mov eax, [hook]
    a.emit("85c0")                                 # test eax, eax
    a.jcc8(0x74, "skip")
    a.emit("ffd0")                                 # call eax (cdecl, no arguments)
    a.label("skip")
    a.emit("61")                                   # popad
    a.emit("9d")                                   # popfd
    a.emit("e9")
    a.b += _rel32(target, va + len(a.b) + 4)       # jmp the original target
    return a.bytes()


def build_fast_night_thunks(sec_va):
    """{.fastr offset: thunk} for the night sites (FAST_NIGHT_SITES): one per
    offset, so the two calls of a stamp share theirs. A stamp's thunk is the
    background copy's shape (jmp to the hook, which queues the stamp and
    returns to the caller, or to the stamp; eax is free: both stamps load it
    before reading it, and no caller reads what they return); a light
    flush's is build_fast_light_thunk."""
    out = {}
    for kind, (_, target, slot, off) in FAST_NIGHT_SITES.items():
        if kind.startswith("stamp"):
            blob = build_fast_copy_thunk(sec_va + off, slot, target)
        else:
            blob = build_fast_light_thunk(sec_va + off, slot, target)
        assert out.get(off, blob) == blob
        out[off] = blob
    return out


def build_fast_frame_thunk(va, slot, target):
    """A background-cache frame thunk (version 5), the new target of a call
    whose original target is `target`: build_fast_light_thunk's shape, with
    the hook given one cdecl argument, a pointer to the saved frame:

        pushfd; pushad; mov eax,[slot]; test eax,eax; jz skip;
        push esp; call eax; add esp,4;
        skip: popad; popfd; jmp target

    `push esp` pushes esp as it was before the push: the address of pushad's
    frame (dll.c BlrHookFrame): edi, esi, ebp, esp, ebx, edx, ecx, eax, then
    the flags, the call's return address (site + 5) and its stack arguments.
    pushad/popad keep every general register and pushfd/popfd the flags, so
    `target` sees the stack and registers exactly as the pristine call left
    them. The slot is read once, so an A/B tool clearing it meanwhile cannot
    make it call 0."""
    a = _Asm(va)
    a.emit("9c")                                   # pushfd
    a.emit("60")                                   # pushad
    a.emit("a1", slot)                             # mov eax, [hook]
    a.emit("85c0")                                 # test eax, eax
    a.jcc8(0x74, "skip")
    a.emit("54")                                   # push esp (the saved frame)
    a.emit("ffd0")                                 # call eax (cdecl, one argument)
    a.emit("83c404")                               # add esp, 4
    a.label("skip")
    a.emit("61")                                   # popad
    a.emit("9d")                                   # popfd
    a.emit("e9")
    a.b += _rel32(target, va + len(a.b) + 4)       # jmp the original target
    return a.bytes()


def build_fast_ground_thunks(sec_va):
    """{.fastr offset: thunk} for the ground sites (FAST_GROUND_SITES): one
    frame thunk per target, shared by the calls of that target."""
    out = {}
    for _, (_, target, slot, off) in FAST_GROUND_SITES.items():
        blob = build_fast_frame_thunk(sec_va + off, slot, target)
        assert out.get(off, blob) == blob
        out[off] = blob
    return out


def _fast_ground_refs(data):
    """Every other way into a ground target: [(where, target)] for each byte
    offset in .text that decodes as an e8 / e9 rel32 to one of the eleven
    targets, other than the sites' own calls (a byte-level scan: a superset
    of the real calls and jumps), and for each dword anywhere in the image
    equal to one (a pointer or a jump table)."""
    targets = set(FAST_GROUND_TARGETS)
    sites = {site for site, *_ in FAST_GROUND_SITES.values()}
    sec_off, sec_va, size = _find_section(data, b".text")
    text = bytes(data[sec_off:sec_off + size])
    out = []
    for op in (0xE8, 0xE9):
        i = text.find(op)
        while 0 <= i <= size - 5:
            t = (sec_va + i + 5 + struct.unpack_from("<i", text, i + 1)[0]) & 0xFFFFFFFF
            if t in targets and sec_va + i not in sites:
                out.append((f"a rel32 at 0x{sec_va + i:08X}", t))
            i = text.find(op, i + 1)
    image = bytes(data)
    for t in FAST_GROUND_TARGETS:
        at = image.find(struct.pack("<I", t))
        if at >= 0:
            out.append((f"a dword at file 0x{at:06X}", t))
    return out


def _fast_sprite_refs(data):
    """Every other way into a sprite blitter (FAST_SPRITE_SITES: 0x00405B20,
    0x00403F60, 0x00402880): [(where, target)] for each byte offset in every
    executable section that decodes as an e8 / e9 rel32 or an 0f 8x jcc
    rel32 to one, other than its site's own call (a byte-level scan: a
    superset of the real calls and jumps), and for each dword anywhere in
    the image equal to one (a pointer or a jump table)."""
    site_of = {t: site for site, t, _, _ in FAST_SPRITE_SITES.values()}
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
    out = []
    for s in range(nsec):
        o = pe + 24 + optsz + 40 * s
        _, rva, rs, rp = struct.unpack_from("<4I", data, o + 8)
        if not struct.unpack_from("<I", data, o + 36)[0] & 0x20000000:
            continue                                # not executable
        raw, va0 = bytes(data[rp:rp + rs]), base + rva
        for op, n, jcc in ((0xE8, 5, False), (0xE9, 5, False), (0x0F, 6, True)):
            i = raw.find(op)
            while 0 <= i <= len(raw) - n:
                if not jcc or 0x80 <= raw[i + 1] <= 0x8F:
                    t = (va0 + i + n + struct.unpack_from("<i", raw, i + n - 4)[0]) \
                        & 0xFFFFFFFF
                    if t in site_of and va0 + i != site_of[t]:
                        out.append((f"a rel32 at 0x{va0 + i:08X}", t))
                i = raw.find(op, i + 1)
    for t in site_of:
        at = bytes(data).find(struct.pack("<I", t))
        if at >= 0:
            out.append((f"a dword at file 0x{at:06X}", t))
    return out


def _pe_dir(data, index):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    return pe + 24 + 96 + 8 * index


def apply_fast_render(data):
    """Add .fastr and hook the thirty-six sites. Raises ValueError, writing
    nothing, if any check fails."""
    for off, orig, kind in FAST_SITES:
        if bytes(data[off:off + len(orig)]) != orig:
            raise ValueError(f"0x{off:06X} ({kind}) does not hold its pristine bytes")
    for kind, (site, target, _, _) in (*FAST_NIGHT_SITES.items(),
                                       *FAST_GROUND_SITES.items(),
                                       *FAST_SPRITE_SITES.items()):
        off = site - 0x400000                       # a call of `target`: checked
        if bytes(data[off:off + 5]) != b"\xe8" + _rel32(target, site + 5):
            raise ValueError(f"0x{off:06X} ({kind}) is not a call of 0x{target:08X}")
    for where, target in _fast_ground_refs(data):
        raise ValueError(f"{where} reaches 0x{target:08X}, a ground target, "
                         f"past its hooked calls")
    for where, target in _fast_sprite_refs(data):
        raise ValueError(f"{where} reaches 0x{target:08X}, a sprite blitter, "
                         f"past its hooked call")
    for va, kind in FAST_RESUMES:
        off = va - 0x400000
        if bytes(data[off:off + 2]) != CONV_END_ORIG:
            raise ValueError(f"0x{off:06X} is not the {kind} loops' rdtsc")
    if struct.unpack_from("<2I", data, _pe_dir(data, 1)) != FAST_IMPORT_DIR:
        raise ValueError("the import directory is not the pristine one")
    rva, size = FAST_IMPORT_DIR
    if any(data[rva + size - 20:rva + size]):
        raise ValueError("the import directory does not end in a null descriptor")
    if struct.unpack_from("<2I", data, _pe_dir(data, 12)) != FAST_IAT_DIR:
        raise ValueError("the IAT directory is not the pristine one")
    rtail = rdata_tail_padding(data)
    if rtail is None:
        raise ValueError("no .rdata tail padding for the new IAT")
    iat_off = rtail[0] + (FAST_IAT_VA - rtail[1])
    if not (rtail[1] <= FAST_IAT_VA and
            FAST_IAT_VA + FAST_IAT_SIZE <= rtail[1] + rtail[2]):
        raise ValueError(f"IAT at 0x{FAST_IAT_VA:08X} is outside .rdata's tail padding")
    # rdata_tail_padding's length is SizeOfRawData - VirtualSize, but the
    # loader maps .rdata only to VirtualSize rounded up to a page: the IAT
    # must end on that page.
    if FAST_IAT_VA + FAST_IAT_SIZE > (rtail[1] + 0xFFF) & ~0xFFF:
        raise ValueError(f"IAT at 0x{FAST_IAT_VA:08X} is past .rdata's mapped pages")
    if any(data[iat_off:iat_off + FAST_IAT_SIZE]):
        raise ValueError(f"IAT slot 0x{FAST_IAT_VA:08X} is not all zeros")
    tail = data_tail_padding(data)
    if tail is None:
        raise ValueError("no writable .data tail for the fast-render state")
    lo = wide_state_va(data) + ST_SIZE               # clear of --wide-zoom's block
    hi = min(tail[0] + tail[1], RADAR_TIER_STATE)    # and of --hud-scale's
    if not (lo <= FAST_STATE_VA and FAST_STATE_VA + FAST_STATE_SIZE <= hi):
        raise ValueError(f"state at 0x{FAST_STATE_VA:08X} is outside .data's free tail")

    work = bytearray(data)
    sec_off, sec_va = add_section(work, FAST_SECTION_NAME, FAST_SECTION_SIZE)
    imports, iat, names = build_fast_imports(work, sec_va)
    loader_va = sec_va + FAST_LOADER_OFF
    bg_va, conv_va = sec_va + FAST_BG_OFF, sec_va + FAST_CONV_OFF
    loader = build_fast_loader(loader_va, names["dll"], names["init"])
    bg, conv = build_fast_thunks(bg_va, conv_va)
    flush_va = sec_va + FAST_FLUSH_OFF
    flush = build_fast_flush_thunk(flush_va)
    bg1_va = sec_va + FAST_BG1_OFF
    bg1 = build_fast_copy_thunk(bg1_va, FAST_HOOK_BG1, BG1_COPY_VA)
    v3_off = {"conv0": FAST_CONV0_OFF, "haze": FAST_HAZE_OFF, "haze0": FAST_HAZE0_OFF,
              "convu": FAST_CONVU_OFF, "conv0u": FAST_CONV0U_OFF}
    v3 = {k: build_fast_v3_thunk(sec_va + o, k) for k, o in v3_off.items()}
    night = build_fast_night_thunks(sec_va)
    ground = build_fast_ground_thunks(sec_va)
    # the sprite thunks: the zoom-2 one (version 6) after the frame thunks,
    # the zoom 0/1 ones (version 8) after the unlit rooms
    for _, target, slot, off in FAST_SPRITE_SITES.values():
        ground[off] = build_fast_copy_thunk(sec_va + off, slot, target)
    # the unlit thunks (version 7) after the sprite's, each in a 0x80 room
    ground[FAST_CONVU_OFF] = v3["convu"]
    ground[FAST_CONV0U_OFF] = v3["conv0u"]
    assert not set(night) & set(ground)
    night.update(ground)                           # the night thunks, the ground's,
    night_offs = sorted(night) + [FAST_SECTION_SIZE]  # the sprites', the unlit ones
    night_ends = dict(zip(night_offs, night_offs[1:]))
    for k in ("convu", "conv0u"):                  # a room each, not the rest of .fastr
        night_ends[v3_off[k]] = min(night_ends[v3_off[k]], v3_off[k] + FAST_V3_ROOM)
    for at, blob, end in ((0, imports, FAST_LOADER_OFF),
                          (FAST_LOADER_OFF, loader, FAST_BG_OFF),
                          (FAST_BG_OFF, bg, FAST_CONV_OFF),
                          (FAST_CONV_OFF, conv, FAST_FLUSH_OFF),
                          (FAST_FLUSH_OFF, flush, FAST_BG1_OFF),
                          (FAST_BG1_OFF, bg1, FAST_CONV0_OFF),
                          (FAST_CONV0_OFF, v3["conv0"], FAST_HAZE_OFF),
                          (FAST_HAZE_OFF, v3["haze"], FAST_HAZE0_OFF),
                          (FAST_HAZE0_OFF, v3["haze0"], night_offs[0]),
                          *((o, night[o], e) for o, e in night_ends.items())):
        if at + len(blob) > end:
            raise ValueError(f".fastr+0x{at:X}: {len(blob)} bytes overflow the slot")
        if any(work[sec_off + at:sec_off + at + len(blob)]):
            raise ValueError(f".fastr+0x{at:X} is not all zeros")
        work[sec_off + at:sec_off + at + len(blob)] = blob
    struct.pack_into("<2I", work, _pe_dir(work, 1), sec_va - 0x400000,
                     11 * 20)
    work[iat_off:iat_off + FAST_IAT_SIZE] = iat
    iat_rva = FAST_IAT_DIR[0]
    struct.pack_into("<2I", work, _pe_dir(work, 12), iat_rva,
                     FAST_IAT_VA + FAST_IAT_SIZE - 0x400000 - iat_rva)

    def call(site_va, target):
        return b"\xe8" + _rel32(target, site_va + 5)

    sites = {"loader": call(LOADER_SITE_VA, loader_va),
             "bg": call(BG_SITE_VA, bg_va),
             "conv": b"\xe9" + _rel32(conv_va, CONV_SITE_VA + 5) + b"\x90" * 5,
             "flush": b"\xe9" + _rel32(flush_va, FLUSH_SITE_VA + 5),
             "bg1": call(BG1_SITE_VA, bg1_va),
             **{k: call(site, sec_va + off)
                for k, (site, _, _, off) in (*FAST_NIGHT_SITES.items(),
                                             *FAST_GROUND_SITES.items(),
                                             *FAST_SPRITE_SITES.items())}}
    for off, orig, kind in FAST_SITES:
        if kind in v3_off:                         # jmp thunk, then NOPs
            site = FAST_V3[kind][0]
            sites[kind] = (b"\xe9" + _rel32(sec_va + v3_off[kind], site + 5)
                           + b"\x90" * (len(orig) - 5))
    for off, orig, kind in FAST_SITES:
        assert len(sites[kind]) == len(orig)
        work[off:off + len(orig)] = sites[kind]
    data[:] = work

    print(f"  new section {FAST_SECTION_NAME.decode()} at file 0x{sec_off:X} / "
          f"VA 0x{sec_va:08X}: imports KERNEL32 LoadLibraryA, GetProcAddress, "
          f"GetCurrentThread, SetThreadAffinityMask")
    print(f"  0x{iat_off:06X}  their IAT, in .rdata's tail padding (VA "
          f"0x{FAST_IAT_VA:08X}); the IAT directory grown over it")
    print(f"  0x{LOADER_SITE_VA - 0x400000:06X}  WinMain: call App::App -> "
          f"call 0x{loader_va:08X} (loads {FAST_DLL_NAME.decode()}, then App::App)")
    print(f"  0x{BG_SITE_VA - 0x400000:06X}  call 0x{BG_COPY_VA:08X} -> "
          f"call 0x{bg_va:08X} (the background copy, or its hook)")
    print(f"  0x{CONV_SITE_VA - 0x400000:06X}  the conversion loops -> "
          f"jmp 0x{conv_va:08X} (the hook, then 0x{CONV_END_VA:08X})")
    print(f"  0x{FLUSH_SITE_VA - 0x400000:06X}  the tile loop's exit -> "
          f"jmp 0x{flush_va:08X} (the flush hook, then 0x{FLUSH_RESUME_VA:08X})")
    print(f"  0x{BG1_SITE_VA - 0x400000:06X}  call 0x{BG1_COPY_VA:08X} -> "
          f"call 0x{bg1_va:08X} (the zoom 0/1 background copy, or its hook)")
    for kind, name in (("conv0", "the zoom-0 conversion"),
                       ("haze", "the zoom 1/2 haze"), ("haze0", "the zoom-0 haze"),
                       ("convu", "the zoom 1/2 unlit conversion"),
                       ("conv0u", "the zoom-0 unlit conversion")):
        site, _, _, resume, *_ = FAST_V3[kind]
        print(f"  0x{site - 0x400000:06X}  {name}'s loops -> jmp "
              f"0x{sec_va + v3_off[kind]:08X} (the hook, then 0x{resume:08X})")
    for kind, (site, target, slot, off) in FAST_NIGHT_SITES.items():
        what = ("its hook, or the stamp" if kind.startswith("stamp")
                else f"the light {'flush' if kind == 'light_end' else 'sync'}, then the call")
        print(f"  0x{site - 0x400000:06X}  call 0x{target:08X} -> call "
              f"0x{sec_va + off:08X} ({what}; slot 0x{slot:08X})")
    for kind, (site, target, slot, off) in FAST_GROUND_SITES.items():
        what = "the dirty hook" if slot == FAST_HOOK_DIRTY else "the unmap hook"
        print(f"  0x{site - 0x400000:06X}  call 0x{target:08X} -> call "
              f"0x{sec_va + off:08X} ({kind}: {what} with the frame, then the call; "
              f"slot 0x{slot:08X})")
    for kind, (site, target, slot, off) in FAST_SPRITE_SITES.items():
        what = {"sprite2": "the zoom-2 sprite blitter",
                "sprite01": "the zoom 0/1 sprite blitter",
                "sprite01k": "the zoom 0/1 keyline sprite blitter"}[kind]
        print(f"  0x{site - 0x400000:06X}  call 0x{target:08X} -> call "
              f"0x{sec_va + off:08X} ({what}, or its port; slot 0x{slot:08X})")
    print(f"  hooks at 0x{FAST_HOOK_BG:08X} / 0x{FAST_HOOK_CONV:08X} / "
          f"0x{FAST_HOOK_FLUSH:08X}, 0x{FAST_MORE:08X}..0x{FAST_HOOK_HAZE0 + 3:08X}, "
          f"0x{FAST_NIGHT:08X}..0x{FAST_HOOK_LIGHT_SYNC + 3:08X} (the night group), "
          f"0x{FAST_GROUND:08X}..0x{FAST_HOOK_UNMAP + 3:08X} (the ground group) and "
          f"0x{FAST_HOOK_SPRITE2:08X} (the sprite port), "
          f"0x{FAST_UNLIT:08X}..0x{FAST_HOOK_CONV0U + 3:08X} (the unlit conversions), "
          f"0x{FAST_SPRITE01:08X}..0x{FAST_HOOK_SPRITE01K + 3:08X} (the zoom 0/1 "
          f"sprite port), "
          f"status at 0x{FAST_STATUS:08X} (.data tail); interface version {BLR_ABI}")


def parse_res(s):
    try:
        w, h = s.lower().split("x")
        return int(w), int(h)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected WxH, got {s!r}")


def detect_native():
    """Native desktop resolution, DPI-aware."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    u = ctypes.windll.user32
    return u.GetSystemMetrics(0), u.GetSystemMetrics(1)


def auto_targets(native):
    """Build a 4-slot ladder topping out at the native resolution."""
    nw, nh = native
    below = [r for r in LADDER if r[1] < nh and r[0] < nw]
    slot3 = native
    slot2 = below[-1] if below else (1280, 720)
    # Lower pair: two rungs under slot2 whose heights differ by <= 127.
    lower = [r for r in below if r[1] < slot2[1] and r[0] < slot2[0]]
    if len(lower) >= 2:
        slot0, slot1 = lower[-2], lower[-1]
        if abs(slot1[1] - slot0[1]) > 127:
            slot0, slot1 = (1280, 720), (1366, 768)
    elif len(lower) == 1:
        slot0, slot1 = lower[0], (640, 480)
    else:
        slot0, slot1 = (640, 480), (800, 600)
    return {0: slot0, 1: slot1, 2: slot2, 3: slot3}


def check_constraints(t):
    """t: {slot: (w, h)} for all four slots."""
    ok = True
    ws = {s: t[s][0] for s in range(4)}
    hs = {s: t[s][1] for s in range(4)}

    for axis, v in (("width", ws), ("height", hs)):
        for low in (0, 1):
            if v[low] >= v[2]:
                print(f"  CONSTRAINT: slot{low} {axis} {v[low]} must be < "
                      f"slot2 {axis} {v[2]} (binary-search pivot)")
                ok = False
        if v[2] >= v[3]:
            print(f"  CONSTRAINT: slot2 {axis} {v[2]} must be < slot3 {axis} {v[3]}")
            ok = False
        if len(set(v.values())) != 4:
            print(f"  CONSTRAINT: all four {axis}s must be distinct, got "
                  f"{sorted(v.values())}")
            ok = False

    delta = hs[1] - hs[0]
    if delta == 0 or not (-128 <= delta <= 127):
        print(f"  CONSTRAINT: slot1 height - slot0 height = {delta}; the "
              f"dispatcher encodes this as a single signed byte, so it must be "
              f"in -128..127 and non-zero.")
        print(f"              Pick slot0/slot1 heights within 127 of each other "
              f"(e.g. 720 and 768).")
        ok = False
    return ok


class PatchError(ValueError):
    """A patch that cannot be applied. `printed` is True when the failing step
    already printed its own explanation; patch() prints the message otherwise."""

    def __init__(self, message, printed=False):
        super().__init__(message)
        self.printed = printed


def patch_image(image, targets, *, sea=None, maps_root=None, check_md5=True,
                src_name="the image", cap_zoom=False, zoom_fix=None,
                camera_fix=False, frontend=None, loading_bar=None,
                loading_screens=None, photo_mode=False, credits_font=None,
                cursors=None, controls=False, wide_zoom=False, hud_scale=False,
                fast_render=False):
    """The patcher as a function on bytes: returns the patched image.

    The keywords from cap_zoom on are patch()'s. `sea` is (table 0x600 bytes,
    keys 96 bytes) for --wide-zoom; with None the table is read from the maps
    under `maps_root`. Raises PatchError (a ValueError) with the text patch()
    prints; check_md5=False skips the pristine check (for images that already
    have a section added)."""
    data = bytearray(image)
    if check_md5:
        md5 = hashlib.md5(data).hexdigest()
        if md5 != EXPECTED_MD5:
            raise PatchError(
                f"ERROR: {src_name} md5 is {md5}\n"
                f"       expected pristine {EXPECTED_MD5}\n"
                "       Patch from the untouched binary, not an already-patched one.")

    if not check_constraints(targets):
        raise PatchError("constraints", printed=True)

    if wide_zoom and (zoom_fix is None or not camera_fix):
        raise PatchError("--wide-zoom needs --zoom-fix (the gate it relaxes) and "
                         "--camera-fix (the clamp it wraps)")

    # Verify every site still holds its pristine value before writing anything.
    ok = True
    mism = []
    for slot in range(4):
        ow, oh = SLOTS[slot]["original"]
        for off, desc in SLOTS[slot]["width"]:
            got = struct.unpack_from("<I", data, off)[0]
            if got != ow:
                mism.append(f"  MISMATCH 0x{off:06X}: found {got}, expected {ow} ({desc})")
                ok = False
        for off, desc in SLOTS[slot]["height"]:
            got = struct.unpack_from("<I", data, off)[0]
            if got != oh:
                mism.append(f"  MISMATCH 0x{off:06X}: found {got}, expected {oh} ({desc})")
                ok = False
    doff, dorig, ddesc = DELTA_SITE
    if data[doff] != dorig:
        mism.append(f"  MISMATCH 0x{doff:06X}: found {data[doff]}, expected {dorig} ({ddesc})")
        ok = False
    if not ok:
        raise PatchError("\n".join(mism + ["Aborting - binary does not match expected layout."]))

    for slot in range(4):
        w, h = targets[slot]
        ow, oh = SLOTS[slot]["original"]
        print(f"slot {slot}: {ow}x{oh} -> {w}x{h}")
        for off, desc in SLOTS[slot]["width"]:
            struct.pack_into("<I", data, off, w)
            print(f"  0x{off:06X}  {ow:>5} -> {w:<5}  {desc}")
        for off, desc in SLOTS[slot]["height"]:
            struct.pack_into("<I", data, off, h)
            print(f"  0x{off:06X}  {oh:>5} -> {h:<5}  {desc}")

    delta = targets[1][1] - targets[0][1]
    data[doff] = delta & 0xFF
    print(f"delta:\n  0x{doff:06X}  {dorig:>5} -> {delta:<5}  {ddesc}")

    if cap_zoom:
        zoff, zorig, znew, zdesc = ZOOM_CAP_SITE
        if data[zoff] != zorig:
            raise PatchError(f"  MISMATCH 0x{zoff:06X}: found {data[zoff]}, "
                             f"expected {zorig}  ({zdesc})")
        data[zoff] = znew
        print(f"zoom cap:\n  0x{zoff:06X}  {zorig:>5} -> {znew:<5}  {zdesc}")

    if zoom_fix is not None:
        print("zoom fix:")
        if not apply_zoom_fix(data, None if zoom_fix == 0 else zoom_fix, wide_zoom):
            raise PatchError("step failed", printed=True)

    if camera_fix:
        print("camera fix:")
        if not apply_camera_fix(data):
            raise PatchError("step failed", printed=True)

    if frontend:
        print("front-end resolution:")
        cl = credits_font[2] if credits_font else None
        if not apply_frontend(data, *frontend, credits_line_h=cl):
            raise PatchError("step failed", printed=True)

    if credits_font:
        print("credits font:")
        if not frontend:
            raise PatchError("  --credits-font needs --frontend (the line rect is sized there)")
        if not apply_credits_font(data, *credits_font):
            raise PatchError("step failed", printed=True)

    if loading_bar:
        print("loading progress bar:")
        if not apply_loading_bar(data, *loading_bar):
            raise PatchError("step failed", printed=True)

    if loading_screens:
        print("loading screen pool:")
        if not apply_loading_screens(data, loading_screens):
            raise PatchError("step failed", printed=True)

    if photo_mode:
        print("photo mode:")
        if not apply_photo_mode(data):
            raise PatchError("step failed", printed=True)

    if cursors:
        print("mouse cursors:")
        if not apply_cursors(data, cursors):
            raise PatchError("step failed", printed=True)

    if controls:
        print("controls:")
        if not apply_controls(data):
            raise PatchError("step failed", printed=True)

    if hud_scale:
        print("HUD scale (the in-game HUD script follows the resolution):")
        try:
            apply_hud_scale(data)
        except ValueError as e:
            raise PatchError(f"  {e}") from e

    if wide_zoom:
        print("wide zoom (zoom level 2 on screens wider than the map):")
        # The sea blocks are chosen from the maps beside the pristine exe --
        # the game root, wherever the tool is run from -- unless the caller
        # hands them in as `sea`.
        # A map that cannot be read must not cost the player the whole
        # remaster: an all-zero table and keys match no map, so every map
        # takes the exe's own fallback -- the row's edge block, mirrored.
        if sea is not None:
            table, keys = sea
            if len(table) != 0x600 or len(keys) != 12 * 8:
                raise PatchError("sea wants (0x600 table bytes, 96 key bytes)")
        else:
            root = maps_root
            print(f"  choosing the sea blocks from the twelve maps under {root} "
                  f"(about 25 s)...")
            try:
                import sea_fill
                table = sea_fill.build_table(root)
                keys = sea_fill.key_bytes(root)
            except Exception as e:                   # noqa: BLE001 -- fail soft
                print(f"  WARNING: cannot read the maps ({type(e).__name__}: {e});")
                print("  every map uses the edge fallback: its own edge blocks, mirrored")
                table, keys = bytes(0x600), bytes(12 * 8)
        try:
            name, _, _, raw = WIDE_SECTION
            sec_off, sec_va = add_section(data, name, raw)
            used = apply_wide_camera(data, sec_off, sec_va, WIDE_CODE_OFF)
            drew = apply_wide_zoom(data, sec_off, sec_va, WIDE_CODE_OFF + used,
                                   table, keys)
            picked = apply_wide_pick(data, sec_off, sec_va,
                                     WIDE_CODE_OFF + used + drew)
            radar = apply_wide_radar(data, sec_off, sec_va,
                                     WIDE_CODE_OFF + used + drew + picked)
        except ValueError as e:
            raise PatchError(f"  {e}") from e
        print(f"  new section {name.decode()} at file 0x{sec_off:X} / VA 0x{sec_va:08X}")
        print(f"  {len(WIDE_CLAMP_CALLERS)} ClampMapPosition calls -> centring wrapper "
              f"({used} bytes at VA 0x{sec_va + WIDE_CODE_OFF:08X})")
        print(f"  DrawMapBlocks: floor-divided ranges, sea fill past the sides "
              f"({drew} bytes; fill table and map keys at the section head)")
        print(f"  ScreenToWorldPoint: the picked point is clamped to the map "
              f"({picked} bytes)")
        print(f"  minimap: the camera rectangle's 12 DrawLine calls are clamped "
              f"to the minimap ({radar} bytes)")

    if hud_scale:
        # After --wide-zoom, so .wzoom keeps its VA and .hudsc goes last.
        print("HUD scale (run-time pictures use their scaled copies):")
        try:
            apply_hud_pictures(data)
        except ValueError as e:
            raise PatchError(f"  {e}") from e
        print("HUD scale (exe code that assumes stock HUD sizes):")
        try:
            apply_hud_geometry(data)
        except ValueError as e:
            raise PatchError(f"  {e}") from e
        print("HUD scale (the minimap follows the tier):")
        try:
            apply_hud_radar(data)
        except ValueError as e:
            raise PatchError(f"  {e}") from e
        print("HUD scale (the controls the exe builds inside widgets):")
        try:
            apply_hud_controls(data)
        except ValueError as e:
            raise PatchError(f"  {e}") from e
        print("HUD scale (BeachLife.ini HudScale survives the game's settings saves):")
        try:
            apply_hud_ini(data)
        except ValueError as e:
            raise PatchError(f"  {e}") from e

    if fast_render:
        # After --hud-scale, so .wzoom and .hudsc keep their VAs and .fastr
        # goes last.
        print("fast render (multi-core rendering through BeachLifeRender.dll):")
        try:
            apply_fast_render(data)
        except ValueError as e:
            raise PatchError(f"  {e}") from e

    return bytes(data)


def patch(src, dst, targets, dry_run=False, cap_zoom=False, zoom_fix=None,
          camera_fix=False, frontend=None, loading_bar=None,
          loading_screens=None, photo_mode=False, credits_font=None,
          cursors=None, controls=False, wide_zoom=False, hud_scale=False,
          fast_render=False):
    image = open(src, "rb").read()
    try:
        data = patch_image(
            image, targets, maps_root=os.path.dirname(os.path.abspath(src)),
            src_name=src, cap_zoom=cap_zoom, zoom_fix=zoom_fix,
            camera_fix=camera_fix, frontend=frontend, loading_bar=loading_bar,
            loading_screens=loading_screens, photo_mode=photo_mode,
            credits_font=credits_font, cursors=cursors, controls=controls,
            wide_zoom=wide_zoom, hud_scale=hud_scale, fast_render=fast_render)
    except PatchError as e:
        if not e.printed:
            print(e)
        return False

    if dry_run:
        print("\n(dry run - nothing written)")
        return True

    open(dst, "wb").write(data)
    print(f"\nWrote {dst}")
    print("\nNext: relabel the dropdown entries, which still show the old text:")
    args = " ".join(f"--slot{s} {targets[s][0]}x{targets[s][1]}" for s in range(4))
    print(f"  python scripts/relabel_resolutions.py {args}")
    return True


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for s in range(4):
        ow, oh = SLOTS[s]["original"]
        ap.add_argument(f"--slot{s}", type=parse_res,
                        help=f"replace {ow}x{oh}")
    ap.add_argument("--preset", choices=sorted(PRESETS),
                    help="use a named set of four resolutions")
    ap.add_argument("--auto", action="store_true",
                    help="detect the desktop resolution and build a ladder up to it")
    ap.add_argument("--list-presets", action="store_true")
    ap.add_argument("--src", default="BeachLife-backup.exe",
                    help="pristine source binary")
    ap.add_argument("--dst", default="BeachLife.exe", help="output binary")
    ap.add_argument("--cap-zoom", action="store_true",
                    help="cap zoom-out at level 1; workaround for the "
                         "map-wraps-and-crashes bug at high resolutions")
    ap.add_argument("--zoom-fix", nargs="?", type=int, const=0,
                    metavar="MAXWIDTH",
                    help="map-aware zoom cap: allow zoom level 2 only when the "
                         "viewport actually fits the loaded map, computed at "
                         "runtime on both axes. Give MAXWIDTH to additionally "
                         "cap the viewport width. Preferred over --cap-zoom.")
    ap.add_argument("--frontend", metavar="WxH",
                    help="run the front-end menus at this resolution instead "
                         "of 800x600 (EXPERIMENTAL). Also needs Data/Screens "
                         "art at the same size and MainMenu.pis rescaled.")
    ap.add_argument("--loading-bar", metavar="WxH",
                    help="move the loading progress bar to the bottom centre "
                         "of a WxH screen (it is authored at 800x600 and does "
                         "not scale). Give the same size as --frontend; the "
                         "painted frame in loading_1/loading_2.tga must match.")
    ap.add_argument("--loading-screens", type=int, metavar="N",
                    help="size of the random loading-screen pool "
                         "(stock 2). Needs LoadingScreen1..N in "
                         "MainMenu.ble and loading_1..N.tga -- run "
                         "make_loading_screens.py N to create them.")
    ap.add_argument("--camera-fix", action="store_true",
                    help="fix the map-position clamp so it cannot go negative "
                         "when the viewport exceeds the map (the real fix for "
                         "the zoom-out crash)")
    ap.add_argument("--photo-mode", action="store_true",
                    help="fix the in-game camera crash: at any width other "
                         "than 640/800/1024/1280 the frame overlay drew with "
                         "uninitialised sprite handles and faulted in the "
                         "blitter. Pair with make_camera_frame.py so the "
                         "frame also fits the screen.")
    ap.add_argument("--credits-font", metavar="REG,BOLD,LINEH",
                    help="repoint the rolling credits at font-table slots REG "
                         "and BOLD (the 5 headings), and set the line height / "
                         "pitch to LINEH. The credits are drawn by the exe, so "
                         "MainMenu.ble's Font() lines do not reach them. "
                         "Needs --frontend. e.g. 5,6,21")
    ap.add_argument("--cursors", type=int, metavar="N",
                    help="load the seven mouse pointers from data/cursors/"
                         "*.cur at NxN instead of the 1-bit 32x32 cursors in "
                         ".rsrc. Pair with make_cursors.py --size N. A missing "
                         "file leaves the pointer unchanged rather than "
                         "crashing. e.g. 48")
    ap.add_argument("--controls", action="store_true",
                    help="modern controls: WASD scrolls the camera, Q/E zoom, "
                         "the key left of 1 pauses, 1/2/3 set the game speed, "
                         "and the scenery hotkey moves S -> V. Arrows, "
                         "PgUp/PgDn, +/- and P keep working. Also routes "
                         "keyboard zoom through the handler --zoom-fix "
                         "rewrites -- the inlined copies bypassed the map-fit "
                         "gate.")
    ap.add_argument("--wide-zoom", action="store_true",
                    help="zoom level 2 on screens wider than the map "
                         "(2560x1440): centre the map and draw sea from the "
                         "same map past its side edges. Needs --camera-fix; "
                         "adds a fifth section, .wzoom. Run from the game "
                         "root: the sea blocks are chosen from Data/Scenario.")
    ap.add_argument("--hud-scale", action="store_true",
                    help="in-game HUD at 1.25x from 1920x1080 and 1.75x from "
                         "2560x1440: the HUD loads GUI[_Polish]15/20.PIS by "
                         "the current resolution, capped by BeachLife.ini "
                         "[Video] HudScale=auto|1|1.25|1.75; the pictures "
                         "VariableImage widgets pick at run time use their "
                         "u15_/u20_ copies (adds a section, .hudsc), as do "
                         "the build palette and swapped toolbar buttons; "
                         "tooltips and MP3 pips scale; saved dialog "
                         "positions are clamped on screen. Needs "
                         "the tier scripts, sprites and fonts "
                         "(make_hud_tier.py).")
    ap.add_argument("--fast-render", action="store_true",
                    help="multi-core rendering through BeachLifeRender.dll "
                         "beside the exe; without the DLL the game runs the "
                         "original code (adds a section, .fastr)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    cf = None
    if a.credits_font:
        try:
            cf = tuple(int(v) for v in a.credits_font.split(","))
            assert len(cf) == 3 and all(v >= 0 for v in cf)
        except Exception:
            ap.error("--credits-font wants REG,BOLD,LINEH, e.g. 5,6,21")

    if a.list_presets:
        for name, t in sorted(PRESETS.items()):
            res = "  ".join(f"{t[s][0]}x{t[s][1]}" for s in range(4))
            print(f"  {name:<10} {res}")
        return 0

    if a.auto:
        native = detect_native()
        print(f"detected desktop resolution: {native[0]}x{native[1]}")
        targets = auto_targets(native)
    elif a.preset:
        targets = dict(PRESETS[a.preset])
    else:
        targets = {s: SLOTS[s]["original"] for s in range(4)}

    # Explicit --slotN overrides whatever the preset/auto chose.
    for s in range(4):
        v = getattr(a, f"slot{s}")
        if v:
            targets[s] = v

    if targets == {s: SLOTS[s]["original"] for s in range(4)}:
        ap.error("nothing to do; pass --preset, --auto, or at least one --slotN")

    if a.cap_zoom and a.zoom_fix:
        ap.error('use either --cap-zoom or --zoom-fix, not both')
    fe = None
    if a.frontend:
        try:
            fe = tuple(int(v) for v in a.frontend.lower().split("x"))
            assert len(fe) == 2
        except Exception:
            ap.error("--frontend wants WxH, e.g. 1920x1080")
    lb = None
    if a.loading_bar:
        try:
            lb = tuple(int(v) for v in a.loading_bar.lower().split("x"))
            assert len(lb) == 2
        except Exception:
            ap.error("--loading-bar wants WxH, e.g. 1920x1080")
    return 0 if patch(a.src, a.dst, targets, a.dry_run,
                      a.cap_zoom, a.zoom_fix, a.camera_fix, fe, lb,
                      a.loading_screens, a.photo_mode, cf, a.cursors,
                      a.controls, a.wide_zoom, a.hud_scale,
                      a.fast_render) else 1


if __name__ == "__main__":
    sys.exit(main())
