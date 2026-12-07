/* Beach Life's two hot software-render passes, ported exactly to C.
 *
 * Pure functions of their buffers: no Windows calls, no globals, integer
 * arithmetic only. Every function writes exactly the bytes the 2002 code
 * writes, for every input that code handles without faulting; the emulator
 * tests (installer/tests/test_render_kernels.py) prove it against the
 * original x86 run in unicorn.
 *
 * Both passes are split by OUTPUT ROWS [row0, row1), so a caller can hand
 * disjoint bands to different threads: every output pixel is written by one
 * band, and the result does not depend on the split.
 *
 * docs/superpowers/specs/2026-12-06-fast-render-design.md, "Hooks";
 * docs/reference/render.md.
 */
#ifndef BLR_KERNELS_H
#define BLR_KERNELS_H

#include <stdint.h>

/* The colour globals 0x00401350's tinted loop reads, as the exe holds them at
 * call time. The dword at 0x0058881C overlaps the word at 0x0058881E: read
 * each from its address, do not derive one from the other. */
typedef struct {
    uint16_t mask_half;     /* word  0x005881CE */
    uint16_t mask_quart;    /* word  0x005881CC */
    uint32_t tint_1c;       /* dword 0x0058881C (mode 1 adds the whole dword) */
    uint16_t tint_1e;       /* word  0x0058881E (mode 2) */
    uint16_t tint_1a;       /* word  0x0058881A (mode 3) */
} BlrColours;

/* 0x00401350's 11 cdecl arguments, in order. Pixels are dwords; strides are
 * in dwords; x / y and w / h are in SOURCE (full-scale) pixels, the
 * destination is half-scale. table == NULL selects the plain loop. */
typedef struct {
    const uint32_t* src;
    uint32_t sstride;
    uint32_t* dst;
    uint32_t dstride;
    uint32_t sx, sy, dx, dy, w, h;
    const uint8_t* table;
} BlrBgArgs;

/* The number of output rows (h >> 1), or 0 when the original returns early
 * without writing. */
uint32_t blr_bg_rows_total(const BlrBgArgs* a);

/* The value the tinted loop's carried pixel (ecx) holds when the
 * single-threaded original enters output row `row`: argument 3 (dstride) at
 * row 0. Pass it to blr_bg_rows as `stale` when starting a band at `row`.
 * Worst case O(row * w): it walks back row by row until it finds a pixel
 * that sets the carry, so a run of rows with none costs a scan of each. */
uint32_t blr_bg_stale_before(const BlrBgArgs* a, const BlrColours* c, uint32_t row);

/* Output rows [row0, row1) of 0x00401350. `stale` is ignored by the plain
 * loop. */
void blr_bg_rows(const BlrBgArgs* a, const BlrColours* c, uint32_t row0,
                 uint32_t row1, uint32_t stale);

/* ---------------------------------------------- 0x00401550, the 1:1 copy
 * The zoom 0 / 1 background copy: same 11 cdecl arguments (BlrBgArgs), but 1:1
 * (no halving: source pixel (x, y) goes to destination (dx + x, dy + y), h
 * rows, w pixels per row), arguments 1, 4, 5, 8, 9 masked to 16 bits, and:
 *  - a tinted pixel keeps the source's high 16 bits (0x00401350 clears them);
 *  - the tinted loop's carried pixel starts as (table + s0) & 0xFFFF, s0 the
 *    source index of (sx, sy), not as the destination stride;
 *  - the plain path copies whole dwords and ignores `c`. */

/* The number of output rows (h & 0xFFFF), or 0 when the call writes nothing. */
uint32_t blr_bg1_rows_total(const BlrBgArgs* a);

/* The carried pixel (low 16 bits) when the original enters output row `row`;
 * see blr_bg_stale_before. */
uint32_t blr_bg1_stale_before(const BlrBgArgs* a, const BlrColours* c, uint32_t row);

/* Output rows [row0, row1). `stale` is ignored by the plain path. */
void blr_bg1_rows(const BlrBgArgs* a, const BlrColours* c, uint32_t row0,
                  uint32_t row1, uint32_t stale);

