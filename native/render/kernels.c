/* The exact C ports of 0x00401350, 0x00401550, and the pixel loops of 0x0040FB60,
 * 0x0040FE10 and the heat haze 0x004106C0 / 0x00410170. See
 * kernels.h for the contract; the comments here map each step to the x86.
 *
 * Index arithmetic is uint32_t, as the original's 32-bit registers are, and
 * is only then added to a pointer: on the 32-bit DLL that is the original's
 * address arithmetic exactly, and on the x64 test library it is the same for
 * every input that does not wrap the address space (which faults in the
 * original anyway). */
#include <string.h>

#include "kernels.h"

#if defined(_MSC_VER)
#define BLR_FORCEINLINE static __forceinline
#else
#define BLR_FORCEINLINE static inline
#endif

/* ------------------------------------------------------- background copy */

/* The colour globals as the tinted loop uses them, read once per call into
 * locals (see blr_bg_rows). */
typedef struct {
    uint32_t half;                                  /* mask_half >> 1 */
    uint32_t quart;                                 /* mask_quart >> 2 */
    uint32_t t1c, t1e, t1a;
} BgTint;

static BgTint bg_tint_of(const BlrColours* c)
{
    BgTint t;
    t.half = (uint32_t)c->mask_half >> 1;
    t.quart = (uint32_t)c->mask_quart >> 2;
    t.t1c = c->tint_1c;
    t.t1e = c->tint_1e;
    t.t1a = c->tint_1a;
    return t;
}

/* One tinted pixel (not 0x10000), dispatched on its mode byte as the jump
 * table at 0x00401538 does; the result is the new ecx. Modes above 4 skip
 * the table (`ja 0x00401451`) and leave ecx -- the previous pixel's value --
 * alone. Force-inlined: MSVC otherwise made it a call per pixel. */
BLR_FORCEINLINE uint32_t bg_tint(uint32_t v, uint8_t mode, const BgTint* t, uint32_t stale)
{
    uint32_t lo = v & 0xFFFF;
    switch (mode) {
    case 0:                                         /* 0x004013DE mov ecx, eax */
        return v;
    case 1:                                         /* 0x004013E2: 32-bit sum, whole dword */
        return t->t1c + ((lo >> 1) & t->half) + ((lo >> 2) & t->quart);
    case 2:                                         /* 0x00401416: add cx, word */
        return (uint16_t)(((lo >> 1) & t->half) + t->t1e);
    case 3:                                         /* 0x00401430: add cx, word */
        return (uint16_t)(((lo >> 2) & t->quart) + t->t1a);
    case 4:                                         /* 0x0040144C mov ecx, 0xFFFF */
        return 0xFFFF;
    default:
        return stale;
    }
}

uint32_t blr_bg_rows_total(const BlrBgArgs* a)
{
    /* plain loop (0x004014B1): returns on w == 0, h == 0, src == NULL, then
     * h >> 1 == 0. Tinted (0x00401360): only h >> 1 == 0 returns; w == 0
     * runs every row with no pixels. */
    if (!a->table && (a->w == 0 || a->src == 0))
        return 0;
    return a->h >> 1;
}

/* Output row r's first source index (dwords; also the table's index) and its
 * first destination index. */
static uint32_t bg_src_row(const BlrBgArgs* a, uint32_t r)
{
    return a->sstride * (a->sy + 2 * r) + a->sx;
}

static uint32_t bg_dst_row(const BlrBgArgs* a, uint32_t r)
{
    return ((a->dy >> 1) + r) * a->dstride + (a->dx >> 1);
}

uint32_t blr_bg_stale_before(const BlrBgArgs* a, const BlrColours* c, uint32_t row)
{
    /* ecx starts as argument 3 (0x0040139A) and is only changed by a pixel
     * that is not 0x10000 and has a mode 0..4; nothing else in the loop,
     * the row step included, touches it. So: the last such pixel before
     * `row`, scanning back. */
    uint32_t total = blr_bg_rows_total(a), last;
    if (!a->table || a->w == 0)
        return a->dstride;
    if (row > total)
        row = total;
    last = (a->w - 1) & ~1u;                        /* the last x = 0, 2, ... < w */
    while (row-- > 0) {
        uint32_t s = bg_src_row(a, row), x = last + 2;
        do {
            uint32_t v;
            uint8_t mode;
            x -= 2;
            v = a->src[s + x];
            mode = a->table[s + x];
            if (!(v & 0x10000) && mode <= 4) {
                BgTint t = bg_tint_of(c);
                return bg_tint(v, mode, &t, 0);
            }
        } while (x != 0);
    }
    return a->dstride;
}

