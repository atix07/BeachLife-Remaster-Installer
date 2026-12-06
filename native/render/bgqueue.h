/* The background-copy queue: the tile loop's calls to the two background
 * copies (kernels.h) are queued, then run in ONE pass split by DESTINATION
 * rows through the worker pool (pool.h).
 *
 * Each band walks the queue in call order and runs only its rows of each
 * call, so every destination pixel sees the same writes in the same order as
 * the original (overlapping odd-sized edge tiles included). Entries have a
 * KIND: the halving copy 0x00401350 (zoom 2) or the 1:1 copy 0x00401550
 * (zoom 0 / 1); a queue may hold both, though the zoom is fixed within a
 * frame. All calls of one queue share dst and dstride.
 *
 * Banding by destination row is exact only while each call's output row r
 * stays inside its own dstride-wide row, and while dstride != 0 and row
 * indices do not wrap. blr_bgq_banding_safe checks that for the whole queue;
 * when it fails, the flush runs every call whole on the calling thread, which
 * is exact for any input.
 *
 * docs/superpowers/specs/2026-12-06-fast-render-design.md, "Phase 2";
 * docs/reference/render.md.
 */
#ifndef BLR_BGQUEUE_H
#define BLR_BGQUEUE_H

#include <stdint.h>

#include "kernels.h"

#define BLR_BG_HALVING 0u       /* 0x00401350 */
#define BLR_BG_1TO1 1u          /* 0x00401550 */

typedef struct {
    BlrBgArgs a;
    BlrColours c;
    uint32_t kind;              /* BLR_BG_HALVING or BLR_BG_1TO1 */
} BlrBgEntry;

typedef struct {
    BlrBgEntry* e;              /* caller's storage, `cap` entries */
    uint32_t n, cap;
} BlrBgQueue;

/* Appends a call of `kind`. 0, queueing nothing, when the queue is full or the
 * call's dst / dstride differ from the queued calls': flush, then push again. */
int blr_bgq_push(BlrBgQueue* q, const BlrBgArgs* a, const BlrColours* c,
                 uint32_t kind);

/* The destination rows the queue writes: [*first, *end). 0 when it writes
 * none (empty, or every call returns early). */
int blr_bgq_rows_span(const BlrBgQueue* q, uint32_t* first, uint32_t* end);

/* Total output pixels, saturated at 2^32-1. */
uint32_t blr_bgq_pixels(const BlrBgQueue* q);

/* Nonzero when every call can be split by destination row: dstride != 0, each
 * call's output row fits in dstride (halving: (dx >> 1) + ((w + 1) >> 1) <=
 * dstride; 1:1: dx + (w & 0xFFFF) <= dstride), and the last row's index
 * times dstride stays below 2^30. Calls that write nothing do not count. */
int blr_bgq_banding_safe(const BlrBgQueue* q);

/* Runs, in call order, each call's rows that fall in destination rows
 * [y0, y1). Does not empty the queue. */
void blr_bgq_flush_rows(const BlrBgQueue* q, uint32_t y0, uint32_t y1);

/* Runs the queued calls in one pass split by destination row and empties the
 * queue (on the calling thread, call by call, when banding is not safe).
 * Below BLR_MIN_PARALLEL_PIXELS in total it runs on the calling thread.
 * `nthreads` as for blr_pool_run. An empty queue does nothing. */
void blr_bgq_flush(BlrBgQueue* q, uint32_t nthreads);

/* Queues a call, flushing first when the queue is full or the call's dst /
 * dstride differ from the queued ones. */
void blr_bgq_submit(BlrBgQueue* q, const BlrBgArgs* a, const BlrColours* c,
                    uint32_t kind, uint32_t nthreads);

#endif
