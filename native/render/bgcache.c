/* The zoom-2 background cache. See bgcache.h.
 *
 * A table of 65,536 slots indexed by bits 16..31 of a tile's address (views
 * are 64 KB-aligned, so no hashing), each naming the block held for that
 * address; the blocks are one malloc of BLR_BGC_CAP x 16 KB made on first
 * use, handed out from a free stack. A slot assigned in the current frame
 * carries the frame's number, and is listed once for blr_bgc_prepare. At
 * most BLR_BGC_BUILD_CAP blocks are marked for building a frame (g_marked);
 * a call past that takes today's path, so a refill after a write spreads
 * over a few frames instead of costing one frame several ms.
 *
 * Only a mapped view's base is cached (is_view): the map tiles are views,
 * and every unmap of one reaches blr_bgc_unmap, so a held block can always
 * be dropped. --wide-zoom's fill tiles (msvcrt malloc(0x10000) buffers drawn
 * through the same copy) are rewritten in place with no hook; they must
 * never be cached, and are refused by VirtualQuery, not by luck of malloc's
 * alignment.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdlib.h>
#include <string.h>

#include "bgcache.h"
#include "pool.h"

#define SLOTS 65536u
#define BLOCK_DWORDS (BLR_BGC_SIDE * BLR_BGC_SIDE)
#define NO_OWNER 0xFFFFFFFFu
#define SEEN_VIEW 1u            /* g_seen: the address is a view's base */
#define SEEN_NOT 2u             /* g_seen: it is not */

typedef struct {
    const uint32_t* addr;       /* the tile; NULL: the slot is empty */
    uint32_t frame;             /* g_frame when last assigned; 0: not yet */
    uint16_t blk;               /* the block's index */
    uint8_t tinted;             /* the kind the block holds, or is marked as */
    uint8_t pending;            /* marked: blr_bgc_prepare builds it */
} Slot;

typedef struct {
    uint32_t* blk;
    const uint32_t* tile;
    uint32_t tinted, check, differed;
} Job;

static Slot g_slot[SLOTS];
static uint32_t g_owner[BLR_BGC_CAP];   /* block -> its slot, or NO_OWNER */
static uint16_t g_free[BLR_BGC_CAP];    /* free blocks: g_free[0 .. g_nfree) */
static uint32_t g_nfree, g_held;
static uint16_t g_list[BLR_BGC_CAP];    /* slots assigned since the last prepare */
static uint32_t g_nlist;
static Job g_jobs[BLR_BGC_CAP];
static void* g_raw;                     /* malloc's pointer */
static uint32_t* g_mem;                 /* the blocks, 64-byte aligned */
static uint32_t g_failed;               /* the allocation failed: off for the run */
/* Per slot, what VirtualQuery said of the last address asked there: the
 * address | SEEN_VIEW or SEEN_NOT; 0: nothing asked. Kept across every drop
 * but the unmap of that slot's address (and blr_bgc_reset), so a refill
 * after a dirty asks nothing, and a refused address is not asked again each
 * frame. */
static uintptr_t g_seen[SLOTS];
#ifdef BLR_TEST_LIB
static int g_test_fail_alloc;           /* blr_bgc_test_fail_alloc */
#endif

static uint32_t g_mode = BLR_BGC_ON;
static uint32_t g_sea;                  /* the zoom 0/1 sea path, off by default */
static uint32_t g_frame = 1;            /* never 0 */
static uint32_t g_cool;                 /* cool-down frames left */
static uint32_t g_run;                  /* consecutive frames off, so far */
static uint32_t g_calls, g_served, g_built;             /* this frame */
static uint32_t g_marked;               /* blocks marked for building, this frame */
static uint32_t g_last_calls, g_last_served, g_last_built;
static uint32_t g_frames, g_frames_off, g_longest, g_writes, g_unmaps, g_mismatches;
static uint32_t g_site_writes[BLR_BGC_SITES];
static volatile LONG g_handed_back;

static uint32_t* block(uint32_t b)
{
    return g_mem + (size_t)b * BLOCK_DWORDS;
}

static uint32_t slot_of(const void* p)
{
    return (uint32_t)((uintptr_t)p >> 16) & (SLOTS - 1);
}

/* Nonzero when `src` (64 KB-aligned, slot `si`) is the base of a mapped
 * view: VirtualQuery gives MEM_MAPPED with src as the allocation's base.
 * One VirtualQuery per address, remembered in g_seen until that slot's
 * unmap. Remembering is safe both ways:
 * - "a view" can only stop being true by an unmap, and every unmap of a
 *   map tile goes through the hooked 0x0049EF40 to blr_bgc_unmap, which
 *   forgets the answer (and drops the block) before anything else can be
 *   placed at the address;
 * - "not a view" can only be wrong if a view is later mapped there; that
 *   view is then just not cached (today's path) until its own unmap makes
 *   the slot ask again. Never a stale block. */
