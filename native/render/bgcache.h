/* The zoom-2 background cache: per ground tile, the 64 x 64 block that
 * 0x00401350 makes of it (kernels.h, "the background cache's kernels"), kept
 * until the tile is written or unmapped, so the copy reads a block instead of
 * shrinking the tile every frame.
 *
 * One cache per process, module-static, as the DLL's queues. Every function
 * runs on the game's main thread, except blr_bgc_add_handed_back (any thread,
 * atomic); blr_bgc_prepare spreads its own work across the pool.
 *
 * A frame: blr_bgc_assign for each zoom-2 copy call in call order (the
 * blocks are only marked), then blr_bgc_prepare before the queue runs (the
 * marked blocks are built), possibly several assign / prepare rounds, then
 * blr_bgc_end_frame once. A block assign returned is valid until the next
 * blr_bgc_set_mode / blr_bgc_dirty / blr_bgc_unmap / blr_bgc_reset, and its
 * pixels only after blr_bgc_prepare: run (flush) every queued call using a
 * block before any of those.
 *
 * docs/superpowers/specs/2026-12-06-background-cache-design.md, "The cache",
 * "When blocks are dropped", "The cool-down", "The switch, the verify mode
 * and the counters".
 */
#ifndef BLR_BGCACHE_H
#define BLR_BGCACHE_H

#include <stdint.h>

#include "kernels.h"

#define BLR_BGC_OFF 0           /* no block is served: today's path */
#define BLR_BGC_ON 1
#define BLR_BGC_VERIFY 2        /* on, and every block used is checked first */

#define BLR_BGC_CAP 1024        /* blocks held at most (16 MB) */
#define BLR_BGC_COOLDOWN 4      /* frames the cache stays off after a write */
#define BLR_BGC_BUILD_CAP 128   /* blocks built in one frame at most */
#define BLR_BGC_SITES 13        /* the dirty hook's sites, counted apart */

/* calls, served, built: the last frame's (blr_bgc_end_frame). blocks: held
 * now. The rest: since start. frames_off: frames ended in the cool-down while
 * the mode was not BLR_BGC_OFF; longest_off: the longest run of them. */
typedef struct {
    uint32_t mode, frames, frames_off, longest_off, calls, served, built, blocks,
        writes, unmaps, handed_back, mismatches, site_writes[BLR_BGC_SITES];
} BlrBgcStats;

/* Sets the mode (any value but BLR_BGC_ON / BLR_BGC_VERIFY is BLR_BGC_OFF). A
 * change drops every block. After a failed allocation the mode stays
 * BLR_BGC_OFF for the run. */
void blr_bgc_set_mode(uint32_t mode);

uint32_t blr_bgc_mode(void);

/* The zoom 0/1 sea path's flag ([Render] BackgroundCacheSea, off by default:
 * the in-game A/B showed no gain). A tinted 1:1 call (bgqueue.c) takes
 * blr_bg1_sea_rows only while the flag is set AND the mode is not
 * BLR_BGC_OFF; otherwise it takes blr_bg1_rows, as with BackgroundCache=off.
 * Any nonzero value sets it. Independent of the mode: blr_bgc_set_mode and
 * blr_bgc_reset leave it alone. Set at start (dll.c), on the main thread,
 * between runs of the queue. */
void blr_bgc_set_sea(uint32_t on);

uint32_t blr_bgc_sea(void);

/* One zoom-2 copy call: the block of a->src (tinted when a->table != NULL),
 * or NULL, the call then taking today's path. NULL when: the mode is off; in
 * the cool-down; a->src is NULL or not 64 KB-aligned; !blr_bgc_usable(a); the
 * table slot (a->src >> 16) & 0xFFFF holds another address; a->src is not
 * the base of a mapped view (VirtualQuery: MEM_MAPPED, AllocationBase ==
 * a->src; asked once per address, the answer kept until blr_bgc_unmap of
 * it: --wide-zoom's fill tiles, malloc'd buffers no hook invalidates, are
 * never cached); the tile was already assigned this frame as the other kind
 * (the queued call uses that block; the other kind is rebuilt next frame);
 * the call would need a block built (a new block, or a held one rebuilt as
 * the other kind) and BLR_BGC_BUILD_CAP have been marked since the last
 * blr_bgc_end_frame (a held block then keeps its kind); the cache is full;
 * or the blocks' allocation (made on first use) failed. A new block, or one
 * of the other kind, is only marked: blr_bgc_prepare writes its pixels. The
 * cap spreads a refill of a full screen (704 tiles at 2560x1440) over a few
 * frames, so no frame costs much more than one without the cache. */
const uint32_t* blr_bgc_assign(const BlrBgArgs* a);

/* Builds the marked blocks across the pool (one block per pool row, at most
 * `nthreads` threads), and in verify mode first checks every other block
 * assigned since the last prepare (blr_bgc_check: a mismatch is counted and
 * repaired). Call before running the queued calls. */
void blr_bgc_prepare(uint32_t nthreads);

/* The end of a frame, after the queue: the last frame's counters, the
 * cool-down's tick, frames_off / longest_off. */
void blr_bgc_end_frame(void);

/* A ground write at `site`: drops every block and starts the cool-down;
 * writes++, and site_writes[site]++ when site < BLR_BGC_SITES. */
void blr_bgc_dirty(uint32_t site);

/* `tile` is unmapped: drops its block (none: nothing) and forgets whether
 * its address is a view; unmaps++. */
void blr_bgc_unmap(const void* tile);

/* Rows handed back to the original kernels: by a cached zoom-2 call to
 * blr_bg_rows (blr_bgc_rows's value) and by a zoom 0/1 sea call to
 * blr_bg1_rows (blr_bg1_sea_rows's value); both add here (bgqueue.c), so
 * handed_back counts the two together. Atomic: the band threads call it. */
void blr_bgc_add_handed_back(uint32_t rows);

void blr_bgc_stats(BlrBgcStats* out);

/* The block held for `tile` (whatever its kind or state), or NULL. No side
 * effects. */
const uint32_t* blr_bgc_lookup(const void* tile);

/* Drops every block, zeroes every counter and the cool-down, forgets a failed
 * allocation (the memory is kept) and every address's view answer, then sets
 * `mode`. */
void blr_bgc_reset(uint32_t mode);

#ifdef BLR_TEST_LIB
/* The x64 test library only (build_render_dll.py --test-lib defines
 * BLR_TEST_LIB): drops every block, frees the blocks' memory, and makes
 * every allocation fail while `fail`, so the failed-allocation path runs on
 * the next first use. */
void blr_bgc_test_fail_alloc(int fail);
#endif

#endif
