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
    """Append an executable section of `size` zero bytes; return (file_off, va)."""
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
    last = table + (nsec - 1) * 40
    _, last_va, last_rs, last_rp = struct.unpack_from("<4I", data, last + 8)
    if data[last:last + 8].rstrip(b"\0") != b".rsrc" or len(data) != last_rp + last_rs:
        raise ValueError("file does not end at the last pristine section "
                         "(already patched with a new section?)")
    if len(name) > 8:
        raise ValueError("section name longer than 8 bytes")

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


def patch(src, dst, targets, dry_run=False, cap_zoom=False, zoom_fix=None,
          camera_fix=False, frontend=None, loading_bar=None,
          loading_screens=None, photo_mode=False, credits_font=None,
          cursors=None, controls=False, wide_zoom=False):
    data = bytearray(open(src, "rb").read())
    md5 = hashlib.md5(data).hexdigest()
    if md5 != EXPECTED_MD5:
        print(f"ERROR: {src} md5 is {md5}")
        print(f"       expected pristine {EXPECTED_MD5}")
        print("       Patch from the untouched binary, not an already-patched one.")
        return False

    if not check_constraints(targets):
        return False

    if wide_zoom and (zoom_fix is None or not camera_fix):
        print("--wide-zoom needs --zoom-fix (the gate it relaxes) and "
              "--camera-fix (the clamp it wraps)")
        return False

    # Verify every site still holds its pristine value before writing anything.
    ok = True
    for slot in range(4):
        ow, oh = SLOTS[slot]["original"]
        for off, desc in SLOTS[slot]["width"]:
            got = struct.unpack_from("<I", data, off)[0]
            if got != ow:
                print(f"  MISMATCH 0x{off:06X}: found {got}, expected {ow} ({desc})")
                ok = False
        for off, desc in SLOTS[slot]["height"]:
            got = struct.unpack_from("<I", data, off)[0]
            if got != oh:
                print(f"  MISMATCH 0x{off:06X}: found {got}, expected {oh} ({desc})")
                ok = False
    doff, dorig, ddesc = DELTA_SITE
    if data[doff] != dorig:
        print(f"  MISMATCH 0x{doff:06X}: found {data[doff]}, expected {dorig} ({ddesc})")
        ok = False
    if not ok:
        print("Aborting - binary does not match expected layout.")
        return False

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
            print(f"  MISMATCH 0x{zoff:06X}: found {data[zoff]}, "
                  f"expected {zorig}  ({zdesc})")
            return False
        data[zoff] = znew
        print(f"zoom cap:\n  0x{zoff:06X}  {zorig:>5} -> {znew:<5}  {zdesc}")

    if zoom_fix is not None:
        print("zoom fix:")
        if not apply_zoom_fix(data, None if zoom_fix == 0 else zoom_fix, wide_zoom):
            return False

    if camera_fix:
        print("camera fix:")
        if not apply_camera_fix(data):
            return False

    if frontend:
        print("front-end resolution:")
        cl = credits_font[2] if credits_font else None
        if not apply_frontend(data, *frontend, credits_line_h=cl):
            return False

    if credits_font:
        print("credits font:")
        if not frontend:
            print("  --credits-font needs --frontend (the line rect is sized there)")
            return False
        if not apply_credits_font(data, *credits_font):
            return False

    if loading_bar:
        print("loading progress bar:")
        if not apply_loading_bar(data, *loading_bar):
            return False

    if loading_screens:
        print("loading screen pool:")
        if not apply_loading_screens(data, loading_screens):
            return False

    if photo_mode:
        print("photo mode:")
        if not apply_photo_mode(data):
            return False

    if cursors:
        print("mouse cursors:")
        if not apply_cursors(data, cursors):
            return False

    if controls:
        print("controls:")
        if not apply_controls(data):
            return False

    if wide_zoom:
        print("wide zoom (zoom level 2 on screens wider than the map):")
        # The sea blocks are chosen from the maps beside the pristine exe --
        # the game root, wherever the tool is run from.
        # A map that cannot be read must not cost the player the whole
        # remaster: an all-zero table and keys match no map, so every map
        # takes the exe's own fallback -- the row's edge block, mirrored.
        root = os.path.dirname(os.path.abspath(src))
        print(f"  choosing the sea blocks from the twelve maps under {root} "
              f"(about 25 s)...")
        try:
            import sea_fill
            table = sea_fill.build_table(root)
            keys = sea_fill.key_bytes(root)
        except Exception as e:                       # noqa: BLE001 -- fail soft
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
            print(f"  {e}")
            return False
        print(f"  new section {name.decode()} at file 0x{sec_off:X} / VA 0x{sec_va:08X}")
        print(f"  {len(WIDE_CLAMP_CALLERS)} ClampMapPosition calls -> centring wrapper "
              f"({used} bytes at VA 0x{sec_va + WIDE_CODE_OFF:08X})")
        print(f"  DrawMapBlocks: floor-divided ranges, sea fill past the sides "
              f"({drew} bytes; fill table and map keys at the section head)")
        print(f"  ScreenToWorldPoint: the picked point is clamped to the map "
              f"({picked} bytes)")
        print(f"  minimap: the camera rectangle's 12 DrawLine calls are clamped "
              f"to the minimap ({radar} bytes)")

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
                      a.controls, a.wide_zoom) else 1


if __name__ == "__main__":
    sys.exit(main())