static int is_view(const uint32_t* src, uint32_t si)
{
    MEMORY_BASIC_INFORMATION mbi;
    const uintptr_t seen = g_seen[si];
    int view;
    if (seen && (seen & ~(uintptr_t)3) == (uintptr_t)src)
        return (seen & SEEN_VIEW) != 0;
    view = VirtualQuery(src, &mbi, sizeof mbi) != 0 && mbi.Type == MEM_MAPPED
           && mbi.AllocationBase == (void*)src;
    g_seen[si] = (uintptr_t)src | (view ? SEEN_VIEW : SEEN_NOT);
    return view;
}

static void refill_free(void)
{
    uint32_t i;
    for (i = 0; i < BLR_BGC_CAP; ++i)
        g_free[i] = (uint16_t)(BLR_BGC_CAP - 1 - i);    /* block 0 first */
    g_nfree = BLR_BGC_CAP;
}

static int alloc_blocks(void)
{
    uint32_t i;
#ifdef BLR_TEST_LIB
    g_raw = g_test_fail_alloc ? NULL
          : malloc((size_t)BLR_BGC_CAP * BLOCK_DWORDS * sizeof(uint32_t) + 63);
#else
    g_raw = malloc((size_t)BLR_BGC_CAP * BLOCK_DWORDS * sizeof(uint32_t) + 63);
#endif
    if (!g_raw) {
        g_failed = 1;
        g_mode = BLR_BGC_OFF;
        return 0;
    }
    g_mem = (uint32_t*)(((uintptr_t)g_raw + 63) & ~(uintptr_t)63);
    for (i = 0; i < BLR_BGC_CAP; ++i)
        g_owner[i] = NO_OWNER;
    refill_free();
    return 1;
}

static void drop_all(void)
{
    uint32_t b;
    g_nlist = 0;
    if (!g_held)
        return;
    for (b = 0; b < BLR_BGC_CAP; ++b)
        if (g_owner[b] != NO_OWNER) {
            memset(&g_slot[g_owner[b]], 0, sizeof(Slot));
            g_owner[b] = NO_OWNER;
        }
    g_held = 0;
    refill_free();
}

static void drop_slot(uint32_t si)
{
    Slot* s = &g_slot[si];
    uint32_t i;
    for (i = 0; i < g_nlist; ++i)
        if (g_list[i] == si) {
            g_list[i] = g_list[--g_nlist];
            break;
        }
    g_owner[s->blk] = NO_OWNER;
    g_free[g_nfree++] = s->blk;
    --g_held;
    memset(s, 0, sizeof(Slot));
}

void blr_bgc_set_mode(uint32_t mode)
{
    if ((mode != BLR_BGC_ON && mode != BLR_BGC_VERIFY) || g_failed)
        mode = BLR_BGC_OFF;
    if (mode != g_mode) {
        drop_all();
        g_mode = mode;
    }
}

uint32_t blr_bgc_mode(void)
{
    return g_mode;
}

void blr_bgc_set_sea(uint32_t on)
{
    g_sea = on != 0;
}

uint32_t blr_bgc_sea(void)
{
    return g_sea;
}

const uint32_t* blr_bgc_assign(const BlrBgArgs* a)
{
    const uint32_t tinted = a->table != NULL;
    uint32_t si;
    Slot* s;
    ++g_calls;
    if (g_mode == BLR_BGC_OFF || g_cool || !a->src || ((uintptr_t)a->src & 0xFFFF)
        || !blr_bgc_usable(a))
        return NULL;
    si = slot_of(a->src);
    s = &g_slot[si];
    if (!s->addr) {
        uint32_t b;
        if (g_marked >= BLR_BGC_BUILD_CAP)
            return NULL;                        /* enough built this frame */
        if (!is_view(a->src, si))
            return NULL;                        /* not a mapped view's base */
        if (!g_mem && !alloc_blocks())
            return NULL;
        if (!g_nfree)
            return NULL;                        /* full */
        b = g_free[--g_nfree];
        g_owner[b] = si;
        ++g_held;
        s->addr = a->src;
        s->blk = (uint16_t)b;
        s->tinted = (uint8_t)tinted;
        s->pending = 1;
        ++g_marked;
        s->frame = g_frame;
        g_list[g_nlist++] = (uint16_t)si;
    } else if (s->addr != a->src) {
        return NULL;                            /* the slot holds another tile */
    } else if (s->frame == g_frame) {
        if (s->tinted != tinted)
            return NULL;                        /* in use as the other kind */
    } else {
        if (s->tinted != tinted || s->pending) {
            /* a build: the other kind, or a mark an earlier frame left
             * without its prepare */
            if (g_marked >= BLR_BGC_BUILD_CAP)
                return NULL;                    /* keeps its kind for now */
            s->tinted = (uint8_t)tinted;
            s->pending = 1;
            ++g_marked;
        }
        s->frame = g_frame;
        g_list[g_nlist++] = (uint16_t)si;
    }
    ++g_served;
    return block(s->blk);
}

