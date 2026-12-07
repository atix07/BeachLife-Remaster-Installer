/* The exact C ports of 0x00401350, 0x00401550, and the pixel loops of 0x0040FB60,
 * 0x0040FE10 and the heat haze 0x004106C0 / 0x00410170. See
 * kernels.h for the contract; the comments here map each step to the x86.
 *
 * Index arithmetic is uint32_t, as the original's 32-bit registers are, and
 * is only then added to a pointer: on the 32-bit DLL that is the original's
 * address arithmetic exactly, and on the x64 test library it is the same for
 * every input that does not wrap the address space (which faults in the
 * original anyway). */
#include <emmintrin.h>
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

/* ------------------------------------------ the background cache's kernels
 * SSE2 only (no MMX: the haze and zoom-0 thunks resume past the original's
 * `emms`). The sea's tinted pixels have modes 0 and 1, which 0x00401350's
 * loop computes without the carried pixel: mode 0 (0x004013DE) is the pixel,
 * mode 1 (0x004013E2) tint1 of its low word. Neither reads ecx, so a row of
 * modes 0 / 1 only needs no carry; any other mode sends the row to the port. */

/* A block's dword for tile dword v. */
static uint32_t bgc_value(uint32_t v, uint32_t tinted)
{
    return (!tinted || (v & 0x10000)) ? v : (v & 0xFFFF);
}

void blr_bgc_build(uint32_t* blk, const uint32_t* tile, uint32_t tinted)
{
    uint32_t r, x;
    for (r = 0; r < BLR_BGC_SIDE; ++r) {
        const uint32_t* const sp = tile + 2 * r * BLR_BGC_TILE;
        uint32_t* const bp = blk + r * BLR_BGC_SIDE;
        for (x = 0; x < BLR_BGC_SIDE; ++x)
            bp[x] = bgc_value(sp[2 * x], tinted);
    }
}

uint32_t blr_bgc_check(uint32_t* blk, const uint32_t* tile, uint32_t tinted)
{
    uint32_t r, x, differed = 0;
    for (r = 0; r < BLR_BGC_SIDE; ++r) {
        const uint32_t* const sp = tile + 2 * r * BLR_BGC_TILE;
        uint32_t* const bp = blk + r * BLR_BGC_SIDE;
        for (x = 0; x < BLR_BGC_SIDE; ++x) {
            uint32_t v = bgc_value(sp[2 * x], tinted);
            if (bp[x] != v) {
                bp[x] = v;
                differed = 1;
            }
        }
    }
    return differed;
}

int blr_bgc_usable(const BlrBgArgs* a)
{
    return a->sstride == BLR_BGC_TILE && !((a->sx | a->sy) & 1) && a->w > 0
           && a->sx <= BLR_BGC_TILE && a->w <= BLR_BGC_TILE - a->sx
           && a->sy <= BLR_BGC_TILE && a->h <= BLR_BGC_TILE - a->sy;
}

/* The constants of the SSE2 sea loops. */
typedef struct {
    __m128i half, quart, t1c;           /* BgTint's, in every dword */
    __m128i lo16, flag, one, zero;
} BgcVec;

static BgcVec bgc_vec_of(const BgTint* t)
{
    BgcVec k;
    k.half = _mm_set1_epi32((int)t->half);
    k.quart = _mm_set1_epi32((int)t->quart);
    k.t1c = _mm_set1_epi32((int)t->t1c);
    k.lo16 = _mm_set1_epi32(0xFFFF);
    k.flag = _mm_set1_epi32(0x10000);
    k.one = _mm_set1_epi32(1);
    k.zero = _mm_setzero_si128();
    return k;
}

/* Four sea pixels v with their four mode dwords m: the low words of the
 * pixels that are not 0x10000 and have mode 1 replaced by tint1's (the high
 * words kept); every other pixel as it is. tint1 of v's whole dword equals
 * tint1 of its low word: half <= 0x7FFF and quart <= 0x3FFF mask off
 * every bit shifted down from the high word. */
BLR_FORCEINLINE __m128i bgc_sea4(__m128i v, __m128i m, const BgcVec* k)
{
    __m128i t = _mm_add_epi32(k->t1c, _mm_add_epi32(
        _mm_and_si128(_mm_srli_epi32(v, 1), k->half),
        _mm_and_si128(_mm_srli_epi32(v, 2), k->quart)));
    __m128i sel = _mm_and_si128(_mm_cmpeq_epi32(m, k->one),
                                _mm_cmpeq_epi32(_mm_and_si128(v, k->flag), k->zero));
    return _mm_xor_si128(v, _mm_and_si128(_mm_xor_si128(v, t),
                                          _mm_and_si128(sel, k->lo16)));
}

/* Nonzero when some dword of the OR of mode dwords `modes` is above 1. */
BLR_FORCEINLINE int bgc_high(__m128i modes, const BgcVec* k)
{
    return _mm_movemask_epi8(_mm_cmpeq_epi32(_mm_andnot_si128(k->one, modes),
                                             k->zero)) != 0xFFFF;
}

