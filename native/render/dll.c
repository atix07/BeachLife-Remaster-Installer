/* BeachLifeRender.dll: the entry points the patched exe's stubs call.
 *
 * DllMain does nothing but DisableThreadLibraryCalls: no threads, no file
 * access, nothing under the loader lock. Everything happens in blr_init,
 * which the exe's stub calls after LoadLibraryA returns.
 *
 * The exe's colour globals are read at call time from their absolute
 * addresses (the DLL only ever loads into BeachLife.exe, whose image base is
 * fixed at 0x00400000). Nothing here writes to the exe.
 *
 * Interface version 3 (blr_init): hooks_out[0] the zoom-2 background copy,
 * hooks_out[1] the conversion, *flush_out the queue's flush, and more_out[0]
 * the zoom 0/1 background copy, [1] the zoom-0 conversion, [2] the zoom 1/2
 * heat haze, [3] the zoom-0 haze. The three version-3 conversion hooks
 * return 1 when they ran the pass, or 0, writing nothing, when a
 * precondition fails (config.h: blr_haze_ok / blr_zoom0_ok): the exe's thunk
 * then runs the original code.
 *
 * Interface version 4 adds night_out: [0] the zoom-2 light-map stamp
 * (0x004073A0), [1] the zoom 0/1 stamp (0x00407110), [2] the end-of-frame
 * light flush (at the world draw's last call, 0x0043C9D2), [3] the light
 * sync (before the light map's two order-dependent writers, 0x0040895E and
 * 0x0045F69A). The stamp hooks only queue (lightqueue.h); the two flushes
 * apply the queue. They are one group: blr_init sets all four or none, and
 * an A/B tool toggles all four together. The frame's light counters are
 * published in blr_light_stats, a DATA export that tools read from outside
 * (installer/scripts/probe_light_stats.py); nothing in the exe reads them.
 * As a safety net, the hooks of the passes that read or clear the light map
 * apply any stamps still queued first (light_before_reader).
 *
 * Interface version 5 adds ground_out, the zoom-2 background cache's hooks
 * (bgcache.h): [0] blr_bg_dirty, called before each call of a function that
 * writes ground-tile pixels (thirteen sites), [1] blr_bg_unmap, before each
 * call of the unmap function (0x0049EF40). Both get the exe's saved frame
 * (BlrHookFrame). blr_init sets both or neither. blr_bg_copy gives each
 * queued call its tile's block; the zoom 0/1 copy computes its sea from the
 * tile (bgqueue.h) only with [Render] BackgroundCacheSea=on (off by
 * default). [Render] BackgroundCache picks the mode; the cache's
 * counters are published in blr_bg_cache_stats each frame and a tool may
 * switch the mode through blr_bg_cache_ctl (DATA exports; nothing in the exe
 * reads them).
 *
 * Interface version 6 adds sprite_out: [0] blr_sprite2, the zoom-2 sprite
 * blitter (0x00405B20, its one call at 0x004089B9), with the original's 14
 * cdecl arguments; the caller pops them. It draws at once, on the calling
 * thread (no queue), reading the two colour masks at every call. Nothing
 * else changes, but a version-5 exe passes no sprite_out, so it is declined
 * like any other ABI.
 *
 * Interface version 7 adds unlit_out, the two conversions with
 * `[Video] LightEffects` off: [0] blr_convertu (zoom 1/2, 0x004104D0's
 * loops, site 0x00410538), [1] blr_convert0u (zoom 0, the loops inline in
 * 0x0040F820, site 0x0040F8F7). Both are version-3-style hooks: 7 cdecl
 * arguments (dst, pitch, src, lut, width or halfW, rows, is555), returning
 * 1 when they ran the pass or 0, writing nothing, when their gate fails.
 * A version-6 exe passes no unlit_out and is declined.
 *
 * Interface version 8 adds sprite01_out, the zoom 0/1 sprite blitters, each
 * with the original's 14 cdecl arguments (the caller pops them), drawing at
 * once on the calling thread like blr_sprite2: [0] blr_sprite01
 * (0x00403F60, every type-3 sprite, its one call at 0x00408A5F), [1]
 * blr_sprite01k (0x00402880, the same with keylines, its one call at
 * 0x00408A10). Both read the colour masks, and blr_sprite01k the keyline
 * dword, at every call. A version-7 exe passes no sprite01_out and is
 * declined.
 *
 * No MMX: the exe's haze and zoom-0 hooks resume past the original loops'
 * `emms`, so nothing here may leave the FPU in MMX state. The code is plain
 * C built with /arch:SSE2; tests/test_render_dll_build.py scans the DLL.
 *
 * docs/superpowers/specs/2026-12-06-fast-render-design.md,
 * docs/superpowers/specs/2026-12-06-background-cache-design.md. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include "config.h"
#include "bgcache.h"
#include "bgqueue.h"
#include "kernels.h"
#include "lightqueue.h"
#include "pool.h"

/* What the exe's frame thunks pass (version 5): pushfd then pushad left the
 * eight registers in pushad's order, then the flags; above them the hooked
 * call's return address (call site + 5) and its stack arguments. */
