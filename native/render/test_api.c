/* Exports for the x64 test library (render_test.dll) only: never part of
 * BeachLifeRender.dll. installer/tests/render_lib.py calls these through
 * ctypes.
 *
 * blr_test_bg / blr_test_conv run their pass through the real worker pool
 * (pool.c): `nthreads` bands of whole output rows, band 0 on the calling
 * thread, each background band started from blr_bg_stale_before(row0). The
 * pool clamps nthreads to its workers + 1, so start it first
 * (blr_test_start_pool). The rest probe the pool itself. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include "config.h"
#include "bgqueue.h"
#include "kernels.h"
#include "lightqueue.h"
#include "pool.h"

#define BLR_TEST_API __declspec(dllexport)

BLR_TEST_API int __cdecl blr_test_parse_threads(const char* value,
                                                uint32_t logical)
{
    return blr_parse_threads(value, logical);
}

BLR_TEST_API uint32_t __cdecl blr_test_threads_for(uint32_t pixels,
                                                   uint32_t nthreads)
{
    return blr_threads_for(pixels, nthreads);
}

BLR_TEST_API int __cdecl blr_test_abi_ok(uint32_t abi)
{
    return blr_abi_ok(abi);
}

BLR_TEST_API int __cdecl blr_test_haze_ok(uint32_t width, uint32_t rows,
                                           uint32_t pitch)
{
    return blr_haze_ok(width, rows, pitch);
}

BLR_TEST_API int __cdecl blr_test_zoom0_ok(uint32_t halfw, uint32_t rows,
                                            uint32_t pitch)
{
    return blr_zoom0_ok(halfw, rows, pitch);
}

BLR_TEST_API uint32_t __cdecl blr_test_out_pixels(uint32_t per_row, uint32_t rows)
{
    return blr_out_pixels(per_row, rows);
}

BLR_TEST_API uint32_t __cdecl blr_test_cpu_count(uint64_t mask)
{
    return blr_cpu_count(mask);
}

BLR_TEST_API uint32_t __cdecl blr_test_lowest_cpu(uint64_t mask)
{
    return blr_lowest_cpu(mask);
}

BLR_TEST_API uint64_t __cdecl blr_test_worker_mask(uint64_t proc, uint32_t main_cpu,
                                                   uint64_t sib)
{
    return blr_worker_mask(proc, main_cpu, sib);
}

BLR_TEST_API uint32_t __cdecl blr_test_conv_threads(uint32_t width, uint32_t rows,
                                                    uint32_t pitch,
                                                    uint32_t nthreads)
{
    return blr_conv_threads(width, rows, pitch, nthreads);
}

BLR_TEST_API int __cdecl blr_test_ini_path(char* out, uint32_t cap,
                                           const char* module_path, uint32_t n)
{
    return blr_ini_path(out, cap, module_path, n);
}

BLR_TEST_API int __cdecl blr_test_start_pool(uint32_t workers)
{
    return blr_pool_start(workers);
}

BLR_TEST_API uint32_t __cdecl blr_test_pool_workers(void)
{
    return blr_pool_workers();
}

BLR_TEST_API void __cdecl blr_test_set_affinity(uint32_t main_cpu)
{
    blr_pool_set_affinity(main_cpu);
}

BLR_TEST_API void __cdecl blr_test_pin_main(void)
{
    blr_pool_pin_main();
}

BLR_TEST_API uint32_t __cdecl blr_test_pool_cpus(void)
{
    return blr_pool_cpus();
}

BLR_TEST_API void __cdecl blr_test_bg(const BlrBgArgs* a, const BlrColours* c,
                                      uint32_t nthreads)
{
    BlrBgJob job;
    job.a = a;
    job.c = c;
    blr_pool_run(blr_bg_band, &job, blr_bg_rows_total(a), nthreads);
}

/* The 1:1 copy (0x00401550) through the pool, as blr_test_bg. */
BLR_TEST_API void __cdecl blr_test_bg1(const BlrBgArgs* a, const BlrColours* c,
                                       uint32_t nthreads)
{
    BlrBgJob job;
    job.a = a;
    job.c = c;
    blr_pool_run(blr_bg1_band, &job, blr_bg1_rows_total(a), nthreads);
}

