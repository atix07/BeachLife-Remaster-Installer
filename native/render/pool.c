/* The fast-render worker pool. See pool.h for the contract.
 *
 * One pass = one generation. The caller publishes the job, sets `pending`
 * to the number of workers, bumps the generation counter and wakes every
 * worker with WakeByAddressAll; it runs band 0 itself, then sleeps on
 * `pending` until the last worker to finish wakes it with
 * WakeByAddressSingle.
 *
 * EVERY worker acknowledges every generation, including those with no band
 * in it (a pass with fewer bands than workers). So the next generation
 * cannot start while any worker is still between seeing the counter move and
 * reading the job: a worker never reads a later pass's job for an earlier
 * generation, and never sees two generations as one. (Counting only the
 * workers with a band, as the throwaway benchmark did, lets an idle worker
 * that wakes late read the NEXT pass's job, run a band of it, and then run
 * it again on seeing that generation: two decrements, and the caller returns
 * while a band is still being written.)
 *
 * Memory order: the job and `pending` are written before the interlocked
 * increment of the generation (a full barrier), and a worker reads the job
 * after a volatile read of the generation; MSVC's /volatile:ms (the default
 * on x86 and x64) gives volatile reads acquire semantics. A worker's band
 * writes are ordered before its interlocked decrement, which the caller's
 * volatile read of `pending` == 0 then sees.
 */
#if !defined(_M_IX86) && !defined(_M_X64)
#error "pool.c relies on MSVC /volatile:ms ordering on x86 / x64"
#endif

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include "config.h"
#include "pool.h"

static struct {
    BlrBandFn fn;
    const void* ctx;
    uint32_t rows, bands;
} g_job;

static volatile LONG g_gen;         /* bumped once per pass (and to stop) */
static volatile LONG g_pending;     /* workers yet to acknowledge g_gen */
static volatile LONG g_quit;
static LONG g_start_gen;            /* g_gen when the workers were created */
static HANDLE g_threads[BLR_POOL_MAX_WORKERS];
static uint32_t g_workers;

static void run_band(uint32_t i)
{
    uint32_t n = g_job.bands, rows = g_job.rows;
    uint32_t r0 = (uint32_t)((uint64_t)rows * i / n);
    uint32_t r1 = (uint32_t)((uint64_t)rows * (i + 1) / n);
    if (r0 < r1)
        g_job.fn(g_job.ctx, r0, r1);
}

static DWORD WINAPI worker(LPVOID param)
{
    uint32_t idx = (uint32_t)(uintptr_t)param;      /* 1 .. workers */
    LONG seen = g_start_gen;
    for (;;) {
        LONG g;
        while ((g = g_gen) == seen)
            WaitOnAddress(&g_gen, &seen, sizeof seen, INFINITE);
        seen = g;
        if (g_quit)
            return 0;
        if (idx < g_job.bands)
            run_band(idx);
        if (InterlockedDecrement(&g_pending) == 0)
            WakeByAddressSingle((PVOID)&g_pending);
    }
}

static void pool_stop(void)
{
    uint32_t i;
    if (g_workers == 0)
        return;
    g_quit = 1;
    InterlockedIncrement(&g_gen);
    WakeByAddressAll((PVOID)&g_gen);
    WaitForMultipleObjects(g_workers, g_threads, TRUE, INFINITE);
    for (i = 0; i < g_workers; ++i) {
        CloseHandle(g_threads[i]);
        g_threads[i] = NULL;
    }
    g_workers = 0;
    g_quit = 0;
}

int blr_pool_start(uint32_t workers)
{
    uint32_t i;
    pool_stop();
    if (workers > BLR_POOL_MAX_WORKERS)
        workers = BLR_POOL_MAX_WORKERS;
    g_start_gen = g_gen;
    for (i = 0; i < workers; ++i) {
        /* a small stack: a band calls a pixel loop and nothing else */
        HANDLE h = CreateThread(NULL, 64 * 1024, worker, (LPVOID)(uintptr_t)(i + 1),
                                STACK_SIZE_PARAM_IS_A_RESERVATION, NULL);
        if (!h) {
            pool_stop();
            return 0;
        }
        g_threads[i] = h;
        g_workers = i + 1;
    }
    return 1;
}

uint32_t blr_pool_workers(void)
{
    return g_workers;
}