void blr_bg_rows(const BlrBgArgs* a, const BlrColours* c, uint32_t row0,
                 uint32_t row1, uint32_t stale)
{
    /* Everything the loops read from *a and *c, in locals: the destination
     * stores are uint32_t, which may alias the uint32_t fields of both, so
     * reading them through the pointers reloads them at every pixel. With
     * bg_tint inlined, this took 1 thread at 2560x1440 from 9.9 to 6.3 ms
     * (tinted) and 3.9 to 2.4 ms (plain) (bench/bench.c). */
    const uint32_t* const src = a->src;
    uint32_t* const dst = a->dst;
    const uint8_t* const table = a->table;
    const uint32_t w = a->w;
    const BgTint t = bg_tint_of(c);
    uint32_t total = blr_bg_rows_total(a), r, x;

    if (row1 > total)
        row1 = total;
    for (r = row0; r < row1; ++r) {
        const uint32_t s = bg_src_row(a, r), d = bg_dst_row(a, r);
        const uint32_t* const sp = src + s;
        uint32_t* const dp = dst + d;
        if (!table) {                               /* 0x00401505 */
            for (x = 0; x < w; x += 2)
                dp[x >> 1] = sp[x];
            continue;
        }
        {
            const uint8_t* const tp = table + s;
            for (x = 0; x < w; x += 2) {            /* 0x004013B7 */
                uint32_t v = sp[x];
                if (v & 0x10000) {                  /* 0x00401468: whole, ecx kept */
                    dp[x >> 1] = v;
                    continue;
                }
                stale = bg_tint(v, tp[x], &t, stale);
                dp[x >> 1] = stale & 0xFFFF;        /* 0x0040145F and eax, 0xFFFF */
            }
        }
    }
}

/* --------------------------------------------- 1:1 background copy (zoom 0/1) */

/* The 16-bit-masked source arguments, as 0x00401550 uses them. */
static uint32_t bg1_sstride(const BlrBgArgs* a) { return a->sstride & 0xFFFF; }
static uint32_t bg1_w(const BlrBgArgs* a) { return a->w & 0xFFFF; }

uint32_t blr_bg1_rows_total(const BlrBgArgs* a)
{
    /* plain (0x004016EE): returns on w16 == 0, h16 == 0, src == NULL.
     * Tinted (0x00401562): h16 == 0 returns; w16 == 0 runs the rows with no
     * pixels, which writes nothing. */
    if (bg1_w(a) == 0 || (a->h & 0xFFFF) == 0)
        return 0;
    if (!a->table && a->src == 0)
        return 0;
    return a->h & 0xFFFF;
}

/* Source index (also the table's) of output row r's first pixel, 0x004015B3:
 * the 16-bit stride steps it per row. */
static uint32_t bg1_src_row(const BlrBgArgs* a, uint32_t r)
{
    return bg1_sstride(a) * ((a->sy & 0xFFFF) + r) + (a->sx & 0xFFFF);
}

static uint32_t bg1_dst_row(const BlrBgArgs* a, uint32_t r)
{
    return (a->dy + r) * a->dstride + a->dx;
}

uint32_t blr_bg1_stale_before(const BlrBgArgs* a, const BlrColours* c, uint32_t row)
{
    /* ecx starts as table + s0 (0x004015CA); only its low 16 bits ever reach
     * the output. Then as blr_bg_stale_before, over every pixel (the loop
     * steps by 1). */
    uint32_t total = blr_bg1_rows_total(a), w = bg1_w(a);
    if (!a->table || total == 0)
        return 0;
    if (row > total)
        row = total;
    while (row-- > 0) {
        uint32_t s = bg1_src_row(a, row), x = w;
        while (x-- > 0) {
            uint32_t v = a->src[s + x];
            uint8_t mode = a->table[s + x];
            if (!(v & 0x10000) && mode <= 4) {
                BgTint t = bg_tint_of(c);
                return bg_tint(v, mode, &t, 0) & 0xFFFF;
            }
        }
    }
    return ((uint32_t)(uintptr_t)a->table + bg1_src_row(a, 0)) & 0xFFFF;
}

