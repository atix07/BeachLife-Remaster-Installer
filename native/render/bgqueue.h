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
 * The background cache (bgcache.h). A halving call may carry its tile's
 * block (blk); it then runs blr_bgc_rows, which writes exactly what
 * blr_bg_rows writes. A tinted 1:1 call runs blr_bg1_sea_rows (the same
 * pixels as blr_bg1_rows) only while the sea flag is set (blr_bgc_sea,
 * [Render] BackgroundCacheSea=on, off by default) and the cache's mode is not
 * BLR_BGC_OFF. Every other call, and every call with the mode BLR_BGC_OFF or
 * the sea flag off, runs today's code.
 * Rows those kernels hand back to the original's port are counted
 * (blr_bgc_add_handed_back). To keep bgcache.h's contract, EVERY run of the
 * queue (blr_bgq_flush, so also blr_bgq_submit's flush and the drops below)
 * builds the marked blocks first (blr_bgc_prepare), and a drop runs the
 * queued calls before it. The queue's order and banding do not change.
 *
 * docs/superpowers/specs/2026-12-06-fast-render-design.md, "Phase 2";
 * docs/superpowers/specs/2026-12-06-background-cache-design.md;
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
    const uint32_t* blk;        /* a halving call's block (blr_bgc_assign); NULL: today's path */
} BlrBgEntry;

typedef struct {
    BlrBgEntry* e;              /* caller's storage, `cap` entries */
    uint32_t n, cap;
} BlrBgQueue;

/* Appends a call of `kind`, its blk NULL. 0, queueing nothing, when the queue
 * is full or the call's dst / dstride differ from the queued calls': flush,
 * then push again. */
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

/* Builds the cache's marked blocks (blr_bgc_prepare), then runs the queued
 * calls in one pass split by destination row and empties the queue (on the
 * calling thread, call by call, when banding is not safe). Below
 * BLR_MIN_PARALLEL_PIXELS in total it runs on the calling thread. `nthreads`
 * as for blr_pool_run. An empty queue runs nothing. The game's main thread
 * only (bgcache.h). */
void blr_bgq_flush(BlrBgQueue* q, uint32_t nthreads);

/* Queues a call, flushing first (blr_bgq_flush) when the queue is full or the
 * call's dst / dstride differ from the queued ones. Returns the queued
 * entry (blk NULL), or NULL when even the emptied queue refuses it (a
 * capacity of 0: the call is dropped). */
BlrBgEntry* blr_bgq_submit(BlrBgQueue* q, const BlrBgArgs* a, const BlrColours* c,
                           uint32_t kind, uint32_t nthreads);

/* A halving call as blr_bg_copy queues it: blr_bgq_submit, then the entry
 * gets its tile's block (blr_bgc_assign: NULL leaves it on today's path).
 * Assigned after any flush the submit ran, so the block is built at the next
 * one, before the call runs. */
void blr_bgq_submit_cached(BlrBgQueue* q, const BlrBgArgs* a, const BlrColours* c,
                           uint32_t nthreads);

/* A ground write at `site`: runs the queued calls (they show the ground as it
 * was before the write), then blr_bgc_dirty(site). */
void blr_bgq_dirty(BlrBgQueue* q, uint32_t site, uint32_t nthreads);

/* `tile` is about to be unmapped: runs the queued calls, then
 * blr_bgc_unmap(tile). */
void blr_bgq_unmap(BlrBgQueue* q, const void* tile, uint32_t nthreads);

#endif