/* ------------------------------------------ the background cache's kernels
 * docs/superpowers/specs/2026-12-06-background-cache-design.md.
 *
 * A ground tile is BLR_BGC_TILE x BLR_BGC_TILE dwords. Its BLOCK is the
 * BLR_BGC_SIDE x BLR_BGC_SIDE result of 0x00401350 on the whole tile from
 * (0, 0): blk[r*64 + x] = tile[2r*128 + 2x], and for a TINTED block (built
 * for calls with a tint table) that dword when it has bit 0x10000, else its
 * low 16 bits (the mode-0 result). The sea's mode bytes are 0 and 1 only;
 * both row kernels below compute those two modes with SSE2 and hand any row
 * holding a mode above 1 to the exact port, so they write exactly what the
 * port writes, and the return value counts the rows handed back.
 *
 * tint1(lo) = tint_1c + ((lo >> 1) & (mask_half >> 1))
 *                     + ((lo >> 2) & (mask_quart >> 2))    (bg_tint mode 1) */
#define BLR_BGC_TILE 128
#define BLR_BGC_SIDE 64

/* Build the block of `tile` into blk (BLR_BGC_SIDE * BLR_BGC_SIDE dwords);
 * tinted != 0 builds a tinted block. */
void blr_bgc_build(uint32_t* blk, const uint32_t* tile, uint32_t tinted);

/* 1 when blk differs from a fresh build of `tile` (blk is then rewritten to
 * it), else 0. */
uint32_t blr_bgc_check(uint32_t* blk, const uint32_t* tile, uint32_t tinted);

/* 1 when a 0x00401350 call may be copied from its tile's block: sstride is
 * a tile's, sx and sy even, w > 0, sx + w <= 128 and sy + h <= 128 (no
 * overflow). */
int blr_bgc_usable(const BlrBgArgs* a);

/* Output rows [row0, row1) of 0x00401350 (clamped to blr_bg_rows_total),
 * exactly what blr_bg_rows writes, from blk: the block of a->src, tinted when
 * a->table != NULL. Requires blr_bgc_usable(a). Output row r is block row
 * sy/2 + r, (w + 1) / 2 pixels from column sx/2. Plain: a copy. Tinted, per
 * pixel b with mode m: b when b & 0x10000 or m == 0, tint1(b) & 0xFFFF when
 * m == 1; a row with any mode above 1 is run by blr_bg_rows from
 * blr_bg_stale_before. Returns the rows so run. No carried state: a band may
 * start on any row. */
uint32_t blr_bgc_rows(const BlrBgArgs* a, const BlrColours* c, const uint32_t* blk,
                      uint32_t row0, uint32_t row1);

/* Output rows [row0, row1) of 0x00401350's 1:1 sibling 0x00401550, exactly
 * what blr_bg1_rows writes, from the tile itself (no block). Tinted
 * (a->table != NULL), per pixel v with mode m: v when v & 0x10000 or
 * m == 0, (v & 0xFFFF0000) | (tint1(v & 0xFFFF) & 0xFFFF) when m == 1; a row
 * with any mode above 1 is run by blr_bg1_rows from blr_bg1_stale_before.
 * Returns the rows so run. A plain call (table == NULL) goes whole to
 * blr_bg1_rows and returns 0. */
uint32_t blr_bg1_sea_rows(const BlrBgArgs* a, const BlrColours* c, uint32_t row0,
                          uint32_t row1);

/* The pixel loops of 0x0040FB60 (0x0040FBD1..0x0040FDA0). src is the work
 * buffer (dwords; the low 16 bits are the colour), light one byte per pixel,
 * both with stride `width`; lut is 256 x 128 words; the destination advances
 * by `pitch` BYTES per row. width must be even, as the original's pair loop
 * requires. is555 != 0 selects the 555 loop ([this+0x44] == 1). */
typedef struct {
    uint8_t* dst;
    uint32_t pitch;
    const uint32_t* src;
    const uint8_t* light;
    const uint16_t* lut;
    uint32_t width, rows, is555;
} BlrConvArgs;