void blr_bg1_rows(const BlrBgArgs* a, const BlrColours* c, uint32_t row0,
                  uint32_t row1, uint32_t stale)
{
    const uint32_t* const src = a->src;
    uint32_t* const dst = a->dst;
    const uint8_t* const table = a->table;
    const uint32_t w = bg1_w(a);
    const BgTint t = bg_tint_of(c);
    uint32_t total = blr_bg1_rows_total(a), r, x;

    if (row1 > total)
        row1 = total;
    if (!table) {
        /* 0x00401711..0x004017B9: rows BOTTOM-UP (row h-1 first), each a
         * forward copy. Matters only when destination rows overlap
         * (dstride < w, or 0): the upper row is written last. */
        for (r = row1; r-- > row0;)
            memcpy(dst + bg1_dst_row(a, r), src + bg1_src_row(a, r), (size_t)w * 4);
        return;
    }
    for (r = row0; r < row1; ++r) {
        const uint32_t s = bg1_src_row(a, r);
        const uint32_t* const sp = src + s;
        uint32_t* const dp = dst + bg1_dst_row(a, r);
        {
            const uint8_t* const tp = table + s;
            for (x = 0; x < w; ++x) {               /* 0x004015E9 */
                uint32_t v = sp[x];
                if (v & 0x10000) {                  /* 0x0040169E: whole, ecx kept */
                    dp[x] = v;
                    continue;
                }
                stale = bg_tint(v, tp[x], &t, stale);
                dp[x] = (v & 0xFFFF0000u) | (stale & 0xFFFF);   /* 0x00401687 */
            }
        }
    }
}

/* ------------------------------------------------------------ conversion */

/* 565 (0x0040FCC0): lut[(c>>11)+b] + lut[((c>>5)&0x3F)+b+32] + lut[(c&0x1F)+b+96]
 * 555 (0x0040FBDB): lut[(c>>10)+b] + lut[((c>>5)&0x1F)+b+32] + lut[(c&0x1F)+b+64]
 * with b = light << 7, summed in 16 bits.
 *
 * One loop body, inlined twice with the format's constants: selecting them
 * at run time inside the loop (variable shifts, three more live registers on
 * x86) cost ~19% at 2560x1440 (bench/bench.c). */
BLR_FORCEINLINE void conv_rows_fmt(const BlrConvArgs* a, uint32_t row0, uint32_t row1,
                                   const uint32_t shift, const uint32_t gmask,
                                   const uint32_t boff)
{
    const uint16_t* lut = a->lut;
    uint32_t r, x;

    if (row1 > a->rows)
        row1 = a->rows;
    for (r = row0; r < row1; ++r) {
        const uint32_t* s = a->src + (size_t)r * a->width;
        const uint8_t* l = a->light + (size_t)r * a->width;
        uint8_t* d = a->dst + (size_t)r * a->pitch;
        /* pairs, as the original: pixel x in the low word, x + 1 in the
         * high word of one dword store */
        for (x = 0; x + 2 <= a->width; x += 2) {
            uint32_t c0 = s[x] & 0xFFFF, b0 = (uint32_t)l[x] << 7;
            uint32_t c1 = s[x + 1] & 0xFFFF, b1 = (uint32_t)l[x + 1] << 7;
            uint32_t p0 = (uint16_t)(lut[(c0 >> shift) + b0]
                                     + lut[((c0 >> 5) & gmask) + b0 + 32]
                                     + lut[(c0 & 0x1F) + b0 + boff]);
            uint32_t p1 = (uint16_t)(lut[(c1 >> shift) + b1]
                                     + lut[((c1 >> 5) & gmask) + b1 + 32]
                                     + lut[(c1 & 0x1F) + b1 + boff]);
            uint32_t pair = p0 | (p1 << 16);
            memcpy(d + 2 * (size_t)x, &pair, 4);
        }
    }
}

void blr_conv_rows(const BlrConvArgs* a, uint32_t row0, uint32_t row1)
{
    if (a->is555)
        conv_rows_fmt(a, row0, row1, 10, 0x1F, 64);
    else
        conv_rows_fmt(a, row0, row1, 11, 0x3F, 96);
}

/* ------------------------------------------------ zoom-0 lit conversion */

/* One lit channel set of a work pixel x with light word b (= light << 7): the
 * three LUT reads, as the original (555: 0x0040FEE0.., 565: 0x0040FFEF..). */
typedef struct {
    uint32_t r, g, b;
} Lit;

BLR_FORCEINLINE Lit conv0_lit(const uint16_t* lut, uint32_t x, uint32_t light7,
                              const uint32_t shift, const uint32_t gmask,
                              const uint32_t boff)
{
    Lit l;
    l.r = lut[(uint16_t)((x >> shift) + light7)];
    l.g = lut[(uint16_t)(((x >> 5) & gmask) + light7 + 32)];
    l.b = lut[(uint16_t)((x & 0x1F) + light7 + boff)];
    return l;
}

/* The output dword of a zoom-0 work pixel from P's and Q's lit channels:
 * high word P's colour, low word the per-channel average (0x0040FF37..,
 * 0x00410071..; the same in 0x00410170's loops). */