/* The queue path: `n` calls queued in order (flushing when the queue fills
 * or dst / dstride change), then one flush. All calls use `colours`. */
static BlrBgEntry g_test_entries[BLR_BGQ_CAP];
static BlrBgQueue g_test_queue = { g_test_entries, 0, BLR_BGQ_CAP };

BLR_TEST_API void __cdecl blr_test_bg_batch(const BlrBgArgs* calls,
                                            const BlrColours* colours,
                                            uint32_t n, uint32_t nthreads)
{
    uint32_t i;
    g_test_queue.n = 0;
    for (i = 0; i < n; ++i)
        blr_bgq_submit(&g_test_queue, &calls[i], &colours[i], BLR_BG_HALVING,
                       nthreads);
    blr_bgq_flush(&g_test_queue, nthreads);
}

/* The same, with a kind per call (BLR_BG_HALVING / BLR_BG_1TO1). */
BLR_TEST_API void __cdecl blr_test_bg_batch_kinds(const BlrBgArgs* calls,
                                                  const uint32_t* kinds,
                                                  const BlrColours* colours,
                                                  uint32_t n, uint32_t nthreads)
{
    uint32_t i;
    g_test_queue.n = 0;
    for (i = 0; i < n; ++i)
        blr_bgq_submit(&g_test_queue, &calls[i], &colours[i], kinds[i], nthreads);
    blr_bgq_flush(&g_test_queue, nthreads);
}

/* Probes of the queue's refusal rule (bgqueue.c blr_bgq_push) on the same
 * static queue: reset empties it, then push returns 1 (queued) or 0
 * (refused: full, or dst / dstride differ); count is the queued calls. */
BLR_TEST_API uint32_t __cdecl blr_test_bgq_cap(void)
{
    return BLR_BGQ_CAP;
}

BLR_TEST_API void __cdecl blr_test_bgq_reset(void)
{
    g_test_queue.n = 0;
}

BLR_TEST_API int __cdecl blr_test_bgq_push(const BlrBgArgs* a, const BlrColours* c)
{
    return blr_bgq_push(&g_test_queue, a, c, BLR_BG_HALVING);
}

BLR_TEST_API uint32_t __cdecl blr_test_bgq_count(void)
{
    return g_test_queue.n;
}

BLR_TEST_API void __cdecl blr_test_conv(const BlrConvArgs* a, uint32_t nthreads)
{
    blr_pool_run(blr_conv_band, a, a->rows, nthreads);
}

/* The conversion as dll.c's blr_convert runs it: on blr_conv_threads. */
BLR_TEST_API void __cdecl blr_test_conv_hook(const BlrConvArgs* a,
                                             uint32_t nthreads)
{
    blr_pool_run(blr_conv_band, a, a->rows,
                 blr_conv_threads(a->width, a->rows, a->pitch, nthreads));
}

/* The zoom-0 lit conversion (0x0040FE10) through the pool: bands of whole
 * WORK rows, a->rows of them. */
BLR_TEST_API void __cdecl blr_test_conv0(const BlrConv0Args* a, uint32_t nthreads)
{
    blr_pool_run(blr_conv0_band, a, a->rows, nthreads);
}

/* One band of it, called directly (a start on any row). */
BLR_TEST_API void __cdecl blr_test_conv0_rows(const BlrConv0Args* a, uint32_t row0,
                                              uint32_t row1)
{
    blr_conv0_rows(a, row0, row1);
}

/* The heat haze, 0x004106C0 (zoom 1/2) and 0x00410170 (zoom 0), through the
 * pool: bands of whole rows (work rows at zoom 0), a->rows of them; and one
 * band of each, called directly (a start on any row). */
BLR_TEST_API void __cdecl blr_test_haze(const BlrHazeArgs* a, uint32_t nthreads)
{
    blr_pool_run(blr_haze_band, a, a->rows, nthreads);
}

