/* The fast-render worker pool: one pass split into bands of whole rows,
 * band 0 on the calling thread and band i on worker i.
 *
 * Persistent threads that sleep in WaitOnAddress between passes (no CPU
 * while idle; Windows 8+, link synchronization.lib). One caller at a time:
 * the game's main thread. Nothing about a pass is kept between calls, so
 * sizes and pointers may change from one call to the next (a resolution
 * switch).
 *
 * docs/superpowers/specs/2026-12-06-fast-render-design.md, "Threads";
 * docs/reference/render.md.
 */
#ifndef BLR_POOL_H
#define BLR_POOL_H

#include <stdint.h>

/* The most workers the pool holds; blr_pool_start clamps to it. With the
 * calling thread that is 9 threads, above the DLL's own cap of 8. */
#define BLR_POOL_MAX_WORKERS 8

/* Starts `workers` threads (clamped to BLR_POOL_MAX_WORKERS), each asleep in
 * WaitOnAddress. A pool that is already running is stopped first (its
 * threads exit and are joined). Returns 1 on success, 0 on failure, in
 * which case the pool is left at 0 workers. 0 workers is a success: every
 * pass then runs whole on the calling thread. */
int blr_pool_start(uint32_t workers);

uint32_t blr_pool_workers(void);

/* A band: rows [row0, row1) of a pass described by ctx. */
typedef void (*BlrBandFn)(const void* ctx, uint32_t row0, uint32_t row1);

/* The bands blr_pool_run(fn, ctx, rows, nthreads) runs: nthreads clamped
 * to [1, workers + 1] and to rows; 0 when rows is 0. */
uint32_t blr_pool_bands(uint32_t rows, uint32_t nthreads);

/* Runs fn over rows [0, rows) in n bands, n = blr_pool_bands(rows,
 * nthreads), nthreads clamped to [1, workers + 1] and to rows: band i of n
 * covers rows rows*i/n .. rows*(i+1)/n. The calling thread runs band 0; the
 * call returns after every band is done. rows == 0 runs nothing. */
void blr_pool_run(BlrBandFn fn, const void* ctx, uint32_t rows, uint32_t nthreads);

/* NOTE: every pass wakes EVERY worker (each acknowledges every generation,
 * even with no band), so start the pool with exactly the worker count that
 * will be used and always run passes at nthreads = workers + 1; fewer bands
 * than that still costs a wake-up of every idle worker.
 *
 * Pins the calling thread to CPU `main_cpu` and gives EVERY worker the same
 * multi-CPU mask, config.c's blr_worker_mask: the process's CPUs minus
 * main_cpu, and minus its SMT sibling(s) (GetLogicalProcessorInformation)
 * when at least 2 CPUs remain after that; main_cpu alone when nothing else
 * is left. Workers are never pinned one CPU each (a pinned worker stalls
 * every pass when another thread holds its CPU). Uses only
 * SetThreadAffinityMask (and reads the process's mask); does nothing when
 * main_cpu is not one of the process's CPUs. */
void blr_pool_set_affinity(uint32_t main_cpu);

/* The CPUs in the process's affinity mask (dwNumberOfProcessors when the
 * query fails): what Threads=auto is sized from. */
uint32_t blr_pool_cpus(void);

/* blr_pool_set_affinity on the lowest CPU of the process's affinity mask:
 * CPU 0 unless the process may not use it. blr_init's call. */
void blr_pool_pin_main(void);

#endif
