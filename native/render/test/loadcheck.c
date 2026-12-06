/* loadcheck.exe: a 32-bit TEST helper for tests/test_fast_render_patch.py.
 * Never shipped. tools/build_render_dll.py --loadcheck OUT_DIR builds it.
 *
 *   loadcheck imports EXE GAME_ROOT IAT_VA STATUS_VA
 *       Start the patched exe as a process under the debug API, in GAME_ROOT
 *       (its current directory, where the loader finds ijl15.dll and
 *       mss32.dll), and stop it at the loader's initial breakpoint: the
 *       Windows loader has mapped it at its own base and resolved its static
 *       imports, the --fast-render KERNEL32 descriptor included, and none of
 *       the game's code has run. Read the new IAT and FAST_STATUS, kill it,
 *       and print "base <image base>", "kernel32 <its base> <ours>",
 *       "status <FAST_STATUS>", per new IAT slot
 *       "iat NAME <slot> <GetProcAddress(kernel32, NAME)>" and
 *       "end <the slot after them>".
 *       (LoadLibraryExA of the exe does NOT do: on Windows 11 it maps an exe
 *       without resolving any of its imports, the original ones included.)
 *
 *   loadcheck dll DLL
 *       Load BeachLifeRender.dll and call its blr_init (interface version 4:
 *       blr_init(abi, hooks_out[2], flush_out, more_out[4], night_out[4]))
 *       five times, every slot pre-set to 0xA5A5A5A5 each time, and print
 *       "<tag> <ret> <the eleven slots: h0 h1 flush m0..m3 n0..n3>" for
 *       "abi3"      blr_init(3, ...): a phase-3a exe, which must be declined;
 *       "nullflush" blr_init(4, hooks, NULL, more, night),
 *       "nullmore"  blr_init(4, hooks, &flush, NULL, night),
 *       "nullnight" blr_init(4, hooks, &flush, more, NULL): declined too;
 *       "abi4"      blr_init(4, hooks, &flush, more, night), followed by the
 *                   DLL's own exports in slot order (bg conv bgflush bg1
 *                   conv0 haze haze0 light_stamp2 light_stamp01
 *                   light_end_frame light_sync).
 *       When blr_init(4) returned 1, it writes the game's colour globals at
 *       their absolute addresses and runs the hooks on xorshift32 inputs:
 *       the background hook (which only queues the call), then
 *       "bgqueued <1 if its destination is still untouched>", the flush,
 *       "bg <hex>", a second flush of the now empty queue,
 *       "bgreflush <1 if nothing changed>", then "conv565 <hex>" and
 *       "conv555 <hex>" (the destinations). Then the version-3 hooks: the
 *       zoom 0/1 copy ("bg1queued", "bg1table <low 16 bits of the table's
 *       address>", "bg1 <hex>"); per format, "conv0_565 <ret> <hex>",
 *       "haze_565 ...", "haze0_565 ..." (and _555) on small inputs, and
 *       "bigconv0_565 <ret> <fnv>" (FNV-1a 64 of the destination), "bighaze_..",
 *       "bighaze0_.." on passes over BLR_MIN_PARALLEL_PIXELS, which the DLL
 *       runs through its pool; then "gates <ret>..." for 13 calls that break
 *       a precondition and "gatesclean <1 if none wrote anything>". Then the
 *       night hooks (version 4), called as the exe's thunks call them, on a
 *       frame regenerated from its own seed (run_night): two segments of
 *       LQ_SEG stamps, each over BLR_MIN_PARALLEL_PIXELS, with a light sync
 *       and plain stores between them, then the end-of-frame flush:
 *       "nightqueued <1 if the light map was untouched after the first
 *       segment>", "night 0 <fnv of the light map>", "nightstats <queued>
 *       <sync flushes> <final applied> <late applied>" (read from the
 *       exported DATA symbol blr_light_stats), then for a frame with only an
 *       empty sync and the end-of-frame flush "nightidle <the four
 *       counters>" and "nightidleclean <1 if the light map did not
 *       change>". Then the safety net (run_late): three times, the first
 *       segment queued with NO end-of-frame flush, then one light-map
 *       consumer's hook: "late_conv <fnv of its output> <fnv of the light
 *       map>" (blr_convert over the 320 x 240 map), "late_conv0 <ret> <fnv
 *       output> <fnv map>" (blr_convert0, halfw 160, 120 rows), "late_haze0
 *       <ret> <fnv map>" (blr_haze0 with halfw 0: its gate declines), each
 *       followed by the end-of-frame flush and "late_<hook>_stats <the four
 *       counters>". The pytest tests regenerate the same inputs and compare
 *       with the x64 test library.
 *
 * Where the game's addresses come from. A 32-bit process's low address
 * space is filled, before any of its code runs, with the system's early
 * mappings (from 0x10000 up past 0x00A00000 on Windows 11), so a module
 * loaded later never gets 0x00400000. The DLL reads the colour globals at
 * their ABSOLUTE addresses (0x005881CC..0x00588820), so loadcheck itself is
 * linked at /BASE:0x00400000 /FIXED with a zero-filled pad that spans them
 * (checked at run time): its own image reserves that range before the early
 * mappings are made.
 *
 * The DLL reads BeachLifeRender.ini beside the PROCESS's exe: the test copies
 * loadcheck.exe into a temporary folder with the INI it wants.
 *
 * Every line is one check; failures print "error ..." and exit non-zero. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int(__cdecl* InitFn)(uint32_t, void**, void**, void**, void**);
typedef void(__cdecl* FlushFn)(void);
typedef void(__cdecl* BgFn)(const uint32_t*, uint32_t, uint32_t*, uint32_t,
                            uint32_t, uint32_t, uint32_t, uint32_t, uint32_t,
                            uint32_t, const uint8_t*);
typedef void(__cdecl* ConvFn)(uint8_t*, uint32_t, const uint32_t*,
                              const uint8_t*, const uint16_t*, uint32_t,
                              uint32_t, uint32_t);
/* blr_convert0: dst, pitch, src, light, lut, halfw, rows, is555 */
typedef int(__cdecl* Conv0Fn)(uint8_t*, uint32_t, const uint32_t*,
                              const uint8_t*, const uint16_t*, uint32_t,
                              uint32_t, uint32_t);