BLR_FORCEINLINE uint32_t conv0_pair(Lit lp, Lit lq, const int fmt565)
{
    uint32_t hi = (uint16_t)(lp.r + lp.g + lp.b), lo;
    if (fmt565)
        lo = (((lp.r >> 1) + (lq.r >> 1)) & 0xF800)
             + (((uint16_t)(lp.b + lq.b) >> 1) & 0x1F)
             + (((uint16_t)(lp.g + lq.g) >> 1) & 0x7E0);
    else
        lo = (((uint16_t)(lp.r + lq.r) >> 1) & 0x7C00)
             + (((uint16_t)(lp.b + lq.b) >> 1) & 0x1F)
             + (((uint16_t)(lp.g + lq.g) >> 1) & 0x3E0);
    return lo | (hi << 16);
}

/* As conv_rows_fmt, one body per format, constants folded in. The 16-bit
 * adds of the original are uint16_t casts here. */
BLR_FORCEINLINE void conv0_rows_fmt(const BlrConv0Args* a, uint32_t row0, uint32_t row1,
                                    const int fmt565, const uint32_t shift,
                                    const uint32_t gmask, const uint32_t boff)
{
    const uint16_t* const lut = a->lut;
    const uint32_t halfw = a->halfw;
    const size_t stride = 2 * (size_t)halfw;
    uint32_t r, i;

    if (halfw == 0 || a->rows == 0)
        return;
    if (row1 > a->rows)
        row1 = a->rows;
    for (r = row0; r < row1; ++r) {
        const uint32_t* const s = a->src + (size_t)r * stride;
        const uint8_t* const l = a->light + (size_t)r * stride;
        uint8_t* const d0 = a->dst + 2 * (size_t)r * a->pitch;
        uint8_t* const d1 = d0 + a->pitch;
        uint32_t pair = 0;
        for (i = 0; i < halfw; ++i) {
            uint32_t p = s[i] & 0xFFFF;
            uint32_t q = s[(ptrdiff_t)i - 1] & 0xFFFF;     /* i = 0, r = 0: src[-1] */
            Lit lp = conv0_lit(lut, p, (uint32_t)l[i + 1] << 7, shift, gmask, boff);
            Lit lq = conv0_lit(lut, q, (uint32_t)l[i] << 7, shift, gmask, boff);
            pair = conv0_pair(lp, lq, fmt565);
            memcpy(d0 + 4 * (size_t)i, &pair, 4);
            memcpy(d1 + 4 * (size_t)i, &pair, 4);
        }
        if (fmt565) {               /* 0x004100DC: mov [edi-2], bx -- bx is lo */
            uint16_t last = (uint16_t)pair;
            memcpy(d0 + 4 * (size_t)halfw - 2, &last, 2);
        }                           /* 555 (0x0040FF9C): bx = hi, already there */
    }
}

void blr_conv0_rows(const BlrConv0Args* a, uint32_t row0, uint32_t row1)
{
    if (a->is555)
        conv0_rows_fmt(a, row0, row1, 0, 10, 0x1F, 64);
    else
        conv0_rows_fmt(a, row0, row1, 1, 11, 0x3F, 96);
}

/* ------------------------------------------------------------ the heat haze */

/* One unlit pixel, as 0x004106C0's loops (555 0x004107B3.., 565 0x00410895..):
 * the 16-bit sum of the three LUT words, light 0. */
BLR_FORCEINLINE uint32_t haze_conv(const uint16_t* lut, uint32_t p,
                                   const uint32_t shift, const uint32_t gmask,
                                   const uint32_t boff)
{
    return (uint16_t)(lut[p >> shift] + lut[((p >> 5) & gmask) + 32]
                      + lut[(p & 0x1F) + boff]);
}

/* The wave row of output (or work) row r: the original's phase, +0x20 per
 * row and back to 0 at 0x300 (0x0041081B.., 0x0041030A..), from r alone. */
static const uint8_t* haze_wave_row(const uint8_t* wave, uint32_t r)
{
    return wave + (r % 24) * 32;
}

BLR_FORCEINLINE void haze_rows_fmt(const BlrHazeArgs* a, uint32_t row0, uint32_t row1,
                                   const uint32_t shift, const uint32_t gmask,
                                   const uint32_t boff)
{
    const uint16_t* const lut = a->lut;
    const uint32_t w = a->width;
    uint32_t r, c;

    if (w == 0 || (w & 1) || a->rows == 0)
        return;
    if (row1 > a->rows)
        row1 = a->rows;
    for (r = row0; r < row1; ++r) {
        const uint32_t* const s = a->src + (size_t)r * w;
        const uint8_t* const tbl = haze_wave_row(a->wave, r);
        uint8_t* const d = a->dst + (size_t)r * a->pitch;
        /* ecx = k = c - W runs -W, -W+2, .. -2 (add ecx, 2 / jne) */
        for (c = 0; c < w; c += 2) {
            const uint32_t k = (c - w) & 0x1F;
            uint32_t lo = s[c + tbl[k + 1]] & 0xFFFF;       /* 0x00410799 */
            uint32_t hi = s[c + 1 + tbl[k]] & 0xFFFF;       /* 0x004107A9 */
            uint32_t pair = haze_conv(lut, lo, shift, gmask, boff)
                            | (haze_conv(lut, hi, shift, gmask, boff) << 16);
            memcpy(d + 2 * (size_t)c, &pair, 4);            /* 0x0041080B */
        }
    }
}