/* Rows [row0, row1) of the conversion. */
void blr_conv_rows(const BlrConvArgs* a, uint32_t row0, uint32_t row1);

/* The zoom-0 lit conversion, 0x0040FE10's pixel loops (the 555 loop from
 * 0x0040FE83, the 565 loop from 0x0040FFC7): each WORK pixel becomes a 2x2
 * block of output pixels, so a pass of `rows` work rows writes 2 * rows output
 * rows of 2 * halfw pixels.
 *
 * src is the work buffer, light the light map: both are read with a row
 * stride of 2 * halfw (dwords, bytes), the original's -- NOT the work width W,
 * which differs when W is odd. The destination advances by `pitch` BYTES per
 * OUTPUT row, and pitch must be at least 4 * halfw, or the rows overlap and
 * the result depends on the order. Pixel i of work row r:
 *   P = src[r*stride + i], Q = src[r*stride + i - 1]   (low 16 bits)
 *   P is lit with light[r*stride + i + 1], Q with light[r*stride + i]
 * and one dword (high word: P's lit colour; low word: the per-channel average
 * of P's and Q's lit colours) goes to output rows 2r and 2r+1, byte 4 * i.
 * Row 0, pixel 0 reads the dword BEFORE src, so src[-1] must be readable. In
 * 565 only, the last word of each even output row is then overwritten with
 * the averaged value (0x004100DC).
 *
 * halfw == 0 or rows == 0 write nothing (the original runs 2^32 iterations
 * and faults). is555 != 0 selects the 555 loop ([this+0x44] == 1).
 *
 * BANDING: rows are WORK rows, `rows` in all. A band [row0, row1) writes
 * output rows 2*row0 .. 2*row1 - 1 and reads src / light rows row0 .. row1 - 1
 * plus src[row0*stride - 1] (the previous row's last pixel when row0 > 0, an
 * INPUT) and light[row1*stride - stride + halfw]: it carries no state, so a
 * band may start on any work row, in any order, on any thread. */
typedef struct {
    uint8_t* dst;
    uint32_t pitch;
    const uint32_t* src;
    const uint8_t* light;
    const uint16_t* lut;
    uint32_t halfw, rows, is555;
} BlrConv0Args;

/* Work rows [row0, row1) of the zoom-0 conversion. */
void blr_conv0_rows(const BlrConv0Args* a, uint32_t row0, uint32_t row1);

/* ---------------------------------- the unlit conversions (LightEffects off)
 * The final conversion with `[Video] LightEffects` off, chosen by 0x0040F820
 * when the weather is not hot: the lit loops with the light byte fixed at 0,
 * read from the pristine exe (docs/superpowers/plans/
 * 2026-12-07-unlit-conversion.md, "As read"). They share the lit kernels'
 * bodies (a compile-time `lit` flag) and their argument structs; `light` is
 * never read and may be NULL.
 *
 * blr_convu_rows, 0x004104D0 (zoom 1/2; site 0x00410538, loops 555
 * 0x00410542, 565 0x004105E3): blr_conv_rows with b = 0. Per pair of pixels
 * x, x + 1, one dword store: low word x, high word x + 1, each
 * lut[c >> s] + lut[((c >> 5) & g) + 32] + lut[(c & 0x1F) + o] summed in 16
 * bits (565: s 11, g 0x3F, o 96; 555: s 10, g 0x1F, o 64; c >> 10 keeps bit
 * 15, index up to 63). The original steps ecx by 2 from -width to 0, so an
 * odd (or zero) width never ends: it runs past the row until it faults. The
 * port writes width & ~1 pixels per row; the hook declines such widths
 * (config.h blr_convu_ok) and the exe runs its own code.
 *
 * blr_conv0u_rows, the zoom-0 loops inline in 0x0040F820 (site 0x0040F8F7,
 * loops 555 0x0040F901, 565 0x0040FA05): blr_conv0_rows with light 0 for P
 * and Q, and WITHOUT the lit 565 last-word quirk: after each work row both
 * unlit loops store bx after `shr ebx,16` at [edi-2] (0x0040F9DF,
 * 0x0040FAEB), the high word the row's last dword already holds, so the port
 * omits the store. Row 0 reads src[-1], as the lit loop.
 *
 * BANDING: as their lit forms. */
