/* The light queue. See lightqueue.h for the contract. */
#include <intrin.h>

#include "lightqueue.h"
#include "config.h"
#include "pool.h"

int blr_lq_push(BlrLightQueue* q, const BlrStampArgs* a, uint32_t kind)
{
    if (q->n >= q->cap)
        return 0;
    if (q->n && (q->e[0].a.lm != a->lm || q->e[0].a.stride != a->stride))
        return 0;
    q->e[q->n].a = *a;
    q->e[q->n].kind = kind;
    q->n++;
    return 1;
}

int blr_lq_rows_span(const BlrLightQueue* q, int64_t* first, int64_t* end)
{
    int64_t lo = INT64_MAX, hi = INT64_MIN, f, e;
    uint32_t i;
    for (i = 0; i < q->n; ++i) {
        if (!blr_stamp_rows_span(&q->e[i].a, q->e[i].kind, &f, &e))
            continue;
        if (f < lo)
            lo = f;
        if (e > hi)
            hi = e;
    }
    if (hi <= lo)
        return 0;
    *first = lo;
    *end = hi;
    return 1;
}

uint32_t blr_lq_pixels(const BlrLightQueue* q)
{
    uint64_t total = 0;
    uint32_t i;
    for (i = 0; i < q->n; ++i) {
        const BlrStampArgs* a = &q->e[i].a;
        int64_t f, e;
        /* the zoom 0/1 span's length is the drawn-row count, for either kind */
        if (a->w > 0 && blr_stamp_rows_span(a, BLR_STAMP_Z01, &f, &e))
            total += (uint64_t)(e - f) * (uint32_t)a->w;
    }
    return total > 0xFFFFFFFFull ? 0xFFFFFFFFu : (uint32_t)total;
}

int blr_lq_banding_safe(const BlrLightQueue* q)
{
    int64_t first, end;
    int32_t stride;
    if (!q->n)
        return 1;
    stride = q->e[0].a.stride;                  /* the same in every entry */
    if (stride <= 0)
        return 0;
    if (!blr_lq_rows_span(q, &first, &end))
        return 1;                               /* draws nothing */
    /* Row offsets as the kernels compare them: signed 32-bit. Bounding the
     * rows by 2^31 / 2^32 first keeps the products in 64 bits. */
    if (first < -0x40000000ll || end > 0x40000000ll)
        return 0;
    return first * stride >= INT32_MIN && end * stride <= INT32_MAX;
}

uint32_t blr_lq_apply_rows(const BlrLightQueue* q, int32_t y0, int32_t y1)
{
    uint32_t i, refused = 0;
    for (i = 0; i < q->n; ++i) {
        const BlrLightEntry* e = &q->e[i];
        refused += e->kind == BLR_STAMP_Z2 ? blr_stamp2_rows(&e->a, y0, y1)
                                           : blr_stamp01_rows(&e->a, y0, y1);
    }
    return refused;
}

static void apply_one(const BlrStampArgs* a, uint32_t kind)
{
    if (kind == BLR_STAMP_Z2)
        blr_stamp2(a);
    else
        blr_stamp01(a);
}

/* Every stamp whole, in order, on this thread: the original's own order. */
static void apply_sequential(const BlrLightQueue* q)
{
    uint32_t i;
    for (i = 0; i < q->n; ++i)
        apply_one(&q->e[i].a, q->e[i].kind);
}

typedef struct {
    const BlrLightQueue* q;
    int64_t first;
    volatile long refused;      /* summed by the bands */
} LqJob;

static void lq_band(const void* ctx, uint32_t row0, uint32_t row1)
{
    LqJob* j = (LqJob*)ctx;
    uint32_t refused = blr_lq_apply_rows(j->q, (int32_t)(j->first + row0),
                                         (int32_t)(j->first + row1));
    if (refused)
        _InterlockedExchangeAdd(&j->refused, 1);
}

uint32_t blr_lq_flush(BlrLightQueue* q, uint32_t nthreads)
{
    int64_t first, end;
    uint32_t threads = 1;
    if (!q->n)
        return 0;
    if (!blr_lq_banding_safe(q) || !blr_lq_rows_span(q, &first, &end)) {
        apply_sequential(q);
    } else {
        threads = blr_pool_bands((uint32_t)(end - first),
                                 blr_threads_for(blr_lq_pixels(q), nthreads));
        if (threads <= 1) {
            threads = 1;
            apply_sequential(q);
        } else {
            LqJob job;
            job.q = q;
            job.first = first;
            job.refused = 0;
            blr_pool_run(lq_band, &job, (uint32_t)(end - first), threads);
            if (job.refused)
                apply_sequential(q);    /* a stamp wrote outside its rows */
        }
    }
    q->n = 0;
    return threads;
}

void blr_lq_submit(BlrLightQueue* q, const BlrStampArgs* a, uint32_t kind,
                   uint32_t nthreads)
{
    if (!blr_lq_push(q, a, kind)) {
        blr_lq_flush(q, nthreads);
        if (!blr_lq_push(q, a, kind))
            apply_one(a, kind);         /* no room at all: now, whole */
    }
    q->stats.queued++;
}

uint32_t blr_lq_sync(BlrLightQueue* q, uint32_t nthreads)
{
    if (q->n)
        q->stats.sync_flushes++;
    return blr_lq_flush(q, nthreads);
}

uint32_t blr_lq_late(BlrLightQueue* q, uint32_t nthreads)
{
    if (!q->n)
        return 0;
    q->stats.late_applied += q->n;
    return blr_lq_flush(q, nthreads);
}

uint32_t blr_lq_end_frame(BlrLightQueue* q, uint32_t nthreads, BlrLightStats* out)
{
    uint32_t threads;
    q->stats.final_applied = q->n;
    threads = blr_lq_flush(q, nthreads);
    if (out)
        *out = q->stats;
    q->stats.queued = 0;
    q->stats.sync_flushes = 0;
    q->stats.final_applied = 0;
    q->stats.late_applied = 0;
    return threads;
}