typedef struct {
    uint32_t edi, esi, ebp, esp, ebx, edx, ecx, eax, eflags, ret, args[1];
} BlrHookFrame;

/* The dirty hook's sites, as their return addresses (call site + 5), in site
 * order: blr_bg_dirty's site index (bgcache.h BLR_BGC_SITES). */
static const uint32_t DIRTY_RET[BLR_BGC_SITES] = {
    0x00414461u, 0x004151E6u, 0x004151F7u, 0x00414C03u, 0x00415883u,
    0x00415861u, 0x004324E4u, 0x00432552u, 0x0043258Bu, 0x00432602u,
    0x0041A123u, 0x00418AEDu, 0x0041F2AFu};

#define VA_MASK_HALF  0x005881CEu
#define VA_MASK_QUART 0x005881CCu
#define VA_TINT_1C    0x0058881Cu
#define VA_TINT_1E    0x0058881Eu
#define VA_TINT_1A    0x0058881Au
#define VA_KEYLINE    0x005881D4u       /* 0x00402880's keyline colour, low word */

/* Threads used per pass: workers + 1 (the pool wakes every worker anyway). */
static uint32_t g_nthreads = 1;

/* The queued background-copy calls (phase 2): static, no allocation. */
static BlrBgEntry g_entries[BLR_BGQ_CAP];
static BlrBgQueue g_queue = { g_entries, 0, BLR_BGQ_CAP };

/* The queued night-light stamps (version 4): static, no allocation. */
static BlrLightEntry g_light[BLR_LIGHTQ_CAP];
static BlrLightQueue g_lq = { g_light, 0, BLR_LIGHTQ_CAP, { 0, 0, 0 } };

/* The last completed frame's light counters (stamps queued, sync flushes
 * that found stamps, stamps the end-of-frame flush applied, stamps a light
 * reader's entry flush applied), written by blr_light_end_frame on the
 * game's main thread. Exported as DATA (BeachLifeRender.def) for
 * probe_light_stats.py. */
BlrLightStats blr_light_stats;

/* The background cache's counters (bgcache.h BlrBgcStats), published at the
 * end of every frame (blr_bg_flush), and its switch: blr_init sets it to the
 * INI's mode; a development tool may write BLR_BGC_OFF / ON / VERIFY into it,
 * applied at the end of the next frame. Exported as DATA. */
BlrBgcStats blr_bg_cache_stats;
volatile uint32_t blr_bg_cache_ctl;
static uint32_t g_ctl_applied;          /* the switch's value last applied */

/* The safety net, first thing in every hook whose pass reads the light map
 * (blr_convert, blr_convert0) or clears it once the hook has returned
 * (blr_haze0: the exe's clear past its resume point): stamps still queued
 * are applied now, in the original's order relative to that pass. In game
 * the end-of-frame flush has emptied the queue, so this is one test. (The
 * zoom 1/2 haze and the background copies never touch the light map.) */
static void light_before_reader(void)
{
    if (g_lq.n)
        blr_lq_late(&g_lq, g_nthreads);
}

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH)
        DisableThreadLibraryCalls(inst);
    return TRUE;
}

static void read_colours(BlrColours* c)
{
    c->mask_half = *(const volatile uint16_t*)VA_MASK_HALF;
    c->mask_quart = *(const volatile uint16_t*)VA_MASK_QUART;
    c->tint_1c = *(const volatile uint32_t*)VA_TINT_1C;
    c->tint_1e = *(const volatile uint16_t*)VA_TINT_1E;
    c->tint_1a = *(const volatile uint16_t*)VA_TINT_1A;
}

