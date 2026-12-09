"""The modified deflate of Eidos' 2002 updater stub (the official 1.1 patch).

The stub carries gzip's `inflate.c` with three changes, so zlib cannot read
it:

* a 4-bit block header: bit 3 is the last-block flag, the low three bits the
  type: 5 fixed Huffman, 6 dynamic, 7 stored;
* a stored block carries only a 16-bit length (no one's-complement copy);
* a dynamic block reads its code-length code lengths in the order 18, 17,
  16, 0, 1, 2 ... 15.

Everything else is standard deflate: LSB-first bits, canonical Huffman
codes, the length and distance tables, a 32 KB window. Pure Python; holds
no game data.
"""
LBASE = (3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51,
         59, 67, 83, 99, 115, 131, 163, 195, 227, 258)
LEXT = (0,) * 8 + (1,) * 4 + (2,) * 4 + (3,) * 4 + (4,) * 4 + (5,) * 4 + (0,)
DBASE = (1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385,
         513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385,
         24577)
DEXT = (0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10,
        10, 11, 11, 12, 12, 13, 13)
CLORDER = (18, 17, 16) + tuple(range(16))
FIXED, DYNAMIC, STORED = 5, 6, 7
SLACK = 4       # bytes a Huffman peek may read past the end, as zeros


class _Bits:
    """LSB-first bit reader. Past the end it reads zeros, a few bytes at
    most (a table lookup peeks ahead); `inflate` checks at the end that no
    bit beyond the data was used."""

    def __init__(self, data, pos):
        self.data, self.p, self.b, self.n = data, pos, 0, 0

    def need(self, k):
        while self.n < k:
            if self.p < len(self.data):
                self.b |= self.data[self.p] << self.n
            elif self.p >= len(self.data) + SLACK:
                raise ValueError("the compressed stream is cut short")
            self.p += 1
            self.n += 8

    def get(self, k):
        self.need(k)
        v = self.b & ((1 << k) - 1)
        self.b >>= k
        self.n -= k
        return v

    def align(self):
        k = self.n & 7
        self.b >>= k
        self.n -= k

    def used(self):
        """The byte after the last bit consumed."""
        return self.p - self.n // 8


def _table(lengths):
    """A canonical Huffman code as a lookup table: index = the next `bits`
    bits, value = symbol << 4 | code length (None: no such code)."""
    bits = max(lengths, default=0)
    if bits == 0:
        return None, 0
    count = [0] * (bits + 1)
    for n in lengths:
        if n:
            count[n] += 1
    code, first = 0, [0] * (bits + 1)
    for n in range(1, bits + 1):
        code = (code + count[n - 1]) << 1 if n > 1 else 0
        first[n] = code
    size = 1 << bits
    table = [None] * size
    for sym, n in enumerate(lengths):
        if not n:
            continue
        code = first[n]
        first[n] += 1
        rev = int(format(code, f"0{n}b")[::-1], 2)       # codes are sent MSB first
        for i in range(rev, size, 1 << n):
            table[i] = sym << 4 | n
    return table, bits


def _symbol(bs, code):
    table, bits = code
    if table is None:
        raise ValueError("a code with no symbols was used")
    bs.need(bits)
    v = table[bs.b & ((1 << bits) - 1)]
    if v is None:
        raise ValueError("an invalid Huffman code")
    n = v & 15
    bs.b >>= n
    bs.n -= n
    return v >> 4


_FIXED_CODES = None


def _fixed():
    global _FIXED_CODES
    if _FIXED_CODES is None:
        _FIXED_CODES = (_table([8] * 144 + [9] * 112 + [7] * 24 + [8] * 8),
                        _table([5] * 30))
    return _FIXED_CODES


def _dynamic(bs):
    hlit = bs.get(5) + 257
    hdist = bs.get(5) + 1
    hclen = bs.get(4) + 4
    cl = [0] * 19
    for i in range(hclen):
        cl[CLORDER[i]] = bs.get(3)
    clcode = _table(cl)
    lengths = []
    while len(lengths) < hlit + hdist:
        s = _symbol(bs, clcode)
        if s < 16:
            lengths.append(s)
        elif s == 16:
            if not lengths:
                raise ValueError("a repeat with nothing before it")
            lengths += [lengths[-1]] * (3 + bs.get(2))
        elif s == 17:
            lengths += [0] * (3 + bs.get(3))
        else:
            lengths += [0] * (11 + bs.get(7))
    if len(lengths) != hlit + hdist:
        raise ValueError("the code lengths overrun their count")
    return _table(lengths[:hlit]), _table(lengths[hlit:])


def inflate(data, pos=0):
    """Decompress the stream that starts at `data[pos]`: (bytes, the offset
    after it). ValueError on a corrupt or cut-off stream."""
    bs = _Bits(data, pos)
    out = bytearray()
    while True:
        header = bs.get(4)
        last, kind = header >> 3, header & 7
        if kind == STORED:
            bs.align()
            for _ in range(bs.get(16)):
                out.append(bs.get(8))
        elif kind in (FIXED, DYNAMIC):
            lit, dist = _fixed() if kind == FIXED else _dynamic(bs)
            while True:
                s = _symbol(bs, lit)
                if s < 256:
                    out.append(s)
                    continue
                if s == 256:
                    break
                s -= 257
                if s >= len(LBASE):
                    raise ValueError("an invalid length code")
                length = LBASE[s] + bs.get(LEXT[s])
                d = _symbol(bs, dist)
                if d >= len(DBASE):
                    raise ValueError("an invalid distance code")
                distance = DBASE[d] + bs.get(DEXT[d])
                start = len(out) - distance
                if start < 0:
                    raise ValueError("a distance before the start of the output")
                if distance >= length:
                    out += out[start:start + length]
                else:
                    for i in range(length):
                        out.append(out[start + i])
        else:
            raise ValueError(f"block type {kind} at byte {bs.p} is not the "
                             f"updater's")
        if bs.used() > len(data):
            raise ValueError("the compressed stream is cut short")
        if last:
            return bytes(out), bs.used()