/* blr_haze / blr_haze0: dst, pitch, src, lut, wave, width or halfw, rows,
 * is555 */
typedef int(__cdecl* HazeFn)(uint8_t*, uint32_t, const uint32_t*,
                             const uint16_t*, const uint8_t*, uint32_t,
                             uint32_t, uint32_t);

/* blr_light_stamp2 / blr_light_stamp01: the 12 arguments of 0x004073A0 /
 * 0x00407110 (lm, shape, work, stride, x, y, w, h, col0, row0, col1, row1) */
typedef void(__cdecl* StampFn)(uint8_t*, const uint8_t*, const void*, int32_t,
                               int32_t, int32_t, int32_t, int32_t, int32_t,
                               int32_t, int32_t, int32_t);

static const char* const NAMES[4] = {"LoadLibraryA", "GetProcAddress",
                                     "GetCurrentThread",
                                     "SetThreadAffinityMask"};

#define EXE_BASE 0x00400000u
#define COLOURS_LO 0x005881CCu       /* mask_quart, then mask_half */
#define COLOURS_HI 0x00588820u       /* past tint_1a / tint_1c (tint_1e) */

/* .bss: with the image at 0x00400000 this spans the colour globals */
static volatile uint8_t g_pad[0x200000];

/* the inputs: test_fast_render_patch.py's _XorShift mirrors this */
static uint32_t g_seed = 0x12345678u;
static uint32_t rnd(void)
{
    g_seed ^= g_seed << 13;
    g_seed ^= g_seed >> 17;
    g_seed ^= g_seed << 5;
    return g_seed;
}

#define SW 48
#define SH 20
#define DSTRIDE 30
#define BG_DST (DSTRIDE * 16)
#define CW 16
#define CROWS 6
#define PITCH (2 * CW + 8)
#define CONV_DST (PITCH * CROWS + 16)
#define LUT_N 32768
/* the version-3 hooks (test_fast_render_patch.py mirrors these) */
#define B1_STRIDE 64
#define B1_DST (B1_STRIDE * 24)
#define Z0W 9
#define Z0ROWS 4
#define Z0PITCH (4 * Z0W + 8)
#define Z0N (2 * Z0W * Z0ROWS)
#define HZW 22
#define HZROWS 5
#define HZPITCH (2 * HZW + 8)
#define H0W 11
#define H0ROWS 5
#define H0PITCH (4 * H0W + 8)
#define SLACK 256               /* dwords the wave offsets read past the rows */
#define WAVE_N 0x300
#define BIGW 200                /* halfW at zoom 0; the haze's width is 2 * BIGW */
#define BIGROWS 170
#define BIGN (2 * BIGW * BIGROWS)
#define BIGPITCH (8 * BIGW + 8)
#define BIGDST (BIGPITCH * 2 * BIGROWS)