void blr_haze_rows(const BlrHazeArgs* a, uint32_t row0, uint32_t row1)
{
    if (a->is555)
        haze_rows_fmt(a, row0, row1, 10, 0x1F, 64);
    else
        haze_rows_fmt(a, row0, row1, 11, 0x3F, 96);
}

BLR_FORCEINLINE void haze0_rows_fmt(const BlrHaze0Args* a, uint32_t row0, uint32_t row1,
                                    const int fmt565, const uint32_t shift,
                                    const uint32_t gmask, const uint32_t boff)
{
    const uint16_t* const lut = a->lut;
    const uint32_t halfw = a->halfw;
    const size_t stride = 2 * (size_t)halfw;
    uint32_t r, i;

    if (halfw == 0 || a->rows == 0)
        return;
    if (row1 > a->rows)
        row1 = a->rows;
    for (r = row0; r < row1; ++r) {
        const uint32_t* const s = a->src + (size_t)r * stride;
        const uint8_t* const tbl = haze_wave_row(a->wave, r);
        uint8_t* const d0 = a->dst + 2 * (size_t)r * a->pitch;
        uint8_t* const d1 = d0 + a->pitch;
        /* ecx = k = i - halfW runs -halfW .. -1 (inc ecx / jne) */
        for (i = 0; i < halfw; ++i) {
            const uint32_t j = i + tbl[(i - halfw) & 0x1F];     /* 0x00410249 */
            uint32_t p = s[j] & 0xFFFF;                         /* 0x0041024E */
            uint32_t q = s[(ptrdiff_t)j - 1] & 0xFFFF;          /* 0x00410252; src[-1] */
            Lit lp = conv0_lit(lut, p, 0, shift, gmask, boff);
            Lit lq = conv0_lit(lut, q, 0, shift, gmask, boff);
            uint32_t pair = conv0_pair(lp, lq, fmt565);
            memcpy(d0 + 4 * (size_t)i, &pair, 4);
            memcpy(d1 + 4 * (size_t)i, &pair, 4);
        }
        /* 0x00410302 / 0x00410436: shr ebx, 16 / mov [edi-2], bx rewrites
         * row 2r's last word with the high word it already holds, in BOTH
         * formats: nothing to do. */
    }
}

void blr_haze0_rows(const BlrHaze0Args* a, uint32_t row0, uint32_t row1)
{
    if (a->is555)
        haze0_rows_fmt(a, row0, row1, 0, 10, 0x1F, 64);
    else
        haze0_rows_fmt(a, row0, row1, 1, 11, 0x3F, 96);
}

/* ------------------------------------------------------------------ bands */

void blr_bg_band(const void* job, uint32_t row0, uint32_t row1)
{
    const BlrBgJob* j = (const BlrBgJob*)job;
    blr_bg_rows(j->a, j->c, row0, row1, blr_bg_stale_before(j->a, j->c, row0));
}

void blr_bg1_band(const void* job, uint32_t row0, uint32_t row1)
{
    const BlrBgJob* j = (const BlrBgJob*)job;
    blr_bg1_rows(j->a, j->c, row0, row1, blr_bg1_stale_before(j->a, j->c, row0));
}

void blr_conv_band(const void* args, uint32_t row0, uint32_t row1)
{
    blr_conv_rows((const BlrConvArgs*)args, row0, row1);
}

void blr_conv0_band(const void* args, uint32_t row0, uint32_t row1)
{
    blr_conv0_rows((const BlrConv0Args*)args, row0, row1);
}

void blr_haze_band(const void* args, uint32_t row0, uint32_t row1)
{
    blr_haze_rows((const BlrHazeArgs*)args, row0, row1);
}

void blr_haze0_band(const void* args, uint32_t row0, uint32_t row1)
{
    blr_haze0_rows((const BlrHaze0Args*)args, row0, row1);
}