uint32_t blr_bgc_rows(const BlrBgArgs* a, const BlrColours* c, const uint32_t* blk,
                      uint32_t row0, uint32_t row1)
{
    const uint32_t n = (a->w + 1) >> 1;             /* the pixels x = 0, 2, .. < w */
    const uint8_t* const table = a->table;
    const BgTint t = bg_tint_of(c);
    const BgcVec k = bgc_vec_of(&t);
    const __m128i evenb = _mm_set1_epi16(0x00FF);
    uint32_t total = blr_bg_rows_total(a), handed = 0, r, i;

    if (row1 > total)
        row1 = total;
    for (r = row0; r < row1; ++r) {
        const uint32_t* const b = blk + ((a->sy >> 1) + r) * BLR_BGC_SIDE + (a->sx >> 1);
        uint32_t* const d = a->dst + bg_dst_row(a, r);
        const uint8_t* tp;
        __m128i modes = k.zero;
        int high = 0;
        if (!table) {                               /* 0x00401505 */
            memcpy(d, b, (size_t)n * 4);
            continue;
        }
        /* pixel i's mode is tp[2i]. The 8-byte load at tp + 2i reaches
         * tp[2i + 7] <= tp[2n - 1]: the row's used bytes (tp[0..w-1]), plus
         * tp[w] when w is odd, which sx + w <= 127 keeps in the tile's row */
        tp = table + bg_src_row(a, r);
        for (i = 0; i + 4 <= n; i += 4) {
            __m128i m = _mm_unpacklo_epi16(_mm_and_si128(
                _mm_loadl_epi64((const __m128i*)(tp + 2 * i)), evenb), k.zero);
            modes = _mm_or_si128(modes, m);
            _mm_storeu_si128((__m128i*)(d + i),
                             bgc_sea4(_mm_loadu_si128((const __m128i*)(b + i)), m, &k));
        }
        for (; i < n; ++i) {
            uint32_t v = b[i], mode = tp[2 * i];
            if ((v & 0x10000) || mode == 0)
                d[i] = v;
            else if (mode == 1)
                d[i] = (t.t1c + ((v >> 1) & t.half) + ((v >> 2) & t.quart)) & 0xFFFF;
            else
                high = 1;
        }
        if (high || bgc_high(modes, &k)) {
            blr_bg_rows(a, c, r, r + 1, blr_bg_stale_before(a, c, r));
            ++handed;
        }
    }
    return handed;
}

uint32_t blr_bg1_sea_rows(const BlrBgArgs* a, const BlrColours* c, uint32_t row0,
                          uint32_t row1)
{
    const uint32_t* const src = a->src;
    uint32_t* const dst = a->dst;
    const uint8_t* const table = a->table;
    const uint32_t w = bg1_w(a);
    const BgTint t = bg_tint_of(c);
    const BgcVec k = bgc_vec_of(&t);
    uint32_t total = blr_bg1_rows_total(a), handed = 0, r, x;

    if (!table) {
        blr_bg1_rows(a, c, row0, row1, 0);
        return 0;
    }
    if (row1 > total)
        row1 = total;
    for (r = row0; r < row1; ++r) {
        const uint32_t s = bg1_src_row(a, r);
        const uint32_t* const sp = src + s;
        const uint8_t* const tp = table + s;
        uint32_t* const dp = dst + bg1_dst_row(a, r);
        __m128i modes = k.zero;
        int high = 0;
        /* eight pixels, their modes tp[x..x+7] (0x00401550 reads every byte):
         * inside the row's used bytes */
        for (x = 0; x + 8 <= w; x += 8) {
            __m128i mw = _mm_unpacklo_epi8(_mm_loadl_epi64((const __m128i*)(tp + x)),
                                           k.zero);
            __m128i m0 = _mm_unpacklo_epi16(mw, k.zero);
            __m128i m1 = _mm_unpackhi_epi16(mw, k.zero);
            modes = _mm_or_si128(modes, _mm_or_si128(m0, m1));
            _mm_storeu_si128((__m128i*)(dp + x),
                             bgc_sea4(_mm_loadu_si128((const __m128i*)(sp + x)), m0, &k));
            _mm_storeu_si128((__m128i*)(dp + x + 4),
                             bgc_sea4(_mm_loadu_si128((const __m128i*)(sp + x + 4)), m1, &k));
        }
        for (; x < w; ++x) {
            uint32_t v = sp[x], mode = tp[x];
            if ((v & 0x10000) || mode == 0)
                dp[x] = v;
            else if (mode == 1)
                dp[x] = (v & 0xFFFF0000u)
                        | ((t.t1c + (((v & 0xFFFF) >> 1) & t.half)
                            + (((v & 0xFFFF) >> 2) & t.quart)) & 0xFFFF);
            else
                high = 1;
        }
        if (high || bgc_high(modes, &k)) {
            blr_bg1_rows(a, c, r, r + 1, blr_bg1_stale_before(a, c, r));
            ++handed;
        }
    }
    return handed;
}

/* ------------------------------------------------------------ conversion */

/* 565 (0x0040FCC0): lut[(c>>11)+b] + lut[((c>>5)&0x3F)+b+32] + lut[(c&0x1F)+b+96]
 * 555 (0x0040FBDB): lut[(c>>10)+b] + lut[((c>>5)&0x1F)+b+32] + lut[(c&0x1F)+b+64]
 * with b = light << 7, summed in 16 bits.
 *
 * One loop body, inlined twice with the format's constants: selecting them
 * at run time inside the loop (variable shifts, three more live registers on
 * x86) cost ~19% at 2560x1440 (bench/bench.c).
 *
 * `lit` (a constant at each call, like the format's) selects the light: 0 is
 * the unlit loop of 0x004104D0 (LightEffects off), the same body with b = 0
 * and the light map never read. The constant folds away, so the lit paths
 * compile as before. */