uint32_t blr_pool_bands(uint32_t rows, uint32_t nthreads)
{
    uint32_t n = nthreads;
    if (rows == 0)
        return 0;
    if (n < 1)
        n = 1;
    if (n > g_workers + 1)
        n = g_workers + 1;
    if (n > rows)
        n = rows;
    return n;
}

void blr_pool_run(BlrBandFn fn, const void* ctx, uint32_t rows, uint32_t nthreads)
{
    uint32_t n = blr_pool_bands(rows, nthreads);
    LONG p;
    if (n == 0)
        return;
    if (n == 1) {
        fn(ctx, 0, rows);
        return;
    }
    g_job.fn = fn;
    g_job.ctx = ctx;
    g_job.rows = rows;
    g_job.bands = n;
    g_pending = (LONG)g_workers;
    InterlockedIncrement(&g_gen);
    WakeByAddressAll((PVOID)&g_gen);
    run_band(0);
    while ((p = g_pending) != 0)
        WaitOnAddress(&g_pending, &p, sizeof p, INFINITE);
}

/* The physical cores of this process's CPUs, as masks of logical CPUs (SMT
 * siblings share a mask). Filled into cores[]; returns how many. 0 when the
 * query fails, and the caller then treats every CPU as a core of its own. */
static uint32_t core_masks(DWORD_PTR* cores, uint32_t max)
{
    DWORD len = 0;
    SYSTEM_LOGICAL_PROCESSOR_INFORMATION* info;
    uint32_t n = 0, i, count;
    GetLogicalProcessorInformation(NULL, &len);
    if (GetLastError() != ERROR_INSUFFICIENT_BUFFER || !len)
        return 0;
    info = (SYSTEM_LOGICAL_PROCESSOR_INFORMATION*)HeapAlloc(GetProcessHeap(), 0, len);
    if (!info)
        return 0;
    if (GetLogicalProcessorInformation(info, &len)) {
        count = len / sizeof *info;
        for (i = 0; i < count && n < max; ++i)
            if (info[i].Relationship == RelationProcessorCore)
                cores[n++] = info[i].ProcessorMask;
    }
    HeapFree(GetProcessHeap(), 0, info);
    return n;
}

/* Scheme: the caller on main_cpu; EVERY worker gets the same multi-CPU mask,
 * config.c's blr_worker_mask: the process's CPUs minus main_cpu, and minus
 * its SMT sibling(s) (they share the caller's execution units) when at least
 * 2 CPUs remain after that; main_cpu alone when nothing else is left (one
 * CPU). Never one CPU per worker: a worker pinned to a CPU that another
 * thread holds waits out that thread's quantum, and every pass waits for its
 * slowest worker. */
void blr_pool_set_affinity(uint32_t main_cpu)
{
    DWORD_PTR proc, sys, main_bit, others, sib = 0;
    DWORD_PTR cores[64];
    uint32_t i, c, ncores;
    if (main_cpu >= sizeof(DWORD_PTR) * 8)
        return;
    if (!GetProcessAffinityMask(GetCurrentProcess(), &proc, &sys))
        return;
    main_bit = (DWORD_PTR)1 << main_cpu;
    if (!(proc & main_bit))
        return;
    SetThreadAffinityMask(GetCurrentThread(), main_bit);
    ncores = core_masks(cores, 64);
    for (c = 0; c < ncores; ++c)
        if (cores[c] & main_bit)
            sib = cores[c] & ~main_bit;
    others = (DWORD_PTR)blr_worker_mask(proc, main_cpu, sib);
    for (i = 0; i < g_workers; ++i)
        SetThreadAffinityMask(g_threads[i], others);
}

/* The process's affinity mask, or 0 when the query fails. */
static DWORD_PTR process_mask(void)
{
    DWORD_PTR proc, sys;
    if (!GetProcessAffinityMask(GetCurrentProcess(), &proc, &sys))
        return 0;
    return proc;
}

uint32_t blr_pool_cpus(void)
{
    DWORD_PTR proc = process_mask();
    SYSTEM_INFO si;
    if (proc)
        return blr_cpu_count(proc);
    GetSystemInfo(&si);
    return si.dwNumberOfProcessors;
}

void blr_pool_pin_main(void)
{
    blr_pool_set_affinity(blr_lowest_cpu(process_mask()));
}