/* the night frame (test_fast_render_patch.py mirrors these) */
#define LQ_SEED 0x9E3779B9u
#define LQ_STRIDE 320
#define LQ_ROWS 240
#define LQ_MARGIN (4 * LQ_STRIDE)
#define LQ_BYTES (LQ_MARGIN + LQ_STRIDE * LQ_ROWS + LQ_MARGIN)
#define LQ_SW 64
#define LQ_SH 64
#define LQ_NSHAPES 4
#define LQ_SEG 24
#define LQ_STORES 300
/* run_late: the light-map consumers over the night frame's light map */
#define LATE_W LQ_STRIDE
#define LATE_H LQ_ROWS
#define LATE_HALFW (LQ_STRIDE / 2)
#define LATE_ROWS (LQ_ROWS / 2)
#define LATE_PITCH (2 * LATE_W + 8)
#define LATE_PITCH0 (4 * LATE_HALFW + 8)

static void print_hex(const char* tag, const uint8_t* p, size_t n)
{
    size_t i;
    printf("%s ", tag);
    for (i = 0; i < n; ++i)
        printf("%02x", p[i]);
    printf("\n");
}

static void print_fnv(const char* tag, int ret, const uint8_t* p, size_t n)
{
    uint64_t h = 0xCBF29CE484222325ull;      /* FNV-1a, 64 bits */
    size_t i;
    for (i = 0; i < n; ++i) {
        h ^= p[i];
        h *= 0x100000001B3ull;
    }
    printf("%s %d %016llx\n", tag, ret, (unsigned long long)h);
}

static void print_ret_hex(const char* tag, int ret, const uint8_t* p, size_t n)
{
    char t[64];
    sprintf_s(t, sizeof t, "%s %d", tag, ret);
    print_hex(t, p, n);
}

static int ends_with_kernel32(HANDLE file)
{
    char name[MAX_PATH + 8];
    DWORD n;
    if (!file)
        return 0;
    n = GetFinalPathNameByHandleA(file, name, sizeof name, 0);
    return n >= 13 && n < sizeof name && !_stricmp(name + n - 13, "\\kernel32.dll");
}

static int check_imports(const char* exe, const char* root, uint32_t iat_va,
                         uint32_t status_va)
{
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    DEBUG_EVENT ev;
    uint32_t iat[5], status = 0xFFFFFFFFu;
    uintptr_t base = 0, k32_there = 0;
    HMODULE k32 = GetModuleHandleA("kernel32");
    int i, stopped = 0;

    memset(&si, 0, sizeof si);
    si.cb = sizeof si;
    if (!CreateProcessA(exe, NULL, NULL, NULL, FALSE, DEBUG_ONLY_THIS_PROCESS,
                        NULL, root, &si, &pi)) {
        printf("error CreateProcessA %lu\n", GetLastError());
        return 2;
    }
    while (!stopped) {
        DWORD cont = DBG_CONTINUE;
        if (!WaitForDebugEvent(&ev, 30000)) {
            printf("error WaitForDebugEvent %lu\n", GetLastError());
            TerminateProcess(pi.hProcess, 1);
            return 2;
        }
        switch (ev.dwDebugEventCode) {
        case CREATE_PROCESS_DEBUG_EVENT:
            base = (uintptr_t)ev.u.CreateProcessInfo.lpBaseOfImage;
            if (ev.u.CreateProcessInfo.hFile)
                CloseHandle(ev.u.CreateProcessInfo.hFile);
            break;
        case LOAD_DLL_DEBUG_EVENT:
            if (ends_with_kernel32(ev.u.LoadDll.hFile))
                k32_there = (uintptr_t)ev.u.LoadDll.lpBaseOfDll;
            if (ev.u.LoadDll.hFile)
                CloseHandle(ev.u.LoadDll.hFile);
            break;
        case EXCEPTION_DEBUG_EVENT:
            if (ev.u.Exception.ExceptionRecord.ExceptionCode == EXCEPTION_BREAKPOINT)
                stopped = 1;        /* the loader's breakpoint: imports done */
            else
                cont = DBG_EXCEPTION_NOT_HANDLED;
            break;
        case EXIT_PROCESS_DEBUG_EVENT:
            printf("error the exe exited (%08lx) before the loader breakpoint\n",
                   ev.u.ExitProcess.dwExitCode);
            return 2;
        default:
            break;
        }
        if (!stopped)
            ContinueDebugEvent(ev.dwProcessId, ev.dwThreadId, cont);
    }
    if (!ReadProcessMemory(pi.hProcess, (LPCVOID)(uintptr_t)iat_va, iat,
                           sizeof iat, NULL) ||
        !ReadProcessMemory(pi.hProcess, (LPCVOID)(uintptr_t)status_va, &status,
                           sizeof status, NULL)) {
        printf("error ReadProcessMemory %lu\n", GetLastError());
        TerminateProcess(pi.hProcess, 1);
        return 2;
    }
    TerminateProcess(pi.hProcess, 0);
    printf("base %08x\n", (unsigned)base);
    printf("kernel32 %08x %08x\n", (unsigned)k32_there, (unsigned)(uintptr_t)k32);
    printf("status %08x\n", status);
    for (i = 0; i < 4; ++i)
        printf("iat %s %08x %08x\n", NAMES[i], iat[i],
               (unsigned)(uintptr_t)GetProcAddress(k32, NAMES[i]));
    printf("end %08x\n", iat[4]);
    return 0;
}