void blr_convu_rows(const BlrConvArgs* a, uint32_t row0, uint32_t row1);
void blr_conv0u_rows(const BlrConv0Args* a, uint32_t row0, uint32_t row1);

/* ------------------------------------------------------------ the heat haze
 * The two conversions of the hot weather ([[0x5BABA0]+0x2C38] == 0), chosen
 * by 0x0040F820 before LightEffects: no light map (light 0), and every source
 * read displaced to the right by an offset byte from a wave table of 24 rows
 * of 32 bytes ([[display + k*4 + 0x138] + 0x10]). Row r uses wave row
 * (r mod 24): the original adds 0x20 per row and wraps at 0x300. Pixels are
 * converted as blr_conv_rows's with light 0 (lut indices 0..0x7F only).
 *
 * Both read up to 255 dwords past a row's end: into the next rows, and on
 * the last rows past `rows` into the game's spare rows (the work buffer holds
 * W * H dwords, rows = H - [display+0x60] = H - 88). The ports read the same
 * addresses, unclamped, so the caller's buffer must reach as far as the
 * original's does: the hook passes the game's own buffers, never a copy.
 *
 * 0x004106C0, zoom 1/2: `rows` rows of `width` pixels, row stride `width`
 * (src, dwords) and `pitch` (dst, BYTES). For each pair c = 0, 2, .., W-2,
 * with k = (c - W) & 31 -- NOT c & 31; they differ when W % 32 != 0:
 *   lo = conv(src[r*W + c + wave[k + 1]]), hi = conv(src[r*W + c + 1 + wave[k]])
 * (low 16 bits of each dword; the pair is one dword store at dst + 2c).
 *
 * Preconditions for the hook (the original never ends otherwise, or rows
 * overlap and the result depends on the band order):
 *   width even and nonzero, rows nonzero, pitch >= 2 * width.
 * The port writes nothing for width == 0, odd width or rows == 0.
 *
 * BANDING: a band [row0, row1) writes dst rows row0 .. row1 - 1 only, reads
 * inputs only, and computes row r's wave row from r: no running state, so
 * bands run in any order on any thread. */
typedef struct {
    uint8_t* dst;
    uint32_t pitch;
    const uint32_t* src;
    const uint16_t* lut;
    const uint8_t* wave;            /* 0x300 bytes */
    uint32_t width, rows, is555;
} BlrHazeArgs;

void blr_haze_rows(const BlrHazeArgs* a, uint32_t row0, uint32_t row1);

/* 0x00410170, zoom 0: `rows` WORK rows of `halfw` pixels, row stride
 * 2 * halfw (src, dwords), each work pixel a 2x2 output block as
 * blr_conv0_rows. For pixel i of work row r, with o = wave[(i - halfw) & 31]
 * (one offset for BOTH pixels):
 *   P = src[r*S + i + o], Q = src[r*S + i + o - 1]       (S = 2 * halfw)
 * converted with light 0 and combined as blr_conv0_rows's (high word: P;
 * low word: the per-channel average of P and Q), the dword going to output
 * rows 2r and 2r+1 at byte 4i. Row 0, pixel 0 with o == 0 reads src[-1],
 * the dword BEFORE the work buffer. Unlike 0x0040FE10, BOTH formats rewrite
 * the last word of row 2r with the high word (already there): no 565 quirk.
 * The light-map clear that follows (0x004104A2) is the original's: the hook
 * resumes before it, at 0x0041046D.
 *
 * Preconditions for the hook: halfw and rows nonzero, pitch >= 4 * halfw.
 * The port writes nothing for halfw == 0 or rows == 0.
 *
 * BANDING: as blr_conv0_rows: a band [row0, row1) writes output rows
 * 2*row0 .. 2*row1 - 1, reads inputs only (src[row0*S - 1] at most before its
 * rows), and computes each row's wave row from r. */