void __cdecl blr_bg_copy(const uint32_t* src, uint32_t sstride, uint32_t* dst,
                         uint32_t dstride, uint32_t sx, uint32_t sy,
                         uint32_t dx, uint32_t dy, uint32_t w, uint32_t h,
                         const uint8_t* table)
{
    BlrBgArgs a;
    BlrColours c;
    a.src = src;
    a.sstride = sstride;
    a.dst = dst;
    a.dstride = dstride;
    a.sx = sx;
    a.sy = sy;
    a.dx = dx;
    a.dy = dy;
    a.w = w;
    a.h = h;
    a.table = table;
    read_colours(&c);
    /* queued, then given its tile's block (NULL: today's path) */
    blr_bgq_submit_cached(&g_queue, &a, &c, g_nthreads);
}

/* The zoom 0/1 copy (0x00401550, site 0x0040C533): queued as kind 1 in the
 * same queue, run by the same flush. */
void __cdecl blr_bg1_copy(const uint32_t* src, uint32_t sstride, uint32_t* dst,
                          uint32_t dstride, uint32_t sx, uint32_t sy,
                          uint32_t dx, uint32_t dy, uint32_t w, uint32_t h,
                          const uint8_t* table)
{
    BlrBgArgs a;
    BlrColours c;
    a.src = src;
    a.sstride = sstride;
    a.dst = dst;
    a.dstride = dstride;
    a.sx = sx;
    a.sy = sy;
    a.dx = dx;
    a.dy = dy;
    a.w = w;
    a.h = h;
    a.table = table;
    read_colours(&c);
    blr_bgq_submit(&g_queue, &a, &c, BLR_BG_1TO1, g_nthreads);
}

/* The end of the background: the exe calls it once after the tile loop. In
 * order: the marked blocks are built (blr_bgc_prepare, blr_bgq_flush's first
 * step), the queue runs and empties, a new value in blr_bg_cache_ctl is
 * applied (the queue has run, so no queued call holds a block), the cache's
 * frame ends and its counters are published. */
void __cdecl blr_bg_flush(void)
{
    uint32_t want;
    blr_bgq_flush(&g_queue, g_nthreads);
    want = blr_bg_cache_ctl;
    if (want != g_ctl_applied) {
        g_ctl_applied = want;
        blr_bgc_set_mode(want);
    }
    blr_bgc_end_frame();
    blr_bgc_stats(&blr_bg_cache_stats);
}

/* The site index of a dirty hook's return address; BLR_BGC_SITES for any
 * other (counted in writes only). */
static uint32_t dirty_site(uint32_t ret)
{
    uint32_t i;
    for (i = 0; i < BLR_BGC_SITES; ++i)
        if (DIRTY_RET[i] == ret)
            break;
    return i;
}

/* Before a call that writes ground-tile pixels: queued copy calls run first
 * (they show the ground as it was), then every block is dropped and the
 * cool-down starts. */
void __cdecl blr_bg_dirty(const BlrHookFrame* f)
{
    blr_bgq_dirty(&g_queue, dirty_site(f->ret), g_nthreads);
}

/* Before a call of the unmap function, whose one stack argument is the view
 * being unmapped: queued copy calls run first, then that tile's block is
 * dropped, so a view mapped later at the same address is never served
 * another tile's pixels. */
void __cdecl blr_bg_unmap(const BlrHookFrame* f)
{
    blr_bgq_unmap(&g_queue, (const void*)(uintptr_t)f->args[0], g_nthreads);
}

void __cdecl blr_convert(uint8_t* dst, uint32_t pitch, const uint32_t* src,
                         const uint8_t* light, const uint16_t* lut,
                         uint32_t width, uint32_t rows, uint32_t is555)
{
    BlrConvArgs a;
    light_before_reader();
    a.dst = dst;
    a.pitch = pitch;
    a.src = src;
    a.light = light;
    a.lut = lut;
    a.width = width;
    a.rows = rows;
    a.is555 = is555;
    /* One thread when the rows overlap (pitch < 2 * width): see config.h. */
    blr_pool_run(blr_conv_band, &a, rows,
                 blr_conv_threads(width, rows, pitch, g_nthreads));
}

/* The zoom-0 lit conversion, 0x0040FE10's loops (site 0x0040FE83). */
int __cdecl blr_convert0(uint8_t* dst, uint32_t pitch, const uint32_t* src,
                         const uint8_t* light, const uint16_t* lut,
                         uint32_t halfw, uint32_t rows, uint32_t is555)
{
    BlrConv0Args a;
    light_before_reader();              /* before the gate: the exe's loops read it too */
    if (!blr_zoom0_ok(halfw, rows, pitch))
        return 0;
    a.dst = dst;
    a.pitch = pitch;
    a.src = src;
    a.light = light;
    a.lut = lut;
    a.halfw = halfw;
    a.rows = rows;
    a.is555 = is555;
    blr_pool_run(blr_conv0_band, &a, rows,
                 blr_threads_for(blr_out_pixels(4 * halfw, rows), g_nthreads));
    return 1;
}