static int all_bytes(const uint8_t* p, size_t n, uint8_t v)
{
    size_t i;
    for (i = 0; i < n; ++i)
        if (p[i] != v)
            return 0;
    return 1;
}

static int run_v3_hooks(void* bg1_hook, void* flush_hook, void* conv0_hook,
                        void* haze_hook, void* haze0_hook, const uint32_t* src,
                        const uint8_t* table, const uint16_t* lut);

static int run_hooks(void* const* slots)
{
    void* bg_hook = slots[0];
    void* conv_hook = slots[1];
    void* flush_hook = slots[2];
    static uint32_t src[SW * SH], bg_dst[BG_DST], bg_once[BG_DST];
    static uint32_t csrc[CW * CROWS];
    static uint8_t table[SW * SH], light[CW * CROWS], cdst[CONV_DST];
    static uint16_t lut[LUT_N];
    uint16_t quart, half, t1a;
    uint32_t t1c;
    int i, is555;

    if ((uintptr_t)g_pad > COLOURS_LO ||
        (uintptr_t)g_pad + sizeof g_pad < COLOURS_HI) {
        printf("error pad %08x does not span the colour globals\n",
               (unsigned)(uintptr_t)g_pad);
        return 3;
    }
    quart = (uint16_t)rnd();
    half = (uint16_t)rnd();
    t1a = (uint16_t)rnd();
    t1c = rnd();
    *(volatile uint16_t*)0x005881CCu = quart;
    *(volatile uint16_t*)0x005881CEu = half;
    *(volatile uint16_t*)0x0058881Au = t1a;
    *(volatile uint32_t*)0x0058881Cu = t1c;      /* its high word: tint_1e */

    for (i = 0; i < SW * SH; ++i)
        src[i] = rnd();
    for (i = 0; i < SW * SH; ++i)
        table[i] = (uint8_t)rnd();
    memset(bg_dst, 0xAB, sizeof bg_dst);
    ((BgFn)bg_hook)(src, SW, bg_dst, DSTRIDE, 0, 0, 0, 0, SW, SH, table);
    printf("bgqueued %d\n", all_bytes((const uint8_t*)bg_dst, sizeof bg_dst, 0xAB));
    ((FlushFn)flush_hook)();
    print_hex("bg", (const uint8_t*)bg_dst, sizeof bg_dst);
    memcpy(bg_once, bg_dst, sizeof bg_dst);
    ((FlushFn)flush_hook)();
    printf("bgreflush %d\n", !memcmp(bg_once, bg_dst, sizeof bg_dst));

    for (i = 0; i < CW * CROWS; ++i)
        csrc[i] = rnd();
    for (i = 0; i < CW * CROWS; ++i)
        light[i] = (uint8_t)rnd();
    for (i = 0; i < LUT_N; ++i)
        lut[i] = (uint16_t)rnd();
    for (is555 = 0; is555 < 2; ++is555) {
        memset(cdst, 0xAB, sizeof cdst);
        ((ConvFn)conv_hook)(cdst, PITCH, csrc, light, lut, CW, CROWS,
                            (uint32_t)is555);
        print_hex(is555 ? "conv555" : "conv565", cdst, sizeof cdst);
    }
    return run_v3_hooks(slots[3], flush_hook, slots[4], slots[5], slots[6], src,
                        table, lut);
}