BLR_FORCEINLINE void conv_rows_fmt(const BlrConvArgs* a, uint32_t row0, uint32_t row1,
                                   const int lit, const uint32_t shift,
                                   const uint32_t gmask, const uint32_t boff)
{
    const uint16_t* lut = a->lut;
    uint32_t r, x;

    if (row1 > a->rows)
        row1 = a->rows;
    for (r = row0; r < row1; ++r) {
        const uint32_t* s = a->src + (size_t)r * a->width;
        const uint8_t* l = lit ? a->light + (size_t)r * a->width : NULL;
        uint8_t* d = a->dst + (size_t)r * a->pitch;
        /* pairs, as the original: pixel x in the low word, x + 1 in the
         * high word of one dword store */
        for (x = 0; x + 2 <= a->width; x += 2) {
            uint32_t c0 = s[x] & 0xFFFF, b0 = lit ? (uint32_t)l[x] << 7 : 0;
            uint32_t c1 = s[x + 1] & 0xFFFF, b1 = lit ? (uint32_t)l[x + 1] << 7 : 0;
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
        conv_rows_fmt(a, row0, row1, 1, 10, 0x1F, 64);
    else
        conv_rows_fmt(a, row0, row1, 1, 11, 0x3F, 96);
}

/* The unlit form, 0x004104D0's loops (555 0x00410542.., 565 0x004105E3..):
 * index c >> 10 keeps bit 15 in 555 (0..63), as the lit loop's. */
void blr_convu_rows(const BlrConvArgs* a, uint32_t row0, uint32_t row1)
{
    if (a->is555)
        conv_rows_fmt(a, row0, row1, 0, 10, 0x1F, 64);
    else
        conv_rows_fmt(a, row0, row1, 0, 11, 0x3F, 96);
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
 * adds of the original are uint16_t casts here. `lit` as conv_rows_fmt's: 0
 * is the unlit zoom-0 loop inline in 0x0040F820 (555 0x0040F901.., 565
 * 0x0040FA05..), light 0 for P and Q and the light map never read. */
BLR_FORCEINLINE void conv0_rows_fmt(const BlrConv0Args* a, uint32_t row0, uint32_t row1,
                                    const int lit, const int fmt565,
                                    const uint32_t shift, const uint32_t gmask,
                                    const uint32_t boff)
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
        const uint8_t* const l = lit ? a->light + (size_t)r * stride : NULL;
        uint8_t* const d0 = a->dst + 2 * (size_t)r * a->pitch;
        uint8_t* const d1 = d0 + a->pitch;
        uint32_t pair = 0;
        for (i = 0; i < halfw; ++i) {
            uint32_t p = s[i] & 0xFFFF;
            uint32_t q = s[(ptrdiff_t)i - 1] & 0xFFFF;     /* i = 0, r = 0: src[-1] */
            /* written so that the lit form compiles to exactly its former
             * code (checked on the x86 listing; `lit ? x << 7 : 0` moved
             * its 555 loop's register allocation) */
            Lit lp = conv0_lit(lut, p, (uint32_t)(lit ? l[i + 1] : 0) << 7, shift,
                               gmask, boff);
            Lit lq = conv0_lit(lut, q, (uint32_t)(lit ? l[i] : 0) << 7, shift, gmask,
                               boff);
            pair = conv0_pair(lp, lq, fmt565);
            memcpy(d0 + 4 * (size_t)i, &pair, 4);
            memcpy(d1 + 4 * (size_t)i, &pair, 4);
        }
        if (lit && fmt565) {        /* 0x004100DC: mov [edi-2], bx -- bx is lo */
            uint16_t last = (uint16_t)pair;
            memcpy(d0 + 4 * (size_t)halfw - 2, &last, 2);
        }   /* lit 555 (0x0040FF9C) and both unlit loops (0x0040F9DF, 0x0040FAEB):
             * shr ebx,16 first, so bx = hi, the word already there: no store */
    }
}

void blr_conv0_rows(const BlrConv0Args* a, uint32_t row0, uint32_t row1)
{
    if (a->is555)
        conv0_rows_fmt(a, row0, row1, 1, 0, 10, 0x1F, 64);
    else
        conv0_rows_fmt(a, row0, row1, 1, 1, 11, 0x3F, 96);
}

void blr_conv0u_rows(const BlrConv0Args* a, uint32_t row0, uint32_t row1)
{
    if (a->is555)
        conv0_rows_fmt(a, row0, row1, 0, 0, 10, 0x1F, 64);
    else
        conv0_rows_fmt(a, row0, row1, 0, 1, 11, 0x3F, 96);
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

void blr_convu_band(const void* args, uint32_t row0, uint32_t row1)
{
    blr_convu_rows((const BlrConvArgs*)args, row0, row1);
}

void blr_conv0u_band(const void* args, uint32_t row0, uint32_t row1)
{
    blr_conv0u_rows((const BlrConv0Args*)args, row0, row1);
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

#ifndef BLR_STAMP_SIMD
#define BLR_STAMP_SIMD 1        /* 0: the scalar runs only (an A/B build) */
#endif

/* n contiguous light-map bytes p[i] from the run bytes s[i]. SSE2: 16 (then
 * 8) at a time, p = max_epu8(p, subs_epu8(v, 0x18)): stamp_put's rule (see
 * z2_run_even below for why the stored-back bytes are safe); the tail is
 * stamp_put's compare. Loads stay inside the run's n bytes. */
BLR_FORCEINLINE void z01_run_put(uint8_t* p, const uint8_t* s, int32_t n)
{
    int32_t i = 0;
#if BLR_STAMP_SIMD
    const __m128i k = _mm_set1_epi8(0x18);
    for (; i + 16 <= n; i += 16) {
        __m128i v = _mm_loadu_si128((const __m128i*)(s + i));
        __m128i old = _mm_loadu_si128((const __m128i*)(p + i));
        _mm_storeu_si128((__m128i*)(p + i), _mm_max_epu8(old, _mm_subs_epu8(v, k)));
    }
    if (i + 8 <= n) {
        __m128i v = _mm_loadl_epi64((const __m128i*)(s + i));
        __m128i old = _mm_loadl_epi64((const __m128i*)(p + i));
        _mm_storel_epi64((__m128i*)(p + i), _mm_max_epu8(old, _mm_subs_epu8(v, k)));
        i += 8;
    }
#endif
    for (; i < n; ++i) {
        uint8_t v = s[i];
        if ((int32_t)v - 0x18 > (int32_t)p[i])
            p[i] = (uint8_t)(v - 0x18);
    }
}

/* A run of n pixels written at d, d + 1, ...: through z01_run_put when every
 * write falls inside the window (or any run, unwindowed) and the offsets do
 * not cross the signed top (0x7FFFFFFF -> 0x80000000 is not contiguous);
 * else pixel by pixel with refusal, as before. */
BLR_FORCEINLINE void z01_run(StampOut* o, uint32_t d, const uint8_t* s, int32_t n)
{
    int32_t so = (int32_t)d, i;
    if (n <= 0)
        return;
    if (so <= 0x7FFFFFFF - (n - 1)
        && (!o->windowed || (so >= o->lo && (int64_t)so + n <= o->hi))) {
        z01_run_put(o->lm + (intptr_t)so, s, n);
        return;
    }
    for (i = 0; i < n; ++i)
        stamp_put(o, d + (uint32_t)i, s[i]);
}

/* An undrawn zoom 0/1 row of P1 / P3 (above the window): only the tokens,
 * ending where z01_p1 / z01_p3 with draw == 0 end (c <= 0 moves the column
 * by -c as a signed byte: -128 skips 128, 0 nothing), without their pointer
 * arithmetic. */
static const uint8_t* z01_row_skip(const uint8_t* s, int32_t w)
{
    int32_t col = 0;
    while (col < w) {
        int32_t c = (int8_t)*s++;
        if (c > 0) {
            s += c;
            col += c;
        } else {
            col -= c;
        }
    }
    return s;
}

/* P1, 0x0040717B: no clip. A run writes every pixel; c <= 0 skips -c
 * (0x004071BB: movsx, so -128 skips 128). */
static const uint8_t* z01_p1(const BlrStampArgs* a, const uint8_t* s, uint32_t d,
                             StampOut* o, int draw)
{
    int32_t col = 0;
    while (col < a->w) {
        int32_t c = (int8_t)*s++;
        if (c > 0) {
            if (draw)
                z01_run(o, d, s, c);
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
                int32_t n = m <= 0 ? 0 : (m >= c ? c : (int32_t)m);
                z01_run(o, d, s, n);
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
                int32_t n = c - (int32_t)k;
                if (m < n)
                    n = m <= 0 ? 0 : (int32_t)m;
                z01_run(o, d, s + (int32_t)k, n);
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

/* (BLR_STAMP_SIMD: above, with the zoom 0/1 runs.) cnt light-map bytes p[j]
 * from the run bytes s[2j], `avail` of them
 * readable (loads never leave the run). SSE2: the even bytes, deinterleaved
 * 16 (then 8) at a time, and p = max_epu8(p, subs_epu8(v, 0x18)). That is
 * stamp_put's rule: for v <= 0x18 the original stores nothing and this
 * stores p's own byte back (the caller owns these bytes: a band's rows, or
 * the one thread); else v - 0x18 is 1..0xE7 and the signed compare of two
 * non-negative ints is the unsigned max. The tail is stamp_put's compare. */
BLR_FORCEINLINE void z2_run_even(uint8_t* p, const uint8_t* s, int32_t cnt,
                                 int32_t avail)
{
    int32_t j = 0;
#if BLR_STAMP_SIMD
    const __m128i k = _mm_set1_epi8(0x18), lo = _mm_set1_epi16(0x00FF);
    for (; j + 16 <= cnt && 2 * j + 32 <= avail; j += 16) {
        __m128i a = _mm_loadu_si128((const __m128i*)(s + 2 * j));
        __m128i b = _mm_loadu_si128((const __m128i*)(s + 2 * j + 16));
        __m128i v = _mm_packus_epi16(_mm_and_si128(a, lo), _mm_and_si128(b, lo));
        __m128i old = _mm_loadu_si128((const __m128i*)(p + j));
        _mm_storeu_si128((__m128i*)(p + j), _mm_max_epu8(old, _mm_subs_epu8(v, k)));
    }
    if (j + 8 <= cnt && 2 * j + 16 <= avail) {
        __m128i a = _mm_loadu_si128((const __m128i*)(s + 2 * j));
        __m128i v = _mm_packus_epi16(_mm_and_si128(a, lo), _mm_setzero_si128());
        __m128i old = _mm_loadl_epi64((const __m128i*)(p + j));
        _mm_storel_epi64((__m128i*)(p + j), _mm_max_epu8(old, _mm_subs_epu8(v, k)));
        j += 8;
    }
#else
    (void)avail;
#endif
    for (; j < cnt; ++j) {
        uint8_t v = s[2 * j];
        if ((int32_t)v - 0x18 > (int32_t)p[j])
            p[j] = (uint8_t)(v - 0x18);
    }
}

/* Pixels [i0, m) of a run at column `col`, every even x + i: written. A run
 * whose writes all fall inside the window (or any run, unwindowed) and do
 * not cross the signed offset's top (0x7FFFFFFF -> 0x80000000 is not
 * contiguous) goes through z2_run_even; any other pixel by pixel, refusing
 * what falls outside. m never exceeds the run's length, so reading s up to
 * s[m - 1] stays inside the run. */
BLR_FORCEINLINE uint32_t z2_run(const BlrStampArgs* a, const uint8_t* s, int32_t col,
                                int32_t i0, int32_t m, uint32_t d, StampOut* o)
{
    uint32_t x = (uint32_t)a->x + (uint32_t)col;
    int32_t i = i0 + (int32_t)((x + (uint32_t)i0) & 1);
    int32_t cnt, so;
    if (i >= m)
        return d;
    cnt = (m - i + 1) >> 1;                     /* >= 1 */
    so = (int32_t)d;
    if (so <= 0x7FFFFFFF - (cnt - 1)
        && (!o->windowed || (so >= o->lo && (int64_t)so + cnt <= o->hi))) {
        z2_run_even(o->lm + (intptr_t)so, s + i, cnt, m - i);
        return d + (uint32_t)cnt;
    }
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

/* An undrawn zoom-2 row of P1 / P3 (an odd screen row, or a row above the
 * window): only the tokens, ending where z2_p1 / z2_p3 with draw == 0 end
 * (a skip of -128 moves nothing, as z2_skip; 0 moves nothing), without
 * their pointer arithmetic. Half of every zoom-2 stamp's rows come here. */
static const uint8_t* z2_row_skip(const uint8_t* s, int32_t w)
{
    int32_t col = 0;
    while (col < w) {
        int32_t c = (int8_t)*s++;
        if (c > 0) {
            s += c;
            col += c;
        } else if (c != -128) {
            col -= c;
        }
    }
    return s;
}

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
        if (kind == BLR_STAMP_Z2 && path != 2)  /* direct calls: inlined, draw constant */
            s = !draw ? z2_row_skip(s, a->w)
                      : path == 1 ? z2_p1(a, s, d, &o, 1) : z2_p3(a, s, d, &o, 1);
        else if (kind != BLR_STAMP_Z2 && path != 2)
            s = !draw ? z01_row_skip(s, a->w)
                      : path == 1 ? z01_p1(a, s, d, &o, 1) : z01_p3(a, s, d, &o, 1);
        else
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

/* ------------------------------------------------ the zoom-2 sprite blitter
 * 0x00405B20, from the spike's port (modding/render_ab/sprite_spike/port.c,
 * byte-identical to the original on 7,500 random calls), its structure kept:
 * P1 steps two columns at a time, the undrawn rows are skipped a token at a
 * time. Offsets from wb are uint32_t BYTES, as the original's `imul` / `lea`
 * arithmetic is, and are only then added to wb as a signed 32-bit offset
 * (see the top of this file). */

BLR_FORCEINLINE uint32_t* spr2_at(uint32_t* wb, uint32_t off)
{
    return (uint32_t*)((uint8_t*)wb + (intptr_t)(int32_t)off);
}

/* One drawn pixel: 0x00405C48 (P1), repeated in P2 and P3. `cmp / ja`: the
 * old depth, unsigned, above the sprite's skips it (a tie draws). k is the
 * row counter after its step: while k <= 0 an opaque pixel writes the
 * sprite's depth; every other write keeps the old high word. */
BLR_FORCEINLINE void spr2_px(uint32_t* p, uint8_t b, const uint16_t* pal,
                             uint32_t depth, int32_t k, uint32_t m1q, uint32_t m2h)
{
    const uint32_t old = *p;
    uint32_t hi = old & 0xFFFF0000u, c, o, lo;
    if (hi > depth)
        return;
    c = pal[b & 0x3F];
    o = old & 0xFFFF;
    switch (b & 0xC0) {
    case 0x00:
        lo = c;
        if (k <= 0)
            hi = depth;
        break;
    case 0x40:                  /* about 3/4 c + 1/4 old */
        lo = ((((c >> 1) & m2h) + ((c >> 2) & m1q)) & 0xFFFF) + ((o >> 2) & m1q);
        break;
    case 0x80:                  /* 1/2 + 1/2 */
        lo = ((c >> 1) & m2h) + ((o >> 1) & m2h);
        break;
    default:                    /* 0xC0: about 1/4 c + 3/4 old */
        lo = ((((o >> 1) & m2h) + ((o >> 2) & m1q)) & 0xFFFF) + ((c >> 2) & m1q);
        break;
    }
    *p = hi + lo;
}

/* Before each shape row, drawn or not, clipped or not (0x00405BC3..0x00405BDE):
 * -8 in the high word while the old k is negative, +16 after; mod 2^32. */
#define SPR2_STEP()                                                          \
    do {                                                                     \
        const int32_t kold_ = k;                                             \
        k = (int32_t)((uint32_t)k + 1u);                                     \
        depth += kold_ < 0 ? 0xFFF80000u : 0x00100000u;                      \
    } while (0)

/* One row's tokens, consumed without drawing: c >= 0 skips c columns and c
 * bytes, c < 0 skips -c columns (-128: 128). */
BLR_FORCEINLINE const int8_t* spr2_skip_row(const int8_t* s, int32_t w)
{
    int32_t col = 0;
    while (col < w) {
        const int32_t t = *s++;
        if (t >= 0) {
            col += t;
            s += t;
        } else {
            col -= t;
        }
    }
    return s;
}

uint32_t blr_sprite2_draw(const BlrSpriteArgs* a, uint16_t m1, uint16_t m2)
{
    const uint32_t m1q = (uint32_t)m1 >> 2, m2h = (uint32_t)m2 >> 1;
    const int8_t* rle = a->rle;
    const uint16_t* const pal = a->pal;
    uint32_t* const wb = a->wb;
    const int32_t w = a->w, h = a->h, col0 = a->col0, col1 = a->col1;
    const uint32_t stride4 = (uint32_t)a->stride * 4u;
    /* 0x00405B32..0x00405B57: wb + 4 * (trunc(y/2) * stride + trunc(x/2)) */
    const uint32_t off0 = ((uint32_t)(a->y / 2) * (uint32_t)a->stride
                           + (uint32_t)(a->x / 2)) * 4u;
    /* 0x00405B24..0x00405B72 */
    uint32_t depth = (((a->depth + ((a->y & 1) ? 8u : 0u)) & 0xFFFF)
                      + (uint32_t)a->k0 * 0xFFF8u) << 16;
    int32_t k = a->k0, r, rows;

    if (col0 <= 0 && a->row0 <= 0 && col1 >= w && a->row1 >= h) {
        /* P1, 0x00405BA9: the even rows; odd columns, to dword col / 2 */
        for (r = 0; r < h; ++r) {
            SPR2_STEP();
            if (r & 1) {
                rle = spr2_skip_row(rle, w);
            } else {
                const uint32_t row = off0 + (uint32_t)(r / 2) * stride4;
                int32_t col = 0;
                while (col < w) {
                    const int32_t t = *rle++;
                    if (t > 0) {
                        int32_t c;
                        for (c = col | 1; c < col + t; c += 2)
                            spr2_px(spr2_at(wb, row + (uint32_t)(c / 2) * 4u),
                                    (uint8_t)rle[c - col], pal, depth, k, m1q, m2h);
                        rle += t;
                        col += t;
                    } else if (t < 0) {
                        col -= t;
                    }
                }
            }
        }
        return h > 0 ? (uint32_t)h : (uint32_t)a->k0;
    }

    /* P2 (0x00405F61) / P3 (0x004063A0): skip row0 rows, then the odd rows
     * of the rest */
    for (r = 0; r < a->row0; ++r) {
        SPR2_STEP();
        if (w > 0)
            rle = spr2_skip_row(rle, w);
    }
    rows = (int32_t)((uint32_t)a->row1 - (uint32_t)a->row0);
    for (r = 0; r < rows; ++r) {
        const int drawn = r & 1;
        uint32_t d = off0 + (uint32_t)(r / 2) * stride4;
        int32_t col = 0;
        SPR2_STEP();
        if (w <= 0)
            continue;
        if (!drawn && col0 <= 0) {
            rle = spr2_skip_row(rle, w);        /* P3's undrawn row */
            continue;
        }
        if (col0 > 0) {
            /* P2: the col0 leading pixels are consumed without moving the
             * pointer or toggling the parity, in undrawn rows too; col1 is
             * not read */
            int32_t clip = col0;
            while (col < w) {
                const int8_t t = *rle++;
                int par = col & 1;
                if (t < 0) {
                    /* `neg`: -128 stays 0x80; after the clip, the rest is a
                     * signed byte, so -128 moves column and pointer back */
                    uint8_t n = (uint8_t)(-t);
                    int8_t rem;
                    while (clip && n) {
                        --clip;
                        ++col;
                        --n;
                    }
                    rem = (int8_t)n;
                    d += (uint32_t)(rem / 2) * 4u;     /* trunc, whatever the parity */
                    col += rem;
                } else if (t > 0) {
                    int32_t i;
                    col += t;
                    for (i = 0; i < t; ++i) {
                        if (clip) {
                            --clip;
                        } else if (!drawn) {
                            /* the parity only moves in drawn rows */
                        } else if (!par) {
                            par = 1;
                        } else {
                            spr2_px(spr2_at(wb, d), (uint8_t)rle[i], pal, depth, k, m1q, m2h);
                            d += 4u;
                            par = 0;
                        }
                    }
                    rle += t;
                }
            }
        } else {
            /* P3: nothing at col >= col1; a skip moves the pointer only when
             * it starts left of col1 */
            while (col < w) {
                const int8_t t = *rle++;
                int par = col & 1;
                if (t < 0) {
                    if (col < col1)
                        d += (uint32_t)(-(t / 2)) * 4u;
                    col -= t;
                } else if (t > 0) {
                    int32_t i;
                    for (i = 0; i < t; ++i, ++col) {
                        if (col >= col1)
                            continue;
                        if (!par) {
                            par = 1;
                        } else {
                            spr2_px(spr2_at(wb, d), (uint8_t)rle[i], pal, depth, k, m1q, m2h);
                            d += 4u;
                            par = 0;
                        }
                    }
                    rle += t;
                }
            }
        }
    }
    return 0;
}

/* ------------------------------------------ the zoom 0/1 sprite blitters
 * 0x00403F60 and 0x00402880, from the spike's ports (modding/render_ab/
 * sprite01_spike/port01.c, byte-identical to the original bytes run natively
 * on 17,981 calls per routine and colour format), their structure kept: no
 * branchless variant (it lost in every case but random per-pixel depths).
 * Each row starts at a uint32_t byte offset from wb (spr2_at), as the
 * original's `imul` / `lea`; inside a row the pointer moves with the column.
 * The depth step is SPR2_STEP and a skipped row spr2_skip_row: the same as
 * at zoom 2 (section 9.2). */

/* 0x00403F60's pixel (P1 0x00404048, P2 0x004042E7, P3 0x0040458B): `cmp /
 * ja`, a tie draws; an opaque pixel writes the sprite depth, the blends keep
 * the old one. */
BLR_FORCEINLINE void spr01_px(uint32_t* p, uint8_t b, const uint16_t* pal,
                              uint32_t depth, uint32_t m1q, uint32_t m2h)
{
    const uint32_t old = *p;
    const uint32_t hi = old & 0xFFFF0000u;
    uint32_t c, o;
    if (hi > depth)
        return;
    c = pal[b & 0x3F];
    o = old & 0xFFFF;
    switch (b >> 6) {
    case 0:
        *p = depth + c;
        break;
    case 1:                     /* about 3/4 c + 1/4 old */
        *p = hi + ((((c >> 1) & m2h) + ((c >> 2) & m1q)) & 0xFFFF) + ((o >> 2) & m1q);
        break;
    case 2:                     /* 1/2 + 1/2 */
        *p = hi + ((c >> 1) & m2h) + ((o >> 1) & m2h);
        break;
    default:                    /* about 1/4 c + 3/4 old */
        *p = hi + ((((o >> 1) & m2h) + ((o >> 2) & m1q)) & 0xFFFF) + ((c >> 2) & m1q);
        break;
    }
}

/* 0x00402880's colour: every mode cut to 16 bits (the junk in the
 * temporaries' high words goes with it); the sprite depth goes on top. */
BLR_FORCEINLINE uint32_t spr01k_lo(uint8_t b, const uint16_t* pal, uint32_t old,
                                   uint32_t m1q, uint32_t m2h)
{
    const uint32_t c = pal[b & 0x3F], o = old & 0xFFFF;
    switch (b >> 6) {
    case 0:
        return c;
    case 1:
        return (((c >> 1) & m2h) + ((c >> 2) & m1q) + ((o >> 2) & m1q)) & 0xFFFF;
    case 2:
        return (((c >> 1) & m2h) + ((o >> 1) & m2h)) & 0xFFFF;
    default:
        return (((o >> 1) & m2h) + ((c >> 2) & m1q) + ((o >> 2) & m1q)) & 0xFFFF;
    }
}

/* A middle pixel of 0x00402880's P1 (0x00402AC7), and every pixel of its P2
 * and P3: nothing when it fails. */
BLR_FORCEINLINE void spr01k_px(uint32_t* p, uint8_t b, const uint16_t* pal,
                               uint32_t depth, uint32_t m1q, uint32_t m2h)
{
    const uint32_t old = *p;
    if ((old & 0xFFFF0000u) > depth)
        return;
    *p = depth + spr01k_lo(b, pal, old, m1q, m2h);
}

/* A run's first (0x00402968) or last (0x00402BBF) pixel in 0x00402880's P1:
 * the keyline (its low word, depth 0) when it fails. */
BLR_FORCEINLINE void spr01k_edge(uint32_t* p, uint8_t b, const uint16_t* pal,
                                 uint32_t depth, uint32_t m1q, uint32_t m2h,
                                 uint32_t key)
{
    const uint32_t old = *p;
    if ((old & 0xFFFF0000u) > depth)
        *p = key;
    else
        *p = depth + spr01k_lo(b, pal, old, m1q, m2h);
}

/* P2's skip token (both routines): the left clip eats its columns first
 * without moving the pointer; `neg al` leaves -128 as 0x80, and the rest
 * moves column and pointer as a SIGNED byte, so with no clip left -128 goes
 * back 128. */
#define SPR01_P2_SKIP(t)                                                     \
    do {                                                                     \
        uint8_t n_ = (uint8_t)(-(t));                                        \
        while (clip && n_) {                                                 \
            --clip;                                                          \
            ++col;                                                           \
            --n_;                                                            \
        }                                                                    \
        col += (int8_t)n_;                                                   \
        dst += (int8_t)n_;                                                   \
    } while (0)

/* 0x00403F60: setup 0x00403F60..0x00403FDB, wb + 4 * (y * stride + x) and
 * ((depth & 0xFFFF) + k0 * 0xFFF8) << 16. */
uint32_t blr_sprite01_draw(const BlrSpriteArgs* a, uint16_t m1, uint16_t m2)
{
    const uint32_t m1q = (uint32_t)m1 >> 2, m2h = (uint32_t)m2 >> 1;
    const int8_t* rle = a->rle;
    const uint16_t* const pal = a->pal;
    uint32_t* const wb = a->wb;
    const int32_t w = a->w, h = a->h, col1 = a->col1;
    const uint32_t stride4 = (uint32_t)a->stride * 4u;
    const uint32_t off0 = ((uint32_t)a->y * (uint32_t)a->stride + (uint32_t)a->x) * 4u;
    uint32_t depth = ((a->depth & 0xFFFF) + (uint32_t)a->k0 * 0xFFF8u) << 16;
    int32_t k = a->k0, r, rows;

    if (a->col0 <= 0 && a->row0 <= 0 && col1 >= w && a->row1 >= h) {
        /* P1, 0x00403FDC: every row, every column */
        if (h <= 0)
            return (uint32_t)h;
        for (r = 0; r < h; ++r) {
            uint32_t* dst = spr2_at(wb, off0 + (uint32_t)r * stride4);
            int32_t col = 0;
            SPR2_STEP();
            while (col < w) {
                const int32_t t = *rle++;
                if (t > 0) {
                    int32_t i;
                    for (i = 0; i < t; ++i)
                        spr01_px(dst + i, (uint8_t)rle[i], pal, depth, m1q, m2h);
                    dst += t;
                    rle += t;
                    col += t;
                } else {                        /* 0: nothing; -128: 128 forward */
                    dst -= t;
                    col -= t;
                }
            }
        }
        return 0;
    }

    /* P2 (0x004041EF) / P3 (0x004044A7): the top clip's rows, then the rest */
    for (r = 0; r < a->row0; ++r) {
        SPR2_STEP();
        if (w > 0)
            rle = spr2_skip_row(rle, w);
    }
    rows = (int32_t)((uint32_t)a->row1 - (uint32_t)a->row0);
    if (rows <= 0)
        return (uint32_t)rows;
    if (a->col0 > 0) {
        /* P2: the left clip; nothing drawn at col >= col1 */
        for (r = 0; r < rows; ++r) {
            uint32_t* dst = spr2_at(wb, off0 + (uint32_t)r * stride4);
            int32_t col = 0, clip = a->col0;
            SPR2_STEP();
            while (col < w) {
                const int8_t t = *rle++;
                if (t > 0) {
                    int32_t i;
                    for (i = 0; i < t; ++i, ++col) {
                        if (clip) {
                            --clip;
                        } else if (col < col1) {
                            spr01_px(dst, (uint8_t)rle[i], pal, depth, m1q, m2h);
                            ++dst;
                        }
                    }
                    rle += t;
                } else if (t < 0) {
                    SPR01_P2_SKIP(t);
                }
            }
        }
        return 0;
    }
    /* P3: top / right / bottom clips */
    for (r = 0; r < rows; ++r) {
        uint32_t* dst = spr2_at(wb, off0 + (uint32_t)r * stride4);
        int32_t col = 0;
        SPR2_STEP();
        while (col < w) {
            const int8_t t = *rle++;
            if (t > 0) {
                int32_t i, n = t;
                if (col + n > col1)
                    n = col1 > col ? col1 - col : 0;
                for (i = 0; i < n; ++i)
                    spr01_px(dst + i, (uint8_t)rle[i], pal, depth, m1q, m2h);
                dst += n;
                rle += t;
                col += t;
            } else if (t < 0) {
                const int32_t sk = -(int32_t)t;         /* -128: 128 */
                if (col < col1)
                    dst += sk;
                col += sk;
            }
        }
    }
    return 0;
}

/* 0x00402880: 0x00403F60's setup and paths; every drawn pixel writes the
 * sprite depth, P1 draws the keylines, P2 ignores col1. */
uint32_t blr_sprite01k_draw(const BlrSpriteArgs* a, uint16_t m1, uint16_t m2,
                            uint32_t keyline)
{
    const uint32_t m1q = (uint32_t)m1 >> 2, m2h = (uint32_t)m2 >> 1;
    const uint32_t key = keyline & 0xFFFF;
    const int8_t* rle = a->rle;
    const uint16_t* const pal = a->pal;
    uint32_t* const wb = a->wb;
    const int32_t w = a->w, h = a->h, col1 = a->col1;
    const uint32_t stride4 = (uint32_t)a->stride * 4u;
    const uint32_t off0 = ((uint32_t)a->y * (uint32_t)a->stride + (uint32_t)a->x) * 4u;
    uint32_t depth = ((a->depth & 0xFFFF) + (uint32_t)a->k0 * 0xFFF8u) << 16;
    int32_t k = a->k0, r, rows;

    if (a->col0 <= 0 && a->row0 <= 0 && col1 >= w && a->row1 >= h) {
        /* P1, 0x004028FD, with the keylines */
        if (h <= 0)
            return (uint32_t)h;
        for (r = 0; r < h; ++r) {
            uint32_t* dst = spr2_at(wb, off0 + (uint32_t)r * stride4);
            int32_t col = 0;
            SPR2_STEP();
            while (col < w) {
                const int32_t t = *rle++;
                if (t < 0) {                    /* `jl`: -128 is 128 forward */
                    dst -= t;
                    col -= t;
                } else {
                    /* the first pixel; for t == 0 the next byte, one pixel */
                    spr01k_edge(dst, (uint8_t)rle[0], pal, depth, m1q, m2h, key);
                    if (t >= 2) {
                        int32_t i;
                        for (i = 1; i < t - 1; ++i)
                            spr01k_px(dst + i, (uint8_t)rle[i], pal, depth, m1q, m2h);
                        spr01k_edge(dst + t - 1, (uint8_t)rle[t - 1], pal, depth, m1q,
                                    m2h, key);
                        dst += t;
                        rle += t;
                        col += t;
                    } else {
                        ++dst;
                        ++rle;
                        ++col;
                    }
                }
            }
        }
        return 0;
    }

    /* P2 (0x00402CF6) / P3 (0x00402F20): no keylines */
    for (r = 0; r < a->row0; ++r) {
        SPR2_STEP();
        if (w > 0)
            rle = spr2_skip_row(rle, w);
    }
    rows = (int32_t)((uint32_t)a->row1 - (uint32_t)a->row0);
    if (rows <= 0)
        return (uint32_t)rows;
    if (a->col0 > 0) {
        /* P2: the left clip; col1 is not read */
        for (r = 0; r < rows; ++r) {
            uint32_t* dst = spr2_at(wb, off0 + (uint32_t)r * stride4);
            int32_t col = 0, clip = a->col0;
            SPR2_STEP();
            while (col < w) {
                const int8_t t = *rle++;
                if (t > 0) {
                    int32_t i = 0;
                    col += t;
                    for (; clip && i < t; ++i)
                        --clip;
                    for (; i < t; ++i, ++dst)
                        spr01k_px(dst, (uint8_t)rle[i], pal, depth, m1q, m2h);
                    rle += t;
                } else if (t < 0) {
                    SPR01_P2_SKIP(t);
                }
            }
        }
        return 0;
    }
    /* P3 */
    for (r = 0; r < rows; ++r) {
        uint32_t* dst = spr2_at(wb, off0 + (uint32_t)r * stride4);
        int32_t col = 0;
        SPR2_STEP();
        while (col < w) {
            const int8_t t = *rle++;
            if (t > 0) {
                int32_t i, n = t;
                if (col + n > col1)
                    n = col1 > col ? col1 - col : 0;
                for (i = 0; i < n; ++i)
                    spr01k_px(dst + i, (uint8_t)rle[i], pal, depth, m1q, m2h);
                dst += n;
                rle += t;
                col += t;
            } else if (t < 0) {
                const int32_t sk = -(int32_t)t;
                if (col < col1)
                    dst += sk;
                col += sk;
            }
        }
    }
    return 0;
}