/* The unlit conversions (interface version 7, LightEffects off), called by
 * the exe's version-3 thunks with the frame's values: 1 when they ran the
 * pass, 0 (nothing written) when the gate fails, and the thunk then runs the
 * original loops. Threading as their lit forms; neither reads the light map,
 * so neither applies the light queue's late stamps.
 *
 * Zoom 1/2, 0x004104D0's loops (site 0x00410538). blr_convu_ok declines an
 * odd or zero width and zero or too many rows (the original never ends on
 * them); overlapping rows run on one thread (blr_conv_threads), as
 * blr_convert. */
int __cdecl blr_convertu(uint8_t* dst, uint32_t pitch, const uint32_t* src,
                         const uint16_t* lut, uint32_t width, uint32_t rows,
                         uint32_t is555)
{
    BlrConvArgs a;
    if (!blr_convu_ok(width, rows))
        return 0;
    a.dst = dst;
    a.pitch = pitch;
    a.src = src;
    a.light = NULL;
    a.lut = lut;
    a.width = width;
    a.rows = rows;
    a.is555 = is555;
    blr_pool_run(blr_convu_band, &a, rows,
                 blr_conv_threads(width, rows, pitch, g_nthreads));
    return 1;
}

/* Zoom 0, the loops inline in 0x0040F820 (site 0x0040F8F7): blr_convert0's
 * gate and thread rule. */
int __cdecl blr_convert0u(uint8_t* dst, uint32_t pitch, const uint32_t* src,
                          const uint16_t* lut, uint32_t halfw, uint32_t rows,
                          uint32_t is555)
{
    BlrConv0Args a;
    if (!blr_zoom0_ok(halfw, rows, pitch))
        return 0;
    a.dst = dst;
    a.pitch = pitch;
    a.src = src;
    a.light = NULL;
    a.lut = lut;
    a.halfw = halfw;
    a.rows = rows;
    a.is555 = is555;
    blr_pool_run(blr_conv0u_band, &a, rows,
                 blr_threads_for(blr_out_pixels(4 * halfw, rows), g_nthreads));
    return 1;
}

/* The heat haze at zoom 1/2, 0x004106C0's loops (site 0x00410753). */
int __cdecl blr_haze(uint8_t* dst, uint32_t pitch, const uint32_t* src,
                     const uint16_t* lut, const uint8_t* wave, uint32_t width,
                     uint32_t rows, uint32_t is555)
{
    BlrHazeArgs a;
    if (!blr_haze_ok(width, rows, pitch))
        return 0;
    a.dst = dst;
    a.pitch = pitch;
    a.src = src;
    a.lut = lut;
    a.wave = wave;
    a.width = width;
    a.rows = rows;
    a.is555 = is555;
    blr_pool_run(blr_haze_band, &a, rows,
                 blr_threads_for(blr_out_pixels(width, rows), g_nthreads));
    return 1;
}

/* The heat haze at zoom 0, 0x00410170's loops (site 0x00410206). The light
 * map's clear that follows stays the exe's. */
int __cdecl blr_haze0(uint8_t* dst, uint32_t pitch, const uint32_t* src,
                      const uint16_t* lut, const uint8_t* wave, uint32_t halfw,
                      uint32_t rows, uint32_t is555)
{
    BlrHaze0Args a;
    light_before_reader();              /* the exe clears the light map after us */
    if (!blr_zoom0_ok(halfw, rows, pitch))
        return 0;
    a.dst = dst;
    a.pitch = pitch;
    a.src = src;
    a.lut = lut;
    a.wave = wave;
    a.halfw = halfw;
    a.rows = rows;
    a.is555 = is555;
    blr_pool_run(blr_haze0_band, &a, rows,
                 blr_threads_for(blr_out_pixels(4 * halfw, rows), g_nthreads));
    return 1;
}

/* The night-light stamps (0x004073A0 / 0x00407110): the exe's thunk jumps
 * here from the call, so these take the stamp's 12 cdecl arguments and
 * return to its caller, which pops them. They only queue the stamp; nothing
 * reads what the original returned (docs/reference/render.md). */
