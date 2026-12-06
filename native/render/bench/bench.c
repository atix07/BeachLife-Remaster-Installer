/* The fast-render benchmark: the shipped kernels (kernels.c) and worker pool
 * (pool.c) timed on generated full-screen buffers, single-threaded and split
 * across 2..8 threads. Not game code; it does not touch the game.
 *
 * Build (32-bit, like BeachLifeRender.dll) and run, from installer/:
 *     python tools/build_render_dll.py --bench OUT_DIR
 *     OUT_DIR/bench.exe [width height]        (default 2560 1440)
 *
 * Every multi-threaded result is compared with the single-threaded one; a
 * '!' after a time marks a difference. It also times the conversion's two
 * colour formats against copies specialised to one format each, to see
 * whether blr_conv_rows's 555 / 565 selection costs time.
 *
 * docs/reference/render.md, "Benchmark".
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "kernels.h"
#include "pool.h"

#define REPS 60

/* ------------------------------------------- the conversion, specialised */
/* blr_conv_rows with the colour format fixed at compile time: the
 * comparison for the 555 / 565 selection. */
static __forceinline void conv_fixed(const BlrConvArgs* a, uint32_t row0, uint32_t row1,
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

static void conv565_band(const void* args, uint32_t row0, uint32_t row1)
{
    conv_fixed((const BlrConvArgs*)args, row0, row1, 11, 0x3F, 96);
}

static void conv555_band(const void* args, uint32_t row0, uint32_t row1)
{
    conv_fixed((const BlrConvArgs*)args, row0, row1, 10, 0x1F, 64);
}

/* ------------------------------------------------------------------ timing */
static double now_ms(void)
{
    static LARGE_INTEGER f;
    LARGE_INTEGER t;
    if (!f.QuadPart)
        QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t);
    return (double)t.QuadPart * 1000.0 / (double)f.QuadPart;
}

static int cmpd(const void* a, const void* b)
{
    double x = *(const double*)a, y = *(const double*)b;
    return x < y ? -1 : x > y;
}

/* The median of `reps` calls, after 3 to warm up. */
static double time_it(BlrBandFn fn, const void* ctx, uint32_t rows, uint32_t nt, int reps)
{
    double t[400];
    int i;
    for (i = 0; i < 3; ++i)
        blr_pool_run(fn, ctx, rows, nt);
    for (i = 0; i < reps; ++i) {
        double a = now_ms();
        blr_pool_run(fn, ctx, rows, nt);
        t[i] = now_ms() - a;
    }
    qsort(t, reps, sizeof t[0], cmpd);
    return t[reps / 2];
}

static uint32_t g_rng = 12345;

static uint32_t rnd(void)
{
    g_rng ^= g_rng << 13;
    g_rng ^= g_rng >> 17;
    g_rng ^= g_rng << 5;
    return g_rng;
}

typedef struct {
    const char* name;
    BlrBandFn fn;
    const void* ctx;
    uint32_t rows;
    void* out;
    size_t outn;
} Case;

static const uint32_t COUNTS[] = { 1, 2, 3, 4, 6, 8 };
#define NCOUNTS (sizeof COUNTS / sizeof COUNTS[0])

static void row_of(const Case* k, uint32_t maxthreads)
{
    void* ref = malloc(k->outn);
    size_t c;
    memset(k->out, 0xAB, k->outn);
    blr_pool_run(k->fn, k->ctx, k->rows, 1);
    memcpy(ref, k->out, k->outn);
    printf("%-30s", k->name);
    for (c = 0; c < NCOUNTS; ++c) {
        double ms;
        int same;
        if (COUNTS[c] > maxthreads) {
            printf("      -  ");
            continue;
        }
        memset(k->out, 0xAB, k->outn);
        ms = time_it(k->fn, k->ctx, k->rows, COUNTS[c], REPS);
        same = memcmp(ref, k->out, k->outn) == 0;
        printf("  %6.2f%s", ms, same ? " " : "!");
    }
    printf("\n");
    free(ref);
}