/* One job per pool row: build, or (verify) check against a fresh build. */
static void prepare_band(const void* ctx, uint32_t row0, uint32_t row1)
{
    Job* jobs = (Job*)ctx;
    uint32_t i;
    for (i = row0; i < row1; ++i) {
        Job* j = &jobs[i];
        if (j->check)
            j->differed = blr_bgc_check(j->blk, j->tile, j->tinted);
        else
            blr_bgc_build(j->blk, j->tile, j->tinted);
    }
}

void blr_bgc_prepare(uint32_t nthreads)
{
    uint32_t i, n = 0;
    for (i = 0; i < g_nlist; ++i) {
        Slot* s = &g_slot[g_list[i]];
        Job* j;
        uint32_t check = !s->pending;
        if (check && g_mode != BLR_BGC_VERIFY)
            continue;
        if (!check) {
            s->pending = 0;
            ++g_built;
        }
        j = &g_jobs[n++];
        j->blk = block(s->blk);
        j->tile = s->addr;
        j->tinted = s->tinted;
        j->check = check;
        j->differed = 0;
    }
    g_nlist = 0;
    blr_pool_run(prepare_band, g_jobs, n, nthreads);
    for (i = 0; i < n; ++i)
        g_mismatches += g_jobs[i].differed;
}

void blr_bgc_end_frame(void)
{
    uint32_t b;
    g_last_calls = g_calls;
    g_last_served = g_served;
    g_last_built = g_built;
    g_calls = g_served = g_built = g_marked = 0;
    /* a list left without its prepare: its blocks stay marked, and are
     * listed again when next assigned */
    g_nlist = 0;
    ++g_frames;
    if (g_cool && g_mode != BLR_BGC_OFF) {
        ++g_frames_off;
        if (++g_run > g_longest)
            g_longest = g_run;
    } else {
        g_run = 0;
    }
    if (g_cool)
        --g_cool;
    if (++g_frame == 0) {                       /* wrapped: forget old stamps */
        g_frame = 1;
        for (b = 0; b < BLR_BGC_CAP && g_held; ++b)
            if (g_owner[b] != NO_OWNER)
                g_slot[g_owner[b]].frame = 0;
    }
}

void blr_bgc_dirty(uint32_t site)
{
    drop_all();
    g_cool = BLR_BGC_COOLDOWN;
    ++g_writes;
    if (site < BLR_BGC_SITES)
        ++g_site_writes[site];
}

void blr_bgc_unmap(const void* tile)
{
    uint32_t si = slot_of(tile);
    ++g_unmaps;
    if (!tile)
        return;
    g_seen[si] = 0;                             /* ask VirtualQuery again */
    if (g_slot[si].addr == (const uint32_t*)tile)
        drop_slot(si);
}

void blr_bgc_add_handed_back(uint32_t rows)
{
    InterlockedExchangeAdd(&g_handed_back, (LONG)rows);
}

void blr_bgc_stats(BlrBgcStats* out)
{
    uint32_t i;
    out->mode = g_mode;
    out->frames = g_frames;
    out->frames_off = g_frames_off;
    out->longest_off = g_longest;
    out->calls = g_last_calls;
    out->served = g_last_served;
    out->built = g_last_built;
    out->blocks = g_held;
    out->writes = g_writes;
    out->unmaps = g_unmaps;
    out->handed_back = (uint32_t)g_handed_back;
    out->mismatches = g_mismatches;
    for (i = 0; i < BLR_BGC_SITES; ++i)
        out->site_writes[i] = g_site_writes[i];
}

const uint32_t* blr_bgc_lookup(const void* tile)
{
    const Slot* s = &g_slot[slot_of(tile)];
    return tile && s->addr == (const uint32_t*)tile ? block(s->blk) : NULL;
}

void blr_bgc_reset(uint32_t mode)
{
    uint32_t i;
    drop_all();
    g_failed = 0;
    g_cool = g_run = 0;
    g_calls = g_served = g_built = g_marked = 0;
    g_last_calls = g_last_served = g_last_built = 0;
    g_frames = g_frames_off = g_longest = g_writes = g_unmaps = g_mismatches = 0;
    for (i = 0; i < BLR_BGC_SITES; ++i)
        g_site_writes[i] = 0;
    g_handed_back = 0;
    memset(g_seen, 0, sizeof g_seen);
    g_mode = BLR_BGC_OFF;
    blr_bgc_set_mode(mode);
}

#ifdef BLR_TEST_LIB
void blr_bgc_test_fail_alloc(int fail)
{
    drop_all();
    free(g_raw);
    g_raw = NULL;
    g_mem = NULL;
    g_test_fail_alloc = fail;
}
#endif