void __cdecl blr_light_stamp2(uint8_t* lm, const uint8_t* shape, const void* work,
                              int32_t stride, int32_t x, int32_t y, int32_t w,
                              int32_t h, int32_t col0, int32_t row0, int32_t col1,
                              int32_t row1)
{
    BlrStampArgs a;
    a.lm = lm;
    a.shape = shape;
    a.work = work;
    a.stride = stride;
    a.x = x;
    a.y = y;
    a.w = w;
    a.h = h;
    a.col0 = col0;
    a.row0 = row0;
    a.col1 = col1;
    a.row1 = row1;
    blr_lq_submit(&g_lq, &a, BLR_STAMP_Z2, g_nthreads);
}

void __cdecl blr_light_stamp01(uint8_t* lm, const uint8_t* shape, const void* work,
                               int32_t stride, int32_t x, int32_t y, int32_t w,
                               int32_t h, int32_t col0, int32_t row0, int32_t col1,
                               int32_t row1)
{
    BlrStampArgs a;
    a.lm = lm;
    a.shape = shape;
    a.work = work;
    a.stride = stride;
    a.x = x;
    a.y = y;
    a.w = w;
    a.h = h;
    a.col0 = col0;
    a.row0 = row0;
    a.col1 = col1;
    a.row1 = row1;
    blr_lq_submit(&g_lq, &a, BLR_STAMP_Z01, g_nthreads);
}

/* A sync point, before a writer that stores plain values into the light
 * map: every queued stamp is applied first. */
void __cdecl blr_light_sync(void)
{
    blr_lq_sync(&g_lq, g_nthreads);
}

/* The end of the world draw: applies the rest of the queue and publishes
 * the frame's counters. */
void __cdecl blr_light_end_frame(void)
{
    blr_lq_end_frame(&g_lq, g_nthreads, &blr_light_stats);
}

/* The zoom-2 sprite blitter (0x00405B20, site 0x004089B9): the exe's thunk
 * jumps here from the call, so this takes the 14 cdecl arguments and returns
 * to the caller, which pops them. The masks are the words at 0x005881CC (M1)
 * and 0x005881CE (M2), read at every call, as the original reads them (never
 * cached, like read_colours). Returns blr_sprite2_draw's value
 * (kernels.h: the original's eax in P1, 0 in P2 / P3). */
uint32_t __cdecl blr_sprite2(uint32_t* wb, const int8_t* rle, const uint16_t* pal,
                             int32_t stride, int32_t x, int32_t y, int32_t w,
                             int32_t h, int32_t col0, int32_t row0, int32_t col1,
                             int32_t row1, uint32_t depth, int32_t k0)
{
    BlrSpriteArgs a;
    a.wb = wb;
    a.rle = rle;
    a.pal = pal;
    a.stride = stride;
    a.x = x;
    a.y = y;
    a.w = w;
    a.h = h;
    a.col0 = col0;
    a.row0 = row0;
    a.col1 = col1;
    a.row1 = row1;
    a.depth = depth;
    a.k0 = k0;
    return blr_sprite2_draw(&a, *(const volatile uint16_t*)VA_MASK_QUART,
                            *(const volatile uint16_t*)VA_MASK_HALF);
}

/* The zoom 0/1 sprite blitters (interface version 8): 0x00403F60 (site
 * 0x00408A5F) and 0x00402880 (site 0x00408A10, the keylines), each reached
 * by the exe's thunk from its call, so they take the 14 cdecl arguments and
 * return to the dispatcher, which pops them. The masks (and the keyline
 * dword at 0x005881D4) are read at every call, as the originals read them.
 * Each returns its kernel's value, the original's eax (kernels.h). */
uint32_t __cdecl blr_sprite01(uint32_t* wb, const int8_t* rle, const uint16_t* pal,
                              int32_t stride, int32_t x, int32_t y, int32_t w,
                              int32_t h, int32_t col0, int32_t row0, int32_t col1,
                              int32_t row1, uint32_t depth, int32_t k0)
{
    BlrSpriteArgs a;
    a.wb = wb;
    a.rle = rle;
    a.pal = pal;
    a.stride = stride;
    a.x = x;
    a.y = y;
    a.w = w;
    a.h = h;
    a.col0 = col0;
    a.row0 = row0;
    a.col1 = col1;
    a.row1 = row1;
    a.depth = depth;
    a.k0 = k0;
    return blr_sprite01_draw(&a, *(const volatile uint16_t*)VA_MASK_QUART,
                             *(const volatile uint16_t*)VA_MASK_HALF);
}