static int run_v3_hooks(void* bg1_hook, void* flush_hook, void* conv0_hook,
                        void* haze_hook, void* haze0_hook, const uint32_t* src,
                        const uint8_t* table, const uint16_t* lut)
{
    static uint32_t b1dst[B1_DST];
    static uint32_t z0src[1 + Z0N], hzsrc[HZW * HZROWS + SLACK];
    static uint32_t h0src[1 + 2 * H0W * H0ROWS + SLACK];
    static uint32_t bsrc[1 + BIGN + SLACK];
    static uint8_t z0light[Z0N], wave[WAVE_N], blight[BIGN];
    static uint8_t z0dst[Z0PITCH * 2 * Z0ROWS + 16], hzdst[HZPITCH * HZROWS + 16];
    static uint8_t h0dst[H0PITCH * 2 * H0ROWS + 16], bdst[BIGDST];
    Conv0Fn conv0 = (Conv0Fn)conv0_hook;
    HazeFn haze = (HazeFn)haze_hook, haze0 = (HazeFn)haze0_hook;
    int i, r, is555, g[13];

    /* the zoom 0/1 copy (queue kind 1): the bg block's source and table */
    memset(b1dst, 0xAB, sizeof b1dst);
    ((BgFn)bg1_hook)(src, SW, b1dst, B1_STRIDE, 1, 2, 3, 1, SW - 2, SH - 3, table);
    printf("bg1queued %d\n", all_bytes((const uint8_t*)b1dst, sizeof b1dst, 0xAB));
    ((FlushFn)flush_hook)();
    printf("bg1table %04x\n", (unsigned)((uintptr_t)table & 0xFFFF));
    print_hex("bg1", (const uint8_t*)b1dst, sizeof b1dst);

    /* small passes, one band each */
    for (i = 0; i < 1 + Z0N; ++i)
        z0src[i] = rnd();                       /* [0]: the dword before src */
    for (i = 0; i < Z0N; ++i)
        z0light[i] = (uint8_t)rnd();
    for (is555 = 0; is555 < 2; ++is555) {
        memset(z0dst, 0xAB, sizeof z0dst);
        r = conv0(z0dst, Z0PITCH, z0src + 1, z0light, lut, Z0W, Z0ROWS,
                  (uint32_t)is555);
        print_ret_hex(is555 ? "conv0_555" : "conv0_565", r, z0dst, sizeof z0dst);
    }
    for (i = 0; i < HZW * HZROWS + SLACK; ++i)
        hzsrc[i] = rnd();
    for (i = 0; i < WAVE_N; ++i)
        wave[i] = (uint8_t)rnd();
    for (is555 = 0; is555 < 2; ++is555) {
        memset(hzdst, 0xAB, sizeof hzdst);
        r = haze(hzdst, HZPITCH, hzsrc, lut, wave, HZW, HZROWS, (uint32_t)is555);
        print_ret_hex(is555 ? "haze_555" : "haze_565", r, hzdst, sizeof hzdst);
    }
    for (i = 0; i < 1 + 2 * H0W * H0ROWS + SLACK; ++i)
        h0src[i] = rnd();
    for (is555 = 0; is555 < 2; ++is555) {
        memset(h0dst, 0xAB, sizeof h0dst);
        r = haze0(h0dst, H0PITCH, h0src + 1, lut, wave, H0W, H0ROWS,
                  (uint32_t)is555);
        print_ret_hex(is555 ? "haze0_555" : "haze0_565", r, h0dst, sizeof h0dst);
    }

    /* over BLR_MIN_PARALLEL_PIXELS: through the DLL's pool */
    for (i = 0; i < 1 + BIGN + SLACK; ++i)
        bsrc[i] = rnd();
    for (i = 0; i < BIGN; ++i)
        blight[i] = (uint8_t)rnd();
    for (is555 = 0; is555 < 2; ++is555) {
        memset(bdst, 0xAB, sizeof bdst);
        r = conv0(bdst, BIGPITCH, bsrc + 1, blight, lut, BIGW, BIGROWS,
                  (uint32_t)is555);
        print_fnv(is555 ? "bigconv0_555" : "bigconv0_565", r, bdst, sizeof bdst);
        memset(bdst, 0xAB, sizeof bdst);
        r = haze(bdst, BIGPITCH, bsrc + 1, lut, wave, 2 * BIGW, BIGROWS,
                 (uint32_t)is555);
        print_fnv(is555 ? "bighaze_555" : "bighaze_565", r, bdst, sizeof bdst);
        memset(bdst, 0xAB, sizeof bdst);
        r = haze0(bdst, BIGPITCH, bsrc + 1, lut, wave, BIGW, BIGROWS,
                  (uint32_t)is555);
        print_fnv(is555 ? "bighaze0_555" : "bighaze0_565", r, bdst, sizeof bdst);
    }

    /* every precondition broken once: each returns 0 and writes nothing */
    memset(z0dst, 0xAB, sizeof z0dst);
    memset(hzdst, 0xAB, sizeof hzdst);
    memset(h0dst, 0xAB, sizeof h0dst);
    g[0] = haze(hzdst, HZPITCH, hzsrc, lut, wave, HZW - 1, HZROWS, 0);  /* odd */
    g[1] = haze(hzdst, HZPITCH, hzsrc, lut, wave, 0, HZROWS, 0);
    g[2] = haze(hzdst, HZPITCH, hzsrc, lut, wave, HZW, 0, 0);
    g[3] = haze(hzdst, HZPITCH, hzsrc, lut, wave, HZW, 0u - 88u, 0);   /* H < 88 */
    g[4] = haze(hzdst, 2 * HZW - 2, hzsrc, lut, wave, HZW, HZROWS, 0); /* pitch */
    g[5] = conv0(z0dst, Z0PITCH, z0src + 1, z0light, lut, 0, Z0ROWS, 0);
    g[6] = conv0(z0dst, Z0PITCH, z0src + 1, z0light, lut, Z0W, 0, 0);
    g[7] = conv0(z0dst, 4 * Z0W - 1, z0src + 1, z0light, lut, Z0W, Z0ROWS, 0);
    g[8] = conv0(z0dst, Z0PITCH, z0src + 1, z0light, lut, Z0W,
                 (0u - 88u) >> 1, 0);
    g[9] = haze0(h0dst, H0PITCH, h0src + 1, lut, wave, 0, H0ROWS, 0);
    g[10] = haze0(h0dst, H0PITCH, h0src + 1, lut, wave, H0W, 0, 0);
    g[11] = haze0(h0dst, 4 * H0W - 1, h0src + 1, lut, wave, H0W, H0ROWS, 0);
    g[12] = haze0(h0dst, H0PITCH, h0src + 1, lut, wave, H0W, (0u - 88u) >> 1, 0);
    printf("gates");
    for (i = 0; i < 13; ++i)
        printf(" %d", g[i]);
    printf("\n");
    printf("gatesclean %d\n", all_bytes(z0dst, sizeof z0dst, 0xAB) &&
                                    all_bytes(hzdst, sizeof hzdst, 0xAB) &&
                                    all_bytes(h0dst, sizeof h0dst, 0xAB));
    return 0;
}

