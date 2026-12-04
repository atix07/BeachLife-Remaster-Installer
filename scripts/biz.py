"""Read the pre-rendered island maps, `Data/Scenario/ScenarioN/scenarioN.biz`.

A map is 4096x4096 pixels stored as 32x32 blocks of 128x128:

    u32 offset[1024]   at 0       index by*32 + bx, absolute file offset
    u32 size[1024]     at 4096    compressed length of that block
    block              one RefPack stream decoding to exactly 65536 bytes:
                       128x128 RGB565 (row-major), then 128x128 u16 depth

All twelve campaign maps; the sandbox scenarios point at the same files.
The format was described by OpenBeach's converter docs and confirmed here by
decoding every block of every map (tests/test_biz.py).
"""
import struct

import numpy as np

BLOCKS = 32
BLOCK_PX = 128
BLOCK_BYTES = BLOCK_PX * BLOCK_PX * 2 * 2      # colour plane + depth plane
TABLE_BYTES = BLOCKS * BLOCKS * 4 * 2          # offsets + sizes


def load(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _refpack(src: bytes) -> bytes:
    """Decode one RefPack stream. Raises ValueError on a malformed one."""
    if len(src) < 5 or src[1] != 0xFB or (src[0] & 0xFE) != 0x10:
        raise ValueError("not a RefPack stream")
    at = 8 if src[0] & 1 else 5
    out = bytearray()
    n = len(src)
    try:
        while at < n:
            b0 = src[at]
            at += 1
            if b0 < 0x80:
                b1 = src[at]
                at += 1
                lit, cnt, dist = b0 & 3, ((b0 >> 2) & 7) + 3, ((b0 & 0x60) << 3) + b1 + 1
            elif b0 < 0xC0:
                b1, b2 = src[at], src[at + 1]
                at += 2
                lit, cnt, dist = b1 >> 6, (b0 & 0x3F) + 4, ((b1 & 0x3F) << 8) + b2 + 1
            elif b0 < 0xE0:
                b1, b2, b3 = src[at], src[at + 1], src[at + 2]
                at += 3
                lit = b0 & 3
                cnt = ((b0 & 0x0C) << 6) + b3 + 5
                dist = ((b0 & 0x10) << 12) + (b1 << 8) + b2 + 1
            elif b0 < 0xFC:
                k = ((b0 & 0x1F) + 1) * 4
                out += src[at:at + k]
                at += k
                continue
            else:
                out += src[at:at + (b0 & 3)]
                break
            out += src[at:at + lit]
            at += lit
            start = len(out) - dist
            if start < 0:
                raise ValueError("RefPack copy reaches before the output")
            if dist >= cnt:
                out += out[start:start + cnt]
            else:                               # overlapping: a run-length fill
                for i in range(cnt):
                    out.append(out[start + i])
    except IndexError:
        raise ValueError("truncated RefPack stream") from None
    return bytes(out)


def decode_block(data: bytes, bx: int, by: int) -> tuple[np.ndarray, np.ndarray]:
    """(rgb uint8 128x128x3, depth uint16 128x128) of block (bx, by)."""
    if not (0 <= bx < BLOCKS and 0 <= by < BLOCKS):
        raise ValueError(f"block ({bx}, {by}) is outside the map")
    if len(data) < TABLE_BYTES:
        raise ValueError("truncated .biz block table")
    i = by * BLOCKS + bx
    off = struct.unpack_from("<I", data, i * 4)[0]
    size = struct.unpack_from("<I", data, BLOCKS * BLOCKS * 4 + i * 4)[0]
    if off < TABLE_BYTES or off + size > len(data):
        raise ValueError(f"block ({bx}, {by}) table entry is out of range")
    raw = _refpack(data[off:off + size])
    if len(raw) != BLOCK_BYTES:
        raise ValueError(f"block ({bx}, {by}) decoded to {len(raw)} bytes, "
                         f"not {BLOCK_BYTES}")
    c = np.frombuffer(raw, "<u2", BLOCK_PX * BLOCK_PX).reshape(BLOCK_PX, BLOCK_PX)
    rgb = np.stack([((c >> 11) & 31) * 255 // 31,
                    ((c >> 5) & 63) * 255 // 63,
                    (c & 31) * 255 // 31], -1).astype(np.uint8)
    depth = np.frombuffer(raw, "<u2", BLOCK_PX * BLOCK_PX,
                          BLOCK_PX * BLOCK_PX * 2).reshape(BLOCK_PX, BLOCK_PX)
    return rgb, depth.copy()