uint32_t __cdecl blr_sprite01k(uint32_t* wb, const int8_t* rle, const uint16_t* pal,
                               int32_t stride, int32_t x, int32_t y, int32_t w,
                               int32_t h, int32_t col0, int32_t row0, int32_t col1,
                               int32_t row1, uint32_t depth, int32_t k0)
{
    BlrSpriteArgs a;
    a.wb = wb;
    a.rle = rle;
    a.pal = pal;
    a.stride = stride;
    a.x = x;
    a.y = y;
    a.w = w;
    a.h = h;
    a.col0 = col0;
    a.row0 = row0;
    a.col1 = col1;
    a.row1 = row1;
    a.depth = depth;
    a.k0 = k0;
    return blr_sprite01k_draw(&a, *(const volatile uint16_t*)VA_MASK_QUART,
                              *(const volatile uint16_t*)VA_MASK_HALF,
                              *(const volatile uint32_t*)VA_KEYLINE);
}

/* [Render] `key` from BeachLifeRender.ini beside the process's exe, into
 * buf (`def` when the key is missing). 0, buf empty (= the default for both
 * settings), when the exe's path is unavailable or the settings file's path
 * would not fit. */
static int read_setting(const char* key, const char* def, char* buf, DWORD size)
{
    char exe[MAX_PATH];
    char path[MAX_PATH + 16];
    DWORD n = GetModuleFileNameA(NULL, exe, MAX_PATH);
    buf[0] = 0;
    if (!n || n >= MAX_PATH)
        return 0;
    if (!blr_ini_path(path, sizeof path, exe, n))
        return 0;
    GetPrivateProfileStringA("Render", key, def, buf, size, path);
    return 1;
}

/* Interface version 8. Declines (returns 0, writing no slot) another ABI --
 * checked first, so an older exe's shorter call never has its missing
 * arguments dereferenced -- a NULL slot pointer, or Threads=off. On success
 * it writes all eighteen slots and returns 1. */
int __cdecl blr_init(uint32_t abi, void** hooks_out, void** flush_out,
                     void** more_out, void** night_out, void** ground_out,
                     void** sprite_out, void** unlit_out, void** sprite01_out)
{
    char value[64];
    int workers;
    uint32_t mode;
    if (!blr_abi_ok(abi) || !hooks_out || !flush_out || !more_out || !night_out ||
        !ground_out || !sprite_out || !unlit_out || !sprite01_out)
        return 0;
    read_setting("Threads", "auto", value, sizeof value);
    /* auto: the CPUs this process may use, not every CPU in the machine */
    workers = blr_parse_threads(value, blr_pool_cpus());
    if (workers < 0)
        return 0;
    read_setting("BackgroundCache", "on", value, sizeof value);
    mode = (uint32_t)blr_parse_bgcache(value);
    read_setting("BackgroundCacheSea", "off", value, sizeof value);
    blr_bgc_set_sea((uint32_t)blr_parse_bgcache_sea(value));
    /* A pool that will not start leaves 0 workers: single-threaded new code. */
    if (!blr_pool_start((uint32_t)workers))
        workers = 0;
    g_nthreads = blr_pool_workers() + 1;
    blr_pool_pin_main();                /* the lowest CPU the process may use */
    hooks_out[0] = (void*)blr_bg_copy;
    hooks_out[1] = (void*)blr_convert;
    *flush_out = (void*)blr_bg_flush;
    more_out[0] = (void*)blr_bg1_copy;
    more_out[1] = (void*)blr_convert0;
    more_out[2] = (void*)blr_haze;
    more_out[3] = (void*)blr_haze0;
    night_out[0] = (void*)blr_light_stamp2;
    night_out[1] = (void*)blr_light_stamp01;
    night_out[2] = (void*)blr_light_end_frame;
    night_out[3] = (void*)blr_light_sync;
    ground_out[0] = (void*)blr_bg_dirty;
    ground_out[1] = (void*)blr_bg_unmap;
    sprite_out[0] = (void*)blr_sprite2;
    unlit_out[0] = (void*)blr_convertu;
    unlit_out[1] = (void*)blr_convert0u;
    sprite01_out[0] = (void*)blr_sprite01;
    sprite01_out[1] = (void*)blr_sprite01k;
    g_queue.n = 0;
    g_lq.n = 0;
    blr_bgc_set_mode(mode);
    g_ctl_applied = mode;
    blr_bg_cache_ctl = mode;
    blr_bgc_stats(&blr_bg_cache_stats);
    return 1;
}
