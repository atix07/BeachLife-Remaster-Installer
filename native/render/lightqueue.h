/* The light queue: the world draw's night-light stamps (kernels.h,
 * 0x004073A0 / 0x00407110) are queued by value and applied later, in ONE pass
 * split by LIGHT-MAP rows through the worker pool (pool.h).
 *
 * Exact because every stamp write is LM = max(LM, v - 0x18): stamps commute
 * with each other and are idempotent. Two other writers store plain values
 * into the light map between stamps (flagged sprites: 2 or 4; buildings at
 * zoom 0 / 1: 0 under a mask), and those do not commute: at each of them the
 * caller flushes ALL queued stamps first (blr_lq_sync), so every stamp issued
 * before a store is applied before it. The final flush (blr_lq_end_frame)
 * comes after the last stamp of the world draw and before the first reader.
 *
 * All stamps of one queue share lm and stride. Banding is by the stamps'
 * nominal rows (blr_stamp_rows_span): a band owns light-map rows [y0, y1),
 * applies, in call order, each stamp's drawn rows that map there, and writes
 * only bytes of its own rows. A write outside them (a quirky shape, x < 0, a
 * run past the row) is refused and counted; after the pass, if any band
 * refused a write, the whole queue is replayed on the calling thread, which
 * is exact (idempotent max). The flush runs single-threaded from the start
 * when banding is unsafe: stride <= 0, or row offsets that do not fit in
 * 32 bits.
 *
 * docs/superpowers/specs/2026-12-06-fast-render-design.md, "3b: the night
 * lights"; docs/reference/render.md.
 */
#ifndef BLR_LIGHTQUEUE_H
#define BLR_LIGHTQUEUE_H

#include <stdint.h>

#include "kernels.h"

typedef struct {
    BlrStampArgs a;
    uint32_t kind;              /* BLR_STAMP_Z2 or BLR_STAMP_Z01 */
} BlrLightEntry;

/* Per frame (reset by blr_lq_end_frame). A flush because the queue was full
 * counts in none of the flush counters. late_applied is appended after the
 * original three: tools read the layout (probe_light_stats.py). */
typedef struct {
    uint32_t queued;            /* stamps queued (blr_lq_submit) */
    uint32_t sync_flushes;      /* blr_lq_sync calls that found stamps queued */
    uint32_t final_applied;     /* stamps applied by blr_lq_end_frame */
    uint32_t late_applied;      /* stamps applied by blr_lq_late */
} BlrLightStats;

typedef struct {
    BlrLightEntry* e;           /* caller's storage, `cap` entries */
    uint32_t n, cap;
    BlrLightStats stats;
} BlrLightQueue;

/* Appends a stamp of `kind`. 0, queueing nothing, when the queue is full or
 * the stamp's lm / stride differ from the queued stamps': flush, then push
 * again. Does not count. */
int blr_lq_push(BlrLightQueue* q, const BlrStampArgs* a, uint32_t kind);

/* The nominal light-map rows the queue draws: [*first, *end). 0 when none. */
int blr_lq_rows_span(const BlrLightQueue* q, int64_t* first, int64_t* end);

/* Drawn rows times shape width (w), summed, saturated at 2^32-1: the size
 * blr_threads_for decides on. */
uint32_t blr_lq_pixels(const BlrLightQueue* q);

/* Nonzero when the queue can be split by row: stride > 0, and the drawn
 * rows' span times stride inside the signed 32-bit offsets. */
int blr_lq_banding_safe(const BlrLightQueue* q);

/* Applies, in call order, each stamp's drawn rows whose nominal row is in
 * [y0, y1), writing only rows [y0, y1). A stamp whose nominal rows all miss
 * [y0, y1) is passed over unparsed (it would draw and refuse nothing there).
 * Returns the refused writes. Does not empty the queue. */
uint32_t blr_lq_apply_rows(const BlrLightQueue* q, int32_t y0, int32_t y1);

/* The split's histogram size: a queue spanning more rows is cut evenly. */
#define BLR_LQ_SPLIT_MAX_ROWS 8192

/* Cuts the queue's rows [first, end) into n bands of about equal work: band
 * i is rows [b[i], b[i + 1]), b[0] = first, b[n] = end, never decreasing
 * (a band may be empty). A stamp weighs its drawn width, min(w, col1), on
 * each of its nominal rows; from the arguments alone, no shape is read.
 * Even cuts when nothing weighs or the span exceeds BLR_LQ_SPLIT_MAX_ROWS.
 * first / end as blr_lq_rows_span gives them, inside the 32-bit row range
 * blr_lq_banding_safe checks; n >= 1. Not reentrant (a static histogram):
 * the flush runs on the game thread only. */
void blr_lq_split(const BlrLightQueue* q, int64_t first, int64_t end, uint32_t n,
                  int32_t* b);

/* Applies every queued stamp and empties the queue: in one pass split by row
 * when banding is safe and the queue holds at least BLR_MIN_PARALLEL_PIXELS
 * (blr_threads_for), else whole stamps in call order on the calling thread.
 * `nthreads` as for blr_pool_run. Returns the threads the pass ran on, after
 * the pool's clamp to its workers + 1 and to the rows (blr_pool_bands): 0
 * for an empty queue, 1 single-threaded (also when a band refused a write
 * and the queue was replayed: the replay is single-threaded, the banded
 * pass before it is counted). */
uint32_t blr_lq_flush(BlrLightQueue* q, uint32_t nthreads);

/* Queues a stamp (counted), flushing first when the queue is full or the
 * stamp's lm / stride differ from the queued ones. A stamp that still does
 * not fit (a queue of capacity 0) is applied whole at once: nothing is ever
 * dropped. */
void blr_lq_submit(BlrLightQueue* q, const BlrStampArgs* a, uint32_t kind,
                   uint32_t nthreads);

/* A sync point, before a non-commuting light-map store: flushes all (and
 * counts it when the queue held stamps). Returns blr_lq_flush's value. */
uint32_t blr_lq_sync(BlrLightQueue* q, uint32_t nthreads);

/* The safety net, at the entry of every hook whose pass reads the light map
 * (or clears it after the hook returns): applies any stamps still queued --
 * none in game, where the end-of-frame flush ran first -- through the same
 * flush, and counts them in late_applied. Touches no other counter and does
 * not publish. Returns blr_lq_flush's value (0 when the queue was empty:
 * then it costs one test). */
uint32_t blr_lq_late(BlrLightQueue* q, uint32_t nthreads);

/* The final flush of the frame: applies the queue, counts its stamps, copies
 * the frame's counters to *out (when out != NULL) and zeroes them. Returns
 * blr_lq_flush's value. */
uint32_t blr_lq_end_frame(BlrLightQueue* q, uint32_t nthreads, BlrLightStats* out);

#endif