BLR_TEST_API void __cdecl blr_test_haze_rows(const BlrHazeArgs* a, uint32_t row0,
                                             uint32_t row1)
{
    blr_haze_rows(a, row0, row1);
}

BLR_TEST_API void __cdecl blr_test_haze0(const BlrHaze0Args* a, uint32_t nthreads)
{
    blr_pool_run(blr_haze0_band, a, a->rows, nthreads);
}

BLR_TEST_API void __cdecl blr_test_haze0_rows(const BlrHaze0Args* a, uint32_t row0,
                                              uint32_t row1)
{
    blr_haze0_rows(a, row0, row1);
}

/* ------------------------------------------------ the night-light stamps */

/* One whole stamp of `kind` (BLR_STAMP_Z2 / BLR_STAMP_Z01). */
BLR_TEST_API void __cdecl blr_test_stamp(const BlrStampArgs* a, uint32_t kind)
{
    if (kind == BLR_STAMP_Z2)
        blr_stamp2(a);
    else
        blr_stamp01(a);
}

/* One band of it, called directly; returns the refused writes. */
BLR_TEST_API uint32_t __cdecl blr_test_stamp_rows(const BlrStampArgs* a,
                                                  uint32_t kind, int32_t y0,
                                                  int32_t y1)
{
    return kind == BLR_STAMP_Z2 ? blr_stamp2_rows(a, y0, y1)
                                : blr_stamp01_rows(a, y0, y1);
}

BLR_TEST_API int __cdecl blr_test_stamp_span(const BlrStampArgs* a, uint32_t kind,
                                             int64_t* first, int64_t* end)
{
    return blr_stamp_rows_span(a, kind, first, end);
}

/* A frame through the light queue: op 0 / 1 queues a stamp of that kind
 * (blr_lq_submit); op 2 is a sync point, blr_lq_sync (left out when
 * skip_sync, a test of the test), then the plain stores lm[offs[i]] =
 * vals[i] for i in [first, first + count); op 3 is a light-map reader's
 * entry flush, blr_lq_late; then blr_lq_end_frame, whose counters go to
 * *stats. Returns how many flushes ran on more than one
 * thread. */
typedef struct {
    uint32_t op, first, count;
    BlrStampArgs a;
} BlrTestLightOp;

static BlrLightEntry g_test_light[BLR_LIGHTQ_CAP];
static BlrLightQueue g_test_lq = { g_test_light, 0, BLR_LIGHTQ_CAP, { 0, 0, 0, 0 } };

BLR_TEST_API uint32_t __cdecl blr_test_light_run(const BlrTestLightOp* ops, uint32_t n,
                                                 const int32_t* offs,
                                                 const uint8_t* vals, uint8_t* lm,
                                                 uint32_t nthreads, uint32_t skip_sync,
                                                 BlrLightStats* stats)
{
    uint32_t i, j, parallel = 0;
    g_test_lq.n = 0;
    g_test_lq.stats.queued = g_test_lq.stats.sync_flushes = 0;
    g_test_lq.stats.final_applied = g_test_lq.stats.late_applied = 0;
    for (i = 0; i < n; ++i) {
        const BlrTestLightOp* op = &ops[i];
        if (op->op <= BLR_STAMP_Z01) {
            blr_lq_submit(&g_test_lq, &op->a, op->op, nthreads);
            continue;
        }
        if (op->op == 3) {
            if (blr_lq_late(&g_test_lq, nthreads) > 1)
                ++parallel;
            continue;
        }
        if (!skip_sync && blr_lq_sync(&g_test_lq, nthreads) > 1)
            ++parallel;
        for (j = op->first; j < op->first + op->count; ++j)
            lm[offs[j]] = vals[j];
    }
    if (blr_lq_end_frame(&g_test_lq, nthreads, stats) > 1)
        ++parallel;
    return parallel;
}

/* Probes of the light queue's refusal rule (lightqueue.c blr_lq_push) on the
 * same static queue, as the background queue's below. */
