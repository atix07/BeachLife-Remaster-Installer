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

#endif