/* -------------------------------------------------- the night-light stamps
 * 0x004073A0 (zoom 2) and 0x00407110 (zoom 0 / 1). Each path's drawn row is
 * one function with a `draw` flag: with it, the row writes as the original
 * does; without it, the row only consumes its tokens, exactly as the drawn
 * row would (the same column, left-clip and pointer arithmetic, no store),
 * so a band can start at any row. A drawn row's state starts afresh: the
 * column at 0, the left-clip count at col0, the pointer at the row's start.
 *
 * Offsets from lm are uint32_t, as the original's pointer arithmetic is,
 * and are only then added to lm as a signed 32-bit offset (see the top of
 * this file). */

typedef struct {
    uint8_t* lm;
    int64_t lo, hi;             /* the writable offsets, when windowed */
    int windowed;
    uint32_t refused;
} StampOut;

/* One write: 0x00407193..0x004071AC and the five like it. Signed compare
 * (`cmp ebp,ebx / jle`): v - 0x18 is -0x18..0xE7, the old byte 0..0xFF. */
BLR_FORCEINLINE void stamp_put(StampOut* o, uint32_t off, uint8_t v)
{
    int32_t so = (int32_t)off;
    uint8_t* d;
    if (o->windowed && (so < o->lo || so >= o->hi)) {
        o->refused++;
        return;
    }
    d = o->lm + (intptr_t)so;
    if ((int32_t)v - 0x18 > (int32_t)*d)
        *d = (uint8_t)(v - 0x18);
}

/* 1: unclipped; 2: left clip (col0 > 0); 3: top / right / bottom clip.
 * 0x00407133 / 0x00407147 / 0x00407151 / 0x0040715D, and 0x004073D6 /
 * 0x004073E6 / 0x004073F0 / 0x004073FC: all signed. */
static int stamp_path(const BlrStampArgs* a)
{
    if (a->col0 > 0)
        return 2;
    if (a->row0 > 0 || a->col1 < a->w || a->row1 < a->h)
        return 3;
    return 1;
}

/* The drawn-row count, or <= 0 for none: h in P1 (`test / jle` at
 * 0x00407165, 0x0040740A); row1 - row0 in P2 / P3 (0x00407220, 0x0040730A,
 * 0x00407508, 0x0040765C), 32-bit. */
static int32_t stamp_rows(const BlrStampArgs* a, int path)
{
    if (path == 1)
        return a->h;
    return (int32_t)((uint32_t)a->row1 - (uint32_t)a->row0);
}

/* The top clip's row skip, row0 rows (0x004071F6, 0x004072E3, 0x004074DF,
 * 0x00407634, the same in all four): c >= 0 skips c columns and c bytes,
 * c < 0 skips -c columns (-128: 128). */
static const uint8_t* stamp_skip_top(const uint8_t* s, int32_t w, int32_t n)
{
    int32_t i;
    for (i = 0; i < n; ++i) {
        int32_t col = 0;
        while (col < w) {
            int32_t c = (int8_t)*s++;
            if (c >= 0) {
                col += c;
                s += c;
            } else {
                col -= c;
            }
        }
    }
    return s;
}

/* -- zoom 0 / 1, 0x00407110: one shape pixel per light-map byte. */

/* P1, 0x0040717B: no clip. A run writes every pixel; c <= 0 skips -c
 * (0x004071BB: movsx, so -128 skips 128). */
static const uint8_t* z01_p1(const BlrStampArgs* a, const uint8_t* s, uint32_t d,
                             StampOut* o, int draw)
{
    int32_t col = 0;
    while (col < a->w) {
        int32_t c = (int8_t)*s++;
        if (c > 0) {
            if (draw) {
                int32_t i;
                for (i = 0; i < c; ++i)
                    stamp_put(o, d + (uint32_t)i, s[i]);
            }
            s += c;
            d += (uint32_t)c;
            col += c;
        } else {
            col -= c;
            d -= (uint32_t)c;
        }
    }
    return s;
}

/* P3, 0x0040731C: pixels at col >= col1 are not written and do not move the
 * pointer; a skip moves it only when it starts left of col1 (0x00407362). */
static const uint8_t* z01_p3(const BlrStampArgs* a, const uint8_t* s, uint32_t d,
                             StampOut* o, int draw)
{
    int32_t col = 0;
    while (col < a->w) {
        int32_t c = (int8_t)*s++;
        if (c < 0) {
            if (col < a->col1)
                d -= (uint32_t)c;
            col -= c;
        } else if (c > 0) {
            if (draw) {
                int64_t m = (int64_t)a->col1 - col;     /* pixels left of col1 */
                int32_t i, n = m <= 0 ? 0 : (m >= c ? c : (int32_t)m);
                for (i = 0; i < n; ++i)
                    stamp_put(o, d + (uint32_t)i, s[i]);
                d += (uint32_t)n;
            }
            s += c;
            col += c;
        }
    }
    return s;
}