typedef struct {
    uint8_t* dst;
    uint32_t pitch;
    const uint32_t* src;
    const uint16_t* lut;
    const uint8_t* wave;            /* 0x300 bytes */
    uint32_t halfw, rows, is555;
} BlrHaze0Args;

void blr_haze0_rows(const BlrHaze0Args* a, uint32_t row0, uint32_t row1);

/* ------------------------------------------------- bands, for blr_pool_run
 * Each matches pool.h's BlrBandFn: (ctx, row0, row1). */

/* The background copy's band: ctx is a BlrBgJob. Every band starts from
 * blr_bg_stale_before(row0), so a band does not depend on the one above.
 * Rows: blr_bg_rows_total(a). */
typedef struct {
    const BlrBgArgs* a;
    const BlrColours* c;
} BlrBgJob;

void blr_bg_band(const void* job, uint32_t row0, uint32_t row1);

/* The same for the 1:1 copy. Rows: blr_bg1_rows_total(a). */
void blr_bg1_band(const void* job, uint32_t row0, uint32_t row1);

/* The conversion's band: ctx is a BlrConvArgs. Rows: a->rows. */
void blr_conv_band(const void* args, uint32_t row0, uint32_t row1);

/* The zoom-0 conversion's band: ctx is a BlrConv0Args. Rows: a->rows. */
void blr_conv0_band(const void* args, uint32_t row0, uint32_t row1);

/* The unlit conversions' bands: ctx is a BlrConvArgs / BlrConv0Args. Rows:
 * a->rows (work rows at zoom 0). */
void blr_convu_band(const void* args, uint32_t row0, uint32_t row1);
void blr_conv0u_band(const void* args, uint32_t row0, uint32_t row1);

/* The haze bands: ctx is a BlrHazeArgs / BlrHaze0Args. Rows: a->rows. */
void blr_haze_band(const void* args, uint32_t row0, uint32_t row1);
void blr_haze0_band(const void* args, uint32_t row0, uint32_t row1);

/* ------------------------------------------------- the night-light stamps
 * 0x004073A0 (zoom 2) and 0x00407110 (zoom 0 / 1): a light shape, RLE, onto
 * the light map LM (one byte per pixel), each written byte
 *   LM = max(LM, v - 0x18)       (v a shape byte; nothing when v <= 0x18)
 * in all six paths, so stamps commute with each other and are idempotent.
 * docs/reference/render.md, "The night-light stamps", has the reading.
 *
 * The struct is the 12 cdecl arguments in order: on the 32-bit DLL it is
 * exactly the 48 bytes of the original's argument block. `work` (the work
 * buffer) is passed and never read. Each function reads only its arguments,
 * the shape bytes and LM: a queued stamp keeps the struct by value, and the
 * shape (sprite-bank data) stays valid and unchanged until the end of the
 * world draw (render.md says why).
 *
 * The shape: per drawn row, signed tokens until the column reaches w:
 * c > 0, c light bytes follow; c < 0, skip -c; 0, nothing. -128 and runs past
 * w are quirks each path handles its own way (render.md), and the ports keep
 * them. */
typedef struct {
    uint8_t* lm;                /* arg 0: [display+0x130] */
    const uint8_t* shape;       /* arg 1: the frame's RLE data */
    const void* work;           /* arg 2: [display+0x1C], never read */
    int32_t stride;             /* arg 3: [display+4], W */
    int32_t x, y;               /* arg 4, 5: the first drawn pixel, screen */
    int32_t w, h;               /* arg 6, 7: the shape's size */
    int32_t col0, row0;         /* arg 8, 9: leading columns / rows clipped */
    int32_t col1, row1;         /* arg 10, 11: end column / row (exclusive) */
} BlrStampArgs;

#define BLR_STAMP_Z2 0u         /* 0x004073A0 */
#define BLR_STAMP_Z01 1u        /* 0x00407110 */

/* The whole stamp, exactly the original: every write, unclamped. */
void blr_stamp2(const BlrStampArgs* a);
void blr_stamp01(const BlrStampArgs* a);

