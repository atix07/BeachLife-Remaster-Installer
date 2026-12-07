/* BeachLifeRender's settings logic: pure, no Windows calls, compiled into
 * both the 32-bit DLL and the x64 test library.
 *
 * docs/superpowers/specs/2026-12-06-fast-render-design.md, "Settings". */
#ifndef BLR_CONFIG_H
#define BLR_CONFIG_H

#include <stdint.h>

#define BLR_ABI 8
#define BLR_BGQ_CAP 4096                /* queued background-copy calls */
#define BLR_LIGHTQ_CAP 2048             /* queued night-light stamps */
#define BLR_MAX_THREADS 8

/* `[Render] Threads` as the number of WORKER threads to start, or -1 for
 * off (the game keeps its original code). The value is first cut at its
 * first ';' (GetPrivateProfileString keeps an inline comment) and trimmed.
 *   NULL, empty, "auto", anything unparsable (including negatives):
 *       min(logical - 1, BLR_MAX_THREADS - 1), never below 0, `logical`
 *       taken as at most 32;
 *   "off" in any case, with surrounding spaces, tabs, CR or LF: -1;
 *   a plain integer n: a TOTAL thread count, workers = clamp(n, 1, 8) - 1
 *       (0 means one thread, 0 workers).
 * `logical` is the CPU count of the process's affinity mask (blr_cpu_count,
 * pool.c's blr_pool_cpus), so a process restricted to 1 CPU gets 0. */
int blr_parse_threads(const char* value, uint32_t logical);

/* `[Render] BackgroundCache` as the background cache's mode (bgcache.h): cut
 * at its first ';' and trimmed as Threads, then, in any case, "off" ->
 * BLR_BGC_OFF (0), "verify" -> BLR_BGC_VERIFY (2), anything else (NULL,
 * empty, "on", junk) -> BLR_BGC_ON (1), the default. */
int blr_parse_bgcache(const char* value);

/* `[Render] BackgroundCacheSea` as the zoom 0/1 sea path's flag (bgcache.h):
 * cut at its first ';' and trimmed as Threads, then 1 only for "on" in any
 * case. Anything else (NULL, empty, "off", "1", "yes", junk) is 0, the
 * default: the opposite default to BackgroundCache, on purpose. */
int blr_parse_bgcache_sea(const char* value);

/* The CPUs in an affinity mask (its set bits), and the lowest of them (its
 * lowest set bit; 0 for an empty mask). The main thread goes on the lowest
 * CPU the process may use, which is not CPU 0 when a tool such as Process
 * Lasso or `start /affinity` has taken that away. */
uint32_t blr_cpu_count(uint64_t mask);
uint32_t blr_lowest_cpu(uint64_t mask);

/* The mask every worker gets (pool.c's blr_pool_set_affinity): the process's
 * CPUs `proc` minus main_cpu, and minus main_cpu's SMT sibling(s) `sib` only
 * when at least 2 CPUs remain after that (with 3 CPUs, dropping the sibling
 * would leave every worker on one CPU); main_cpu alone when nothing else is
 * left (a single CPU). */
uint64_t blr_worker_mask(uint64_t proc, uint32_t main_cpu, uint64_t sib);

/* Jobs under this many output pixels run on the calling thread. Measured in
 * game (2560x1440, zoom 2, 16 logical CPUs): the background copy is called
 * once per 128x128 source tile, ~900 times a frame, each call a ~64x64 block;
 * a pool pass per call (wake, wait for every worker) cost more than the work:
 * render median 22.5 ms with the pool against 13.4 ms with Threads=off. The
 * full-screen conversion (1920x1080 and up, >= 2 million pixels) stays
 * parallel. */
#define BLR_MIN_PARALLEL_PIXELS 65536u

/* The thread count for a job of `pixels` output pixels when the pool has
 * `nthreads` in total: 1 below BLR_MIN_PARALLEL_PIXELS, else `nthreads`. */
uint32_t blr_threads_for(uint32_t pixels, uint32_t nthreads);

/* The threads blr_convert (the zoom 1/2 conversion, which has no gate) runs
 * on: 1 when pitch < 2 * width bytes (computed without overflow): the output
 * rows overlap, which the original handles top-down without faulting, and
 * bands would change the bytes; else blr_threads_for(width * rows,
 * nthreads). */
uint32_t blr_conv_threads(uint32_t width, uint32_t rows, uint32_t pitch,
                          uint32_t nthreads);

/* 1 only for BLR_ABI (2: blr_init takes the flush slot too; 3: and more_out,
 * the zoom 0/1 copy, the zoom-0 conversion and the two hazes; 4: and
 * night_out, the two light-map stamps and the light flushes; 5: and
 * ground_out, the background cache's dirty and unmap hooks; 6: and
 * sprite_out, the zoom-2 sprite blitter; 7: and unlit_out, the two
 * LightEffects-off conversions; 8: and sprite01_out, the two zoom 0/1 sprite
 * blitters). */
int blr_abi_ok(uint32_t abi);

/* The most rows (work rows at zoom 0) a conversion hook accepts. The game
 * computes them as H - 88 (halved at zoom 0) in unsigned arithmetic, so a
 * screen under 88 rows high gives ~2^32 (~2^31): the original then runs off
 * its buffers and faults, and the hook leaves it to the original code. */
#define BLR_MAX_ROWS 0x8000u

/* The version-3 conversion hooks' preconditions: 1 when the hook may run the
 * pass, 0 when it must return 0 and let the exe run its own code (the
 * original never ends on a zero or odd size, and a pitch shorter than a row
 * makes the output rows overlap, so the result would depend on the bands).
 *   blr_haze_ok, the zoom 1/2 haze: width even and nonzero, rows 1 ..
 *       BLR_MAX_ROWS, pitch >= 2 * width (bytes);
 *   blr_zoom0_ok, the zoom-0 conversion and the zoom-0 haze: halfw nonzero,
 *       rows 1 .. BLR_MAX_ROWS, pitch >= 4 * halfw.
 * Products are computed in 64 bits: no overflow. */
int blr_haze_ok(uint32_t width, uint32_t rows, uint32_t pitch);
int blr_zoom0_ok(uint32_t halfw, uint32_t rows, uint32_t pitch);

/* The zoom 1/2 unlit conversion's gate (blr_convertu, interface version 7):
 * width even and nonzero, rows 1 .. BLR_MAX_ROWS. The original never ends on
 * an odd or zero width (its pair loop steps ecx by 2 from -width to 0) or on
 * zero rows, so there is nothing to match: the hook returns 0 and the exe
 * runs its own code. No pitch condition: overlapping rows run on one thread
 * (blr_conv_threads), as blr_convert's. The zoom-0 unlit hook uses
 * blr_zoom0_ok, as blr_convert0. */
int blr_convu_ok(uint32_t width, uint32_t rows);

/* per_row * rows, saturated at 2^32 - 1: the pixel count a hook hands
 * blr_threads_for. */
uint32_t blr_out_pixels(uint32_t per_row, uint32_t rows);

#define BLR_INI_NAME "BeachLifeRender.ini"

/* The settings file's path: `module_path` (its first n chars, the process's
 * exe) with the file name replaced by BLR_INI_NAME, NUL-terminated, into
 * `out` (cap bytes). 0, writing nothing past out[0], when it would not fit:
 * the caller then uses the defaults ("auto"). */
int blr_ini_path(char* out, uint32_t cap, const char* module_path, uint32_t n);

#endif