/* P2, 0x00407236: the first col0 pixels of the row (literal or skipped) are
 * consumed without moving the pointer; then as P3. A skip token n = -c
 * (`neg dl`, 0x00407298) first consumes up to the clip count, then moves
 * column and pointer by the rest as a SIGNED byte: -128 met with no clip
 * left moves both BACK 128. */
static const uint8_t* z01_p2(const BlrStampArgs* a, const uint8_t* s, uint32_t d,
                             StampOut* o, int draw)
{
    uint32_t e = (uint32_t)a->col0;
    int32_t col = 0;
    while (col < a->w) {
        int32_t c = (int8_t)*s++;
        if (c > 0) {
            uint32_t k = e < (uint32_t)c ? e : (uint32_t)c;     /* clipped */
            e -= k;
            if (draw) {
                int64_t m = (int64_t)a->col1 - col - (int32_t)k;
                int32_t i, n = c - (int32_t)k;
                if (m < n)
                    n = m <= 0 ? 0 : (int32_t)m;
                for (i = 0; i < n; ++i)
                    stamp_put(o, d + (uint32_t)i, s[(int32_t)k + i]);
                d += (uint32_t)n;
            }
            s += c;
            col += c;
        } else {
            uint8_t n = (uint8_t)-c;
            int32_t rest;
            if (e != 0) {
                do {
                    if (n == 0)
                        break;
                    e--;
                    col++;
                    n--;
                } while (e != 0);
            }
            rest = (int8_t)n;
            col += rest;
            d += (uint32_t)rest;
        }
    }
    return s;
}

/* -- zoom 2, 0x004073A0: half resolution. A pixel is written only where
 * x + col and y + r are both even; the pointer moves once per such pixel
 * (written, or skipped by a skip token), never for the others. A row with
 * y + r odd writes nothing and moves nothing: it only consumes tokens. */

/* Even numbers in [x, x + n), n >= 0. */
static uint32_t even_count(uint32_t x, uint32_t n)
{
    return (n + 1 - (x & 1)) >> 1;
}

/* A skip token in a drawn row of P1 / P3 (0x00407484, 0x004076F2): n = -c
 * as a SIGNED byte, so -128 does nothing (`neg cl / jle`). */
BLR_FORCEINLINE void z2_skip(const BlrStampArgs* a, int32_t c, int32_t* col,
                             uint32_t* d)
{
    int32_t n = (int8_t)(uint8_t)-c;
    if (n > 0) {
        *d += even_count((uint32_t)a->x + (uint32_t)*col, (uint32_t)n);
        *col += n;
    }
}

/* Pixels [i0, m) of a run at column `col`, every even x + i: written. */
BLR_FORCEINLINE uint32_t z2_run(const BlrStampArgs* a, const uint8_t* s, int32_t col,
                                int32_t i0, int32_t m, uint32_t d, StampOut* o)
{
    uint32_t x = (uint32_t)a->x + (uint32_t)col;
    int32_t i = i0 + (int32_t)((x + (uint32_t)i0) & 1);
    for (; i < m; i += 2)
        stamp_put(o, d++, s[i]);
    return d;
}

/* P1, 0x00407414. */
static const uint8_t* z2_p1(const BlrStampArgs* a, const uint8_t* s, uint32_t d,
                            StampOut* o, int draw)
{
    int32_t col = 0;
    while (col < a->w) {
        int32_t c = (int8_t)*s++;
        if (c < 0) {
            z2_skip(a, c, &col, &d);
        } else if (c > 0) {
            if (draw)
                d = z2_run(a, s, col, 0, c, d, o);
            s += c;
            col += c;
        }
    }
    return s;
}

/* P3, 0x00407670: a run's pixels at col >= col1 are not written; a skip
 * moves the pointer whatever col1 is. */
static const uint8_t* z2_p3(const BlrStampArgs* a, const uint8_t* s, uint32_t d,
                            StampOut* o, int draw)
{
    int32_t col = 0;
    while (col < a->w) {
        int32_t c = (int8_t)*s++;
        if (c < 0) {
            z2_skip(a, c, &col, &d);
        } else if (c > 0) {
            if (draw) {
                int64_t m = (int64_t)a->col1 - col;
                d = z2_run(a, s, col, 0, m <= 0 ? 0 : (m >= c ? c : (int32_t)m), d, o);
            }
            s += c;
            col += c;
        }
    }
    return s;
}

/* P2, 0x0040751E: the first col0 pixels are consumed with no parity test and
 * no pointer move, but still count in the column (so in x + col's parity).
 * A skip token n = -c (`neg al`, 0x004075C4) consumes the clip first; the
 * rest moves on only if it is > 0 as a SIGNED byte: -128 met with no clip
 * left does nothing. */