/* The light-map rows the stamp's drawn rows map to: drawn row r (counted
 * from the first drawn row, after the top clip) is NOMINALLY on row y + r
 * (zoom 0 / 1) or trunc(y / 2) + r / 2 (zoom 2). [*first, *end); 0 when the
 * stamp draws no row. Computed in 64 bits: no overflow. */
int blr_stamp_rows_span(const BlrStampArgs* a, uint32_t kind, int64_t* first,
                        int64_t* end);

/* BANDING: the stamp's drawn rows whose nominal row is in [y0, y1), writing
 * only bytes at offsets [y0 * stride, y1 * stride) from lm. Every other
 * write those rows make is REFUSED (not done) and counted: the return value.
 * A well-formed stamp (each drawn row writes inside its own light-map row)
 * refuses nothing, so bands [y0, y1) over disjoint row ranges write disjoint
 * bytes and together make the whole stamp. When a band refuses a write,
 * replay the whole stamp (blr_stamp2 / blr_stamp01): max is idempotent, so
 * the replay is exact. stride must be > 0. */
uint32_t blr_stamp2_rows(const BlrStampArgs* a, int32_t y0, int32_t y1);
uint32_t blr_stamp01_rows(const BlrStampArgs* a, int32_t y0, int32_t y1);

/* ------------------------------------------- the zoom-2 sprite blitter
 * 0x00405B20 (0x00405B20..0x004067CF): a type-3 sprite frame, RLE, onto the
 * work buffer at half scale, with the depth test. Every wb dword the
 * original writes, the port writes identically, for every input the
 * original handles without faulting, the 2002 quirks included.
 * docs/superpowers/specs/2026-12-06-sprite-bands-research.md, section 1.
 *
 * The struct is the 14 cdecl arguments in order: on the 32-bit DLL it is
 * exactly the 56 bytes of the original's argument block.
 *  - wb + 4 * (trunc(y/2) * stride + trunc(x/2)) is the first row's start;
 *    each drawn shape row r (counted after the top clip) goes to row
 *    trunc(y/2) + trunc(r/2). Offsets are 32-bit, as the original's.
 *  - Paths (signed): P1, col0 <= 0 && row0 <= 0 && col1 >= w && row1 >= h,
 *    draws the EVEN shape rows r < h, a pixel at each odd column. P2,
 *    col0 > 0, and P3, otherwise, skip row0 rows and draw the ODD rows
 *    r < row1 - row0; P2 consumes col0 leading pixels without toggling the
 *    column parity and ignores col1; P3 draws nothing at col >= col1.
 *  - Tokens: c > 0, c pixel bytes (mode = b & 0xC0, palette index b & 0x3F);
 *    c < 0 skips -c; 0 nothing. -128 is 128 forward except after P2's left
 *    clip, where its remainder is a signed byte: back.
 *  - depth = (((depth + 8*(y & 1)) & 0xFFFF) + k0 * 0xFFF8) << 16, then
 *    before each shape row k = k0, k0 + 1, ..: depth += k < 0 ? -0x80000 :
 *    +0x100000 (mod 2^32). A pixel draws when its old dword's high word,
 *    unsigned, is <= depth's; opaque pixels (mode 0) write depth's high word
 *    while k (after the step) <= 0, every other write keeps the old one.
 *  - m1 / m2 are the words at 0x005881CC / 0x005881CE.
 *
 * Returns the original's eax in P1: h when h > 0, else k0. P2 and P3 return
 * 0 (the original's eax there depends on the path's last token, and no
 * caller reads it: INFERRED, render.md). Reads only its arguments, the shape
 * bytes, the 64 palette words and m1 / m2; writes only wb dwords. */
typedef struct {
    uint32_t* wb;               /* arg 0: the work buffer, [display+0x1C] */
    const int8_t* rle;          /* arg 1: the frame's RLE data */
    const uint16_t* pal;        /* arg 2: the palette, words 0..63 */
    int32_t stride;             /* arg 3: [display+4], W, in dwords */
    int32_t x, y;               /* arg 4, 5: the first drawn pixel, full scale */
    int32_t w, h;               /* arg 6, 7: the frame's size */
    int32_t col0, row0;         /* arg 8, 9: leading columns / rows clipped */
    int32_t col1, row1;         /* arg 10, 11: end column / row (exclusive) */
    uint32_t depth;             /* arg 12: the depth base, low 16 bits used */
    int32_t k0;                 /* arg 13: the row counter's start */
} BlrSpriteArgs;