static int min_i(int a, int b)
{
    return a < b ? a : b;
}

static int max_i(int a, int b)
{
    return a > b ? a : b;
}

/* One segment of LQ_SEG stamps through the hooks: kind 0 the zoom-2 stamp
 * (screen coordinates, halved into the map), 1 the zoom 0/1 one; positions
 * clipped at every edge as the game's clipper does. */
static void night_segment(StampFn stamp2, StampFn stamp01, uint8_t* lm,
                          uint8_t* const* shapes)
{
    int i;
    for (i = 0; i < LQ_SEG; ++i) {
        int kind = (int)(rnd() & 1);
        const uint8_t* shape = shapes[rnd() % LQ_NSHAPES];
        int sw = kind == 0 ? 2 * LQ_STRIDE : LQ_STRIDE;
        int sh = kind == 0 ? 2 * LQ_ROWS : LQ_ROWS;
        int sx = (int)(rnd() % (uint32_t)(sw - 32)) - 32;
        int sy = (int)(rnd() % (uint32_t)(sh - 32)) - 32;
        int c0 = max_i(0, -sx), r0 = max_i(0, -sy);
        int c1 = min_i(LQ_SW, sw - sx), r1 = min_i(LQ_SH, sh - sy);
        (kind == 0 ? stamp2 : stamp01)(lm + LQ_MARGIN, shape, NULL, LQ_STRIDE,
                                       sx + c0, sy + r0, LQ_SW, LQ_SH, c0, r0,
                                       c1, r1);
    }
}

static uint8_t g_lm[LQ_BYTES];
static uint8_t g_shape_buf[LQ_NSHAPES][LQ_SH * 2 * LQ_SW + 64];