static const uint8_t* z2_p2(const BlrStampArgs* a, const uint8_t* s, uint32_t d,
                            StampOut* o, int draw)
{
    uint32_t e = (uint32_t)a->col0;
    int32_t col = 0;
    while (col < a->w) {
        int32_t c = (int8_t)*s++;
        if (c > 0) {
            uint32_t k = e < (uint32_t)c ? e : (uint32_t)c;
            e -= k;
            if (draw) {
                int64_t m = (int64_t)a->col1 - col;
                d = z2_run(a, s, col, (int32_t)k,
                           m <= 0 ? 0 : (m >= c ? c : (int32_t)m), d, o);
            }
            s += c;
            col += c;
        } else {
            uint8_t n = (uint8_t)-c;
            if (e != 0) {
                do {
                    if (n == 0)
                        break;
                    e--;
                    col++;
                    n--;
                } while (e != 0);
            }
            if ((int8_t)n > 0) {
                d += even_count((uint32_t)a->x + (uint32_t)col, n);
                col += n;
            }
        }
    }
    return s;
}

typedef const uint8_t* (*StampRowFn)(const BlrStampArgs*, const uint8_t*, uint32_t,
                                     StampOut*, int);

/* The stamp, every drawn row (windowed == 0), or only the rows whose nominal
 * row is in [y0, y1), their writes limited to [y0, y1) * stride. Returns the
 * refused writes. */
static uint32_t stamp_run(const BlrStampArgs* a, uint32_t kind, int windowed,
                          int64_t y0, int64_t y1)
{
    static const StampRowFn z01[3] = { z01_p1, z01_p2, z01_p3 };
    static const StampRowFn z2[3] = { z2_p1, z2_p2, z2_p3 };
    StampOut o;
    int path = stamp_path(a);
    int32_t rows = stamp_rows(a, path), r;
    const uint8_t* s = a->shape;
    StampRowFn row = (kind == BLR_STAMP_Z2 ? z2 : z01)[path - 1];
    uint32_t base;
    int64_t ybase;

    o.lm = a->lm;
    o.windowed = windowed;
    o.lo = y0 * a->stride;
    o.hi = y1 * a->stride;
    o.refused = 0;
    if (path != 1 && a->row0 > 0)
        s = stamp_skip_top(s, a->w, a->row0);
    if (rows <= 0)
        return 0;
    if (kind == BLR_STAMP_Z2) {
        /* 0x004073A1..0x004073C9: lm + trunc(y/2)*stride + trunc(x/2) */
        base = (uint32_t)(a->y / 2) * (uint32_t)a->stride + (uint32_t)(a->x / 2);
        ybase = a->y / 2;
    } else {
        /* 0x00407110..0x00407124: lm + y*stride + x */
        base = (uint32_t)a->y * (uint32_t)a->stride + (uint32_t)a->x;
        ybase = a->y;
    }
    for (r = 0; r < rows; ++r) {
        int64_t ny;
        uint32_t d;
        int draw = 1;
        if (kind == BLR_STAMP_Z2) {
            ny = ybase + (r >> 1);
            d = base + (uint32_t)(r >> 1) * (uint32_t)a->stride;
            if (((uint32_t)a->y + (uint32_t)r) & 1)
                draw = 0;                       /* odd screen row */
        } else {
            ny = ybase + r;
            d = base + (uint32_t)r * (uint32_t)a->stride;
        }
        if (windowed) {
            if (ny >= y1)
                break;
            if (ny < y0)
                draw = 0;
        }
        s = row(a, s, d, &o, draw);
    }
    return o.refused;
}

void blr_stamp2(const BlrStampArgs* a)
{
    stamp_run(a, BLR_STAMP_Z2, 0, 0, 0);
}

void blr_stamp01(const BlrStampArgs* a)
{
    stamp_run(a, BLR_STAMP_Z01, 0, 0, 0);
}

uint32_t blr_stamp2_rows(const BlrStampArgs* a, int32_t y0, int32_t y1)
{
    return stamp_run(a, BLR_STAMP_Z2, 1, y0, y1);
}

uint32_t blr_stamp01_rows(const BlrStampArgs* a, int32_t y0, int32_t y1)
{
    return stamp_run(a, BLR_STAMP_Z01, 1, y0, y1);
}

int blr_stamp_rows_span(const BlrStampArgs* a, uint32_t kind, int64_t* first,
                        int64_t* end)
{
    int32_t rows = stamp_rows(a, stamp_path(a));
    if (rows <= 0)
        return 0;
    if (kind == BLR_STAMP_Z2) {
        *first = a->y / 2;
        *end = *first + ((rows - 1) >> 1) + 1;
    } else {
        *first = a->y;
        *end = (int64_t)a->y + rows;
    }
    return 1;
}