#if defined(_M_IX86) || defined(__i386__)
/* On the 32-bit DLL the struct is the original's argument block (a hook may
 * pass a pointer to its stack arguments): 14 dwords, no padding. */
typedef char blr_sprite_args_is_56[(sizeof(BlrSpriteArgs) == 56) ? 1 : -1];
#endif

uint32_t blr_sprite2_draw(const BlrSpriteArgs* a, uint16_t m1, uint16_t m2);

/* ------------------------------------------ the zoom 0/1 sprite blitters
 * 0x00403F60 (0x00403F60..0x00404742: every type-3 sprite at zoom 0/1) and
 * 0x00402880 (0x00402880..0x00403141: the same with keylines, for sprites
 * whose object byte +0x29 is set). Every wb dword the original writes, the
 * port writes identically, for every input the original handles without
 * faulting, the quirks included, and it returns the original's eax.
 * docs/superpowers/specs/2026-12-06-sprite-bands-research.md, section 9.
 *
 * The arguments are BlrSpriteArgs (0x00405B20's 14), but 1:1:
 *  - shape row r (counted after the top clip) is drawn at wb + 4 * ((y + r)
 *    * stride + x), every column; offsets are 32-bit, as the original's.
 *  - Paths, as at zoom 2: P1, col0 <= 0 && row0 <= 0 && col1 >= w &&
 *    row1 >= h, every row r < h; P2, col0 > 0, and P3, otherwise, skip row0
 *    rows, then rows r < row1 - row0.
 *  - Tokens: c > 0, c pixel bytes; c < 0 skips -c; 0 nothing, except in
 *    0x00402880's P1 (below). -128 is 128 forward in P1, P3 and the top-clip
 *    skip; in P2 the part of a skip past the left clip is a signed byte, so
 *    with no clip left -128 moves the column and the pointer back 128.
 *  - P2 consumes col0 leading pixels (and skip columns) without moving the
 *    pointer. 0x00403F60's P2 draws nothing at col >= col1; 0x00402880's P2
 *    ignores col1. P3 draws nothing at col >= col1, and a skip moves the
 *    pointer only when it starts left of col1.
 *  - depth = ((depth & 0xFFFF) + k0 * 0xFFF8) << 16 (no +8 for an odd y),
 *    then before each shape row, skipped or drawn: depth += k < 0 ?
 *    -0x80000 : +0x100000, k = k0, k0 + 1, .. (mod 2^32). A pixel draws when
 *    its old dword's high word, unsigned, is <= depth's (a tie draws).
 *  - 0x00403F60: an opaque pixel (mode 0) writes the sprite depth; the three
 *    blends keep the old one. 0x00402880: every drawn pixel writes the
 *    sprite depth (its colour cut to 16 bits).
 *  - 0x00402880's P1 splits each run into a first pixel, the middle and a
 *    last pixel (a one-pixel run is its first pixel only, written once); a
 *    first or last pixel that FAILS the depth test is written as keyline &
 *    0xFFFF (depth 0), a failing middle pixel is left alone. Its token test
 *    is `jl`, so a 0 token draws the next byte as a one-pixel run. P2 and P3
 *    draw no keylines.
 *  - m1 / m2 are the words at 0x005881CC / 0x005881CE; keyline is the dword
 *    at 0x005881D4 (its high word is not used).
 *
 * Returns the original's eax: h when P1 has h <= 0, row1 - row0 when P2 /
 * P3 have row1 - row0 <= 0, else 0. Reads only its arguments, the shape
 * bytes and the 64 palette words; writes only wb dwords. */
uint32_t blr_sprite01_draw(const BlrSpriteArgs* a, uint16_t m1, uint16_t m2);
uint32_t blr_sprite01k_draw(const BlrSpriteArgs* a, uint16_t m1, uint16_t m2,
                            uint32_t keyline);

#endif