/* The light map and the four RLE shapes, from the current seed. */
static void night_inputs(uint8_t* const* shapes)
{
    int i, k;
    for (i = 0; i < LQ_BYTES; ++i)
        g_lm[i] = (uint8_t)(rnd() & 0x3F);
    for (k = 0; k < LQ_NSHAPES; ++k) {
        uint8_t* out = shapes[k];
        int row;
        for (row = 0; row < LQ_SH; ++row) {
            int col = 0;
            while (col < LQ_SW) {
                uint32_t r = rnd();
                int n = 1 + (int)((r >> 8) % (uint32_t)min_i(LQ_SW - col, 20));
                if (r & 1) {
                    *out++ = (uint8_t)n;
                    for (i = 0; i < n; ++i)
                        *out++ = (uint8_t)rnd();
                } else {
                    *out++ = (uint8_t)-n;
                }
                col += n;
            }
        }
    }
}

static uint64_t fnv64(const uint8_t* p, size_t n)
{
    uint64_t h = 0xCBF29CE484222325ull;
    size_t i;
    for (i = 0; i < n; ++i) {
        h ^= p[i];
        h *= 0x100000001B3ull;
    }
    return h;
}

static int run_night(HMODULE h, void* const* night)
{
    static uint8_t copy[LQ_BYTES];
    uint8_t* shapes[LQ_NSHAPES];
    uint8_t* lm = g_lm;
    StampFn stamp2 = (StampFn)night[0], stamp01 = (StampFn)night[1];
    FlushFn end_frame = (FlushFn)night[2], sync = (FlushFn)night[3];
    const volatile uint32_t* stats =
        (const volatile uint32_t*)GetProcAddress(h, "blr_light_stats");
    int i;

    if (!stats) {
        printf("error no blr_light_stats\n");
        return 3;
    }
    for (i = 0; i < LQ_NSHAPES; ++i)
        shapes[i] = g_shape_buf[i];
    g_seed = LQ_SEED;
    night_inputs(shapes);
    memcpy(copy, lm, LQ_BYTES);
    night_segment(stamp2, stamp01, lm, shapes);
    printf("nightqueued %d\n", !memcmp(copy, lm, LQ_BYTES));
    sync();
    for (i = 0; i < LQ_STORES; ++i) {
        uint32_t off = rnd() % (LQ_STRIDE * LQ_ROWS);
        uint32_t v = rnd() % 3;
        lm[LQ_MARGIN + off] = (uint8_t)(v == 0 ? 0 : v == 1 ? 2 : 4);
    }
    night_segment(stamp2, stamp01, lm, shapes);
    end_frame();
    print_fnv("night", 0, lm, LQ_BYTES);
    printf("nightstats %u %u %u %u\n", stats[0], stats[1], stats[2], stats[3]);
    memcpy(copy, lm, LQ_BYTES);
    sync();
    end_frame();
    printf("nightidle %u %u %u %u\n", stats[0], stats[1], stats[2], stats[3]);
    printf("nightidleclean %d\n", !memcmp(copy, lm, LQ_BYTES));
    return 0;
}

/* The safety net: stamps queued with no end-of-frame flush, then a hook
 * whose pass reads (or, past the hook, clears) the light map. s: the eleven
 * slots. */
static int run_late(HMODULE h, void* const* s)
{
    static uint32_t src[1 + LATE_W * LATE_H];
    static uint16_t lut[LUT_N];
    static uint8_t dst[LATE_PITCH * LATE_H], wave[WAVE_N];
    static const char* const TAGS[3] = {"late_conv", "late_conv0", "late_haze0"};
    uint8_t* shapes[LQ_NSHAPES];
    uint8_t* lm = g_lm;
    ConvFn conv = (ConvFn)s[1];
    Conv0Fn conv0 = (Conv0Fn)s[4];
    HazeFn haze0 = (HazeFn)s[6];
    StampFn stamp2 = (StampFn)s[7], stamp01 = (StampFn)s[8];
    FlushFn end_frame = (FlushFn)s[9];
    const volatile uint32_t* stats =
        (const volatile uint32_t*)GetProcAddress(h, "blr_light_stats");
    int i, k, r;

    if (!stats) {
        printf("error no blr_light_stats\n");
        return 3;
    }
    for (i = 0; i < LQ_NSHAPES; ++i)
        shapes[i] = g_shape_buf[i];
    for (k = 0; k < 3; ++k) {
        g_seed = LQ_SEED;
        night_inputs(shapes);
        night_segment(stamp2, stamp01, lm, shapes);
        for (i = 0; i < 1 + LATE_W * LATE_H; ++i)
            src[i] = rnd();
        for (i = 0; i < LUT_N; ++i)
            lut[i] = (uint16_t)rnd();
        memset(dst, 0xAB, sizeof dst);
        if (k == 0) {
            conv(dst, LATE_PITCH, src + 1, lm + LQ_MARGIN, lut, LATE_W, LATE_H, 0);
            printf("%s %016llx %016llx\n", TAGS[k],
                   (unsigned long long)fnv64(dst, sizeof dst),
                   (unsigned long long)fnv64(lm, LQ_BYTES));
        } else if (k == 1) {
            r = conv0(dst, LATE_PITCH0, src + 1, lm + LQ_MARGIN, lut, LATE_HALFW,
                      LATE_ROWS, 0);
            printf("%s %d %016llx %016llx\n", TAGS[k], r,
                   (unsigned long long)fnv64(dst, sizeof dst),
                   (unsigned long long)fnv64(lm, LQ_BYTES));
        } else {
            r = haze0(dst, LATE_PITCH0, src + 1, lut, wave, 0, LATE_ROWS, 0);
            printf("%s %d %016llx\n", TAGS[k], r,
                   (unsigned long long)fnv64(lm, LQ_BYTES));
        }
        end_frame();
        printf("%s_stats %u %u %u %u\n", TAGS[k], stats[0], stats[1], stats[2],
               stats[3]);
    }
    return 0;
}