BLR_TEST_API uint32_t __cdecl blr_test_lightq_cap(void)
{
    return BLR_LIGHTQ_CAP;
}

BLR_TEST_API void __cdecl blr_test_lightq_reset(void)
{
    g_test_lq.n = 0;
}

BLR_TEST_API int __cdecl blr_test_lightq_push(const BlrStampArgs* a, uint32_t kind)
{
    return blr_lq_push(&g_test_lq, a, kind);
}

BLR_TEST_API uint32_t __cdecl blr_test_lightq_count(void)
{
    return g_test_lq.n;
}

/* blr_lq_submit of one stamp on a queue of capacity 0: it cannot be queued
 * even after the flush, so it is applied whole at once. Returns the entries
 * left queued (0); *queued gets the queued counter. */
BLR_TEST_API uint32_t __cdecl blr_test_lightq_submit_cap0(const BlrStampArgs* a,
                                                          uint32_t kind,
                                                          uint32_t nthreads,
                                                          uint32_t* queued)
{
    BlrLightQueue q = { NULL, 0, 0, { 0, 0, 0, 0 } };
    blr_lq_submit(&q, a, kind, nthreads);
    *queued = q.stats.queued;
    return q.n;
}

/* Queues the n stamps a[i] of kinds[i] (blr_lq_push) and flushes them once:
 * blr_lq_flush's value, the threads the pass ran on. 0xFFFFFFFF, flushing
 * nothing, when a stamp does not fit. */
BLR_TEST_API uint32_t __cdecl blr_test_lightq_flush(const BlrStampArgs* a,
                                                    const uint32_t* kinds,
                                                    uint32_t n, uint32_t nthreads)
{
    uint32_t i;
    g_test_lq.n = 0;
    for (i = 0; i < n; ++i) {
        if (!blr_lq_push(&g_test_lq, &a[i], kinds[i])) {
            g_test_lq.n = 0;
            return 0xFFFFFFFFu;
        }
    }
    return blr_lq_flush(&g_test_lq, nthreads);
}

/* ------------------------------------------------------- pool probes */

typedef struct {
    uint32_t *hits, *tids, *cpus;
} Trace;

static void trace_band(const void* ctx, uint32_t row0, uint32_t row1)
{
    const Trace* t = (const Trace*)ctx;
    uint32_t r;
    for (r = row0; r < row1; ++r) {
        t->hits[r] += 1;
        if (t->tids)
            t->tids[r] = GetCurrentThreadId();
        if (t->cpus)
            t->cpus[r] = GetCurrentProcessorNumber();
    }
}

/* One pass over `rows` rows: per row, how many times it ran, and the thread
 * and CPU that ran it. hits must start zeroed. */
BLR_TEST_API void __cdecl blr_test_pool_trace(uint32_t rows, uint32_t nthreads,
                                              uint32_t* hits, uint32_t* tids,
                                              uint32_t* cpus)
{
    Trace t;
    t.hits = hits;
    t.tids = tids;
    t.cpus = cpus;
    blr_pool_run(trace_band, &t, rows, nthreads);
}

/* `iterations` passes back to back, the row count (0..40) and thread count
 * (0..10) changing every time; returns how many passes had a row that did
 * not run exactly once. */
BLR_TEST_API uint32_t __cdecl blr_test_pool_stress(uint32_t iterations)
{
    uint32_t hits[40], it, r, bad = 0, seed = 12345;
    Trace t;
    t.hits = hits;
    t.tids = NULL;
    t.cpus = NULL;
    for (it = 0; it < iterations; ++it) {
        uint32_t rows, nthreads;
        seed = seed * 1103515245u + 12345u;
        rows = (seed >> 8) % 41;
        nthreads = (seed >> 20) % 11;
        for (r = 0; r < 40; ++r)
            hits[r] = 0;
        blr_pool_run(trace_band, &t, rows, nthreads);
        for (r = 0; r < 40; ++r)
            if (hits[r] != (r < rows ? 1u : 0u)) {
                ++bad;
                break;
            }
    }
    return bad;
}