int main(int argc, char** argv)
{
    uint32_t W = argc > 2 ? (uint32_t)atoi(argv[1]) : 2560;
    uint32_t H = argc > 2 ? (uint32_t)atoi(argv[2]) : 1440;
    uint32_t SW = 2 * W, SH = 2 * H, workers, maxthreads;
    SYSTEM_INFO si;
    uint8_t mode = 0;
    size_t i, c;
    uint32_t *src, *dst, *work;
    uint8_t *table, *light, *out, *out2;
    uint16_t* lut;
    BlrColours colours = { 0xF7DE, 0xE79C, 0x12345678, 0x0841, 0x1082 };
    BlrBgArgs bgT, bgP;
    BlrBgJob jobT, jobP;
    BlrConvArgs cv565, cv555;
    Case cases[4];

    GetSystemInfo(&si);
    workers = si.dwNumberOfProcessors - 1;
    if (workers > 7)
        workers = 7;                                /* 8 threads, the DLL's cap */
    if (!blr_pool_start(workers)) {
        fprintf(stderr, "the pool did not start\n");
        return 1;
    }
    maxthreads = blr_pool_workers() + 1;
    printf("screen %ux%u, %lu logical processors, %u pool workers\n\n", W, H,
           si.dwNumberOfProcessors, blr_pool_workers());

    /* background copy: the source is the 2x image, the output the screen */
    src = malloc((size_t)SW * SH * 4);
    table = malloc((size_t)SW * SH);
    dst = malloc((size_t)W * H * 4);
    for (i = 0; i < (size_t)SW * SH; ++i) {
        src[i] = (rnd() & ~0x10000u) | (((i / 512) % 10 == 0) ? 0x10000u : 0);
        if (i % 256 == 0) {
            uint32_t r = rnd() % 10;
            mode = (uint8_t)(r < 7 ? 0 : r - 6);
        }
        table[i] = mode;
    }
    /* conversion: the work buffer is the screen */
    work = malloc((size_t)W * H * 4);
    light = malloc((size_t)W * H);
    lut = malloc(256 * 128 * 2);
    out = malloc((size_t)W * H * 2);
    out2 = malloc((size_t)W * H * 2);
    for (i = 0; i < (size_t)W * H; ++i) {
        work[i] = rnd();
        light[i] = (uint8_t)rnd();
    }
    for (i = 0; i < 256 * 128; ++i)
        lut[i] = (uint16_t)rnd();

    bgT.src = src; bgT.sstride = SW; bgT.dst = dst; bgT.dstride = W;
    bgT.sx = bgT.sy = bgT.dx = bgT.dy = 0; bgT.w = SW; bgT.h = SH; bgT.table = table;
    bgP = bgT;
    bgP.table = NULL;
    jobT.a = &bgT; jobT.c = &colours;
    jobP.a = &bgP; jobP.c = &colours;
    cv565.dst = out; cv565.pitch = W * 2; cv565.src = work; cv565.light = light;
    cv565.lut = lut; cv565.width = W; cv565.rows = H; cv565.is555 = 0;
    cv555 = cv565;
    cv555.is555 = 1;

    cases[0].name = "background copy, tinted"; cases[0].fn = blr_bg_band; cases[0].ctx = &jobT;
    cases[1].name = "background copy, plain";  cases[1].fn = blr_bg_band; cases[1].ctx = &jobP;
    cases[0].rows = cases[1].rows = blr_bg_rows_total(&bgT);
    cases[0].out = cases[1].out = dst;
    cases[0].outn = cases[1].outn = (size_t)W * H * 4;
    cases[2].name = "conversion, RGB565"; cases[2].fn = blr_conv_band; cases[2].ctx = &cv565;
    cases[3].name = "conversion, RGB555"; cases[3].fn = blr_conv_band; cases[3].ctx = &cv555;
    cases[2].rows = cases[3].rows = H;
    cases[2].out = cases[3].out = out;
    cases[2].outn = cases[3].outn = (size_t)W * H * 2;

    printf("%-30s", "median ms per call, threads");
    for (c = 0; c < NCOUNTS; ++c)
        printf("  %6u ", COUNTS[c]);
    printf("\n");
    for (c = 0; c < 4; ++c)
        row_of(&cases[c], maxthreads);

    /* the 555 / 565 selection inside blr_conv_rows, against loops with the
     * format fixed at compile time; 1 thread, interleaved runs */
    printf("\nconversion, 1 thread: blr_conv_rows vs a loop specialised to one format\n");
    for (c = 0; c < 2; ++c) {
        const BlrConvArgs* a = c ? &cv555 : &cv565;
        BlrBandFn fixed = c ? conv555_band : conv565_band;
        double t_gen = 0, t_fix = 0;
        int round, same;
        for (round = 0; round < 5; ++round) {
            t_gen += time_it(blr_conv_band, a, H, 1, REPS);
            t_fix += time_it(fixed, a, H, 1, REPS);
        }
        memset(out, 0xAB, (size_t)W * H * 2);
        blr_conv_band(a, 0, H);
        memcpy(out2, out, (size_t)W * H * 2);
        memset(out, 0xAB, (size_t)W * H * 2);
        fixed(a, 0, H);
        same = memcmp(out, out2, (size_t)W * H * 2) == 0;
        printf("  %s: blr_conv_rows %.3f ms, specialised %.3f ms (%+.1f%%)%s\n",
               c ? "555" : "565", t_gen / 5, t_fix / 5,
               100.0 * (t_gen - t_fix) / t_fix, same ? "" : "  OUTPUT DIFFERS");
    }

    /* one dispatch with no work, for judging many small calls */
    {
        static const BlrConvArgs empty = { 0 };
        BlrConvArgs e = empty;
        e.rows = maxthreads;                        /* one empty row per band */
        printf("\nempty dispatch to %u threads: %.4f ms\n", maxthreads,
               time_it(blr_conv_band, &e, e.rows, maxthreads, 200));
    }
    printf("('!' after a time = output differed from the 1-thread result)\n");
    return 0;
}