static void print_slots(const char* tag, int r, void* const* p, int n)
{
    int i;
    printf("%s %d", tag, r);
    for (i = 0; i < n; ++i)
        printf(" %08x", (unsigned)(uintptr_t)p[i]);
}

static int check_dll(const char* dll)
{
    static const char* const EXPORTS[11] = {
        "blr_bg_copy", "blr_convert", "blr_bg_flush", "blr_bg1_copy",
        "blr_convert0", "blr_haze", "blr_haze0", "blr_light_stamp2",
        "blr_light_stamp01", "blr_light_end_frame", "blr_light_sync"};
    HMODULE h = LoadLibraryA(dll);
    InitFn init;
    /* hooks_out[0..1], flush_out, more_out[0..3], night_out[0..3]: the
     * exe's slot order */
    void* s[11];
    void* const sent = (void*)(uintptr_t)0xA5A5A5A5u;
    int r, i, rc;
    if (!h) {
        printf("error LoadLibraryA %lu\n", GetLastError());
        return 2;
    }
    init = (InitFn)GetProcAddress(h, "blr_init");
    if (!init) {
        printf("error no blr_init\n");
        return 2;
    }
    /* the declined calls first: a successful blr_init starts the pool */
    for (i = 0; i < 11; ++i)
        s[i] = sent;
    r = init(3, s, &s[2], &s[3], &s[7]);
    print_slots("abi3", r, s, 11);
    printf("\n");
    r = init(4, s, NULL, &s[3], &s[7]);
    print_slots("nullflush", r, s, 11);
    printf("\n");
    r = init(4, s, &s[2], NULL, &s[7]);
    print_slots("nullmore", r, s, 11);
    printf("\n");
    r = init(4, s, &s[2], &s[3], NULL);
    print_slots("nullnight", r, s, 11);
    printf("\n");
    r = init(4, s, &s[2], &s[3], &s[7]);
    print_slots("abi4", r, s, 11);
    for (i = 0; i < 11; ++i)
        printf(" %08x", (unsigned)(uintptr_t)GetProcAddress(h, EXPORTS[i]));
    printf("\n");
    if (r != 1)
        return 0;
    rc = run_hooks(s);
    if (rc)
        return rc;
    rc = run_night(h, &s[7]);
    if (rc)
        return rc;
    return run_late(h, s);
}

int main(int argc, char** argv)
{
    int rc;
    setvbuf(stdout, NULL, _IONBF, 0);
    if (argc == 6 && !strcmp(argv[1], "imports"))
        rc = check_imports(argv[2], argv[3], (uint32_t)strtoul(argv[4], NULL, 16),
                           (uint32_t)strtoul(argv[5], NULL, 16));
    else if (argc == 3 && !strcmp(argv[1], "dll"))
        rc = check_dll(argv[2]);
    else {
        printf("error usage: loadcheck imports EXE ROOT IAT_VA STATUS_VA | dll DLL\n");
        rc = 1;
    }
    fflush(stdout);
    /* No orderly teardown: the mapped exe's imports (DDrawCompat among them)
     * and the DLL's pool threads need none in a test helper. */
    TerminateProcess(GetCurrentProcess(), (UINT)rc);
    return rc;
}
