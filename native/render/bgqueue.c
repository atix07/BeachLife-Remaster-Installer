/* The background-copy queue. See bgqueue.h for the contract. */
#include "bgqueue.h"
#include "bgcache.h"
#include "config.h"
#include "pool.h"

/* A call's output rows: how many, and the first destination row. */
static uint32_t entry_rows(const BlrBgEntry* e)
{
    return e->kind ? blr_bg1_rows_total(&e->a) : blr_bg_rows_total(&e->a);
}

static uint64_t entry_base(const BlrBgEntry* e)
{
    return e->kind ? e->a.dy : e->a.dy >> 1;
}

int blr_bgq_push(BlrBgQueue* q, const BlrBgArgs* a, const BlrColours* c,
                 uint32_t kind)
{
    if (q->n >= q->cap)
        return 0;
    if (q->n && (q->e[0].a.dst != a->dst || q->e[0].a.dstride != a->dstride))
        return 0;
    q->e[q->n].a = *a;
    q->e[q->n].c = *c;
    q->e[q->n].kind = kind;
    q->e[q->n].blk = NULL;
    q->n++;
    return 1;
}

/* Output rows [r0, r1) of one queued call, by the path its kind, its block
 * and the cache's mode and sea flag give it (bgqueue.h). Both only change
 * between runs of the queue, on the main thread. */
static void run_entry(const BlrBgEntry* e, uint32_t r0, uint32_t r1)
{
    const BlrBgArgs* a = &e->a;
    uint32_t handed;
    if (e->kind) {
        if (!a->table || !blr_bgc_sea() || blr_bgc_mode() == BLR_BGC_OFF) {
            blr_bg1_rows(a, &e->c, r0, r1, blr_bg1_stale_before(a, &e->c, r0));
            return;
        }
        handed = blr_bg1_sea_rows(a, &e->c, r0, r1);
    } else if (e->blk) {
        handed = blr_bgc_rows(a, &e->c, e->blk, r0, r1);
    } else {
        blr_bg_rows(a, &e->c, r0, r1, blr_bg_stale_before(a, &e->c, r0));
        return;
    }
    if (handed)
        blr_bgc_add_handed_back(handed);
}

int blr_bgq_rows_span(const BlrBgQueue* q, uint32_t* first, uint32_t* end)
{
    uint64_t lo = ~0ull, hi = 0;
    uint32_t i;
    for (i = 0; i < q->n; ++i) {
        uint32_t rows = entry_rows(&q->e[i]);
        uint64_t base = entry_base(&q->e[i]);
        if (!rows)
            continue;
        if (base < lo)
            lo = base;
        if (base + rows > hi)
            hi = base + rows;
    }
    if (hi <= lo)
        return 0;
    *first = (uint32_t)lo;
    *end = (uint32_t)hi;
    return 1;
}

uint32_t blr_bgq_pixels(const BlrBgQueue* q)
{
    uint64_t total = 0;
    uint32_t i;
    for (i = 0; i < q->n; ++i) {
        const BlrBgEntry* e = &q->e[i];
        uint64_t per_row = e->kind ? (e->a.w & 0xFFFF) : ((e->a.w + 1) >> 1);
        total += (uint64_t)entry_rows(e) * per_row;
    }
    return total > 0xFFFFFFFFull ? 0xFFFFFFFFu : (uint32_t)total;
}

int blr_bgq_banding_safe(const BlrBgQueue* q)
{
    uint32_t i;
    for (i = 0; i < q->n; ++i) {
        const BlrBgEntry* e = &q->e[i];
        uint64_t used, rows = entry_rows(e);
        if (!rows)
            continue;                               /* writes nothing */
        if (e->a.dstride == 0)
            return 0;
        if (e->kind) {
            if ((e->a.w & 0xFFFF) == 0)
                continue;                           /* no pixels */
            used = (uint64_t)e->a.dx + (e->a.w & 0xFFFF);
        } else {
            if (e->a.w == 0)
                continue;
            used = (uint64_t)(e->a.dx >> 1) + ((e->a.w + 1) >> 1);
        }
        if (used > e->a.dstride)
            return 0;
        if ((entry_base(e) + rows) * e->a.dstride > 0x40000000ull)
            return 0;
    }
    return 1;
}

void blr_bgq_flush_rows(const BlrBgQueue* q, uint32_t y0, uint32_t y1)
{
    uint32_t i;
    for (i = 0; i < q->n; ++i) {
        const BlrBgEntry* e = &q->e[i];
        uint64_t base = entry_base(e), total = entry_rows(e);
        uint64_t lo = y0 > base ? y0 : base;            /* destination rows */
        uint64_t hi = y1 < base + total ? y1 : base + total;
        if (lo >= hi)
            continue;
        run_entry(e, (uint32_t)(lo - base), (uint32_t)(hi - base));
    }
}

typedef struct {
    const BlrBgQueue* q;
    uint32_t first;
} BgqJob;

static void bgq_band(const void* ctx, uint32_t row0, uint32_t row1)
{
    const BgqJob* j = (const BgqJob*)ctx;
    blr_bgq_flush_rows(j->q, j->first + row0, j->first + row1);
}

/* Every call whole, in order, on this thread: the original's own order. */
static void flush_sequential(const BlrBgQueue* q)
{
    uint32_t i;
    for (i = 0; i < q->n; ++i)
        run_entry(&q->e[i], 0, entry_rows(&q->e[i]));
}

void blr_bgq_flush(BlrBgQueue* q, uint32_t nthreads)
{
    uint32_t first, end;
    /* first, the blocks the queued calls were given (bgcache.h): nothing
     * may read a block before it is built */
    blr_bgc_prepare(nthreads);
    if (!q->n)
        return;
    if (!blr_bgq_banding_safe(q)) {
        flush_sequential(q);
    } else if (blr_bgq_rows_span(q, &first, &end)) {
        BgqJob job;
        job.q = q;
        job.first = first;
        blr_pool_run(bgq_band, &job, end - first,
                     blr_threads_for(blr_bgq_pixels(q), nthreads));
    }
    q->n = 0;
}

BlrBgEntry* blr_bgq_submit(BlrBgQueue* q, const BlrBgArgs* a, const BlrColours* c,
                           uint32_t kind, uint32_t nthreads)
{
    if (!blr_bgq_push(q, a, c, kind)) {
        blr_bgq_flush(q, nthreads);
        if (!blr_bgq_push(q, a, c, kind))
            return NULL;
    }
    return &q->e[q->n - 1];
}

void blr_bgq_submit_cached(BlrBgQueue* q, const BlrBgArgs* a, const BlrColours* c,
                           uint32_t nthreads)
{
    BlrBgEntry* e = blr_bgq_submit(q, a, c, BLR_BG_HALVING, nthreads);
    if (e)
        e->blk = blr_bgc_assign(&e->a);
}

void blr_bgq_dirty(BlrBgQueue* q, uint32_t site, uint32_t nthreads)
{
    blr_bgq_flush(q, nthreads);
    blr_bgc_dirty(site);
}

void blr_bgq_unmap(BlrBgQueue* q, const void* tile, uint32_t nthreads)
{
    blr_bgq_flush(q, nthreads);
    blr_bgc_unmap(tile);
}
