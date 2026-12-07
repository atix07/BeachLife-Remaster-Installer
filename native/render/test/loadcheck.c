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
 *       Load BeachLifeRender.dll and call its blr_init (interface version 8:
 *       blr_init(abi, hooks_out[2], flush_out, more_out[4], night_out[4],
 *       ground_out[2], sprite_out[1], unlit_out[2], sprite01_out[2]))
 *       fourteen times, every slot pre-set to 0xA5A5A5A5 once before the
 *       first call (a decline must write nothing, so a write shows under
 *       every later tag), and print "<tag> <ret> <the eighteen slots: h0 h1
 *       flush m0..m3 n0..n3 g0 g1 s0 u0 u1 p0 p1>" for
 *       "abi4"       blr_init(4, ...): a version-4 exe, which must be
 *                    declined (its ground_out, sprite_out, unlit_out and
 *                    sprite01_out, which a version-4 exe never passes, are
 *                    pointers that would fault);
 *       "abi5"       blr_init(5, ...): a version-5 exe, declined (its
 *                    sprite_out, unlit_out and sprite01_out, never passed,
 *                    pointers that would fault);
 *       "abi6"       blr_init(6, ...): a version-6 exe, declined (its
 *                    unlit_out and sprite01_out, never passed, pointers that
 *                    would fault);
 *       "abi7"       blr_init(7, ...): a version-7 exe, declined (its
 *                    sprite01_out, never passed, a pointer that would fault);
 *       "abi9"       blr_init(9, ...) with every pointer valid: declined;
 *       "nullhooks"  blr_init(8, NULL, &flush, more, night, ground, sprite,
 *                    unlit, sprite01),
 *       "nullflush"  .. "nullsprite01": each of the eight pointers NULL in
 *                    turn (hooks, flush, more, night, ground, sprite,
 *                    unlit, sprite01): declined too;
 *       "abi8"       blr_init(8, hooks, &flush, more, night, ground, sprite,
 *                    unlit, sprite01), followed by the DLL's own exports in
 *                    slot order (bg conv bgflush bg1 conv0 haze haze0
 *                    light_stamp2 light_stamp01 light_end_frame light_sync
 *                    bg_dirty bg_unmap sprite2 convertu convert0u sprite01
 *                    sprite01k).
 *       When blr_init(8) returned 1, it writes the game's colour globals at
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
 *       counters>". Then the background cache (version 5, run_bgcache), on
 *       one 128 x 128 tile in a mapped 64 KB view (a pagefile-backed
 *       section, as the game's tiles are views) and a tinted zoom-2 copy of
 *       part of it, its counters read from the exported DATA symbol
 *       blr_bg_cache_stats: the same call in two frames (copy hook, then the
 *       flush) and "bgcache <frame 2's served> <hex of the destination after
 *       frame 2>", "bgbuilt <frame 1's built> <frame 2's built>"; the same
 *       pixels in a 64 KB-aligned PRIVATE buffer (VirtualAlloc: not a view,
 *       as a --wide-zoom fill tile), two more frames: "bgprivate <frame 4's
 *       served> <frame 3's built> <frame 4's built> <1 if both destinations
 *       equal frame 2's>"; the unmap hook with the tile as its frame's first
 *       argument, "bgunmap <blocks held> <unmaps>"; the call queued again,
 *       then the dirty hook (site 0): "bgdirtyflush <1 if the hook had already
 *       written the destination, as frame 2 did>", the frame's flush, the
 *       dirty hook for the other twelve sites' return addresses and an
 *       unknown one, then a frame: "bgdirty <its served>" and "bgsites
 *       <writes> <the thirteen site counts>"; last the switch
 *       blr_bg_cache_ctl: "bgctl <its value at start> <the mode after
 *       writing 0 and a frame> <after writing 2 and a frame>". Then the
 *       sprite hook (version 6, run_sprite): one RLE frame, a palette and a
 *       work buffer from SP_SEED; the 565 masks written at 0x005881CC /
 *       0x005881CE, an unclipped (P1) call, "sprite_p1 <ret> <hex of the
 *       buffer>"; the buffer reset, the 555 masks written, a clipped (P3)
 *       call, "sprite_p3 <ret> <hex>". Last the unlit conversions (version
 *       7, run_unlit), on a LUT and work pixels from UL_SEED (the first
 *       dword is the one before the work buffer), per format: "convu_565
 *       <ret> <hex>" and "conv0u_565 <ret> <hex>" on small passes,
 *       "bigconvu_565 <ret> <fnv>", "overconvu_565 <ret> <fnv>" (rows
 *       overlapping: pitch < 2 * width) and "bigconv0u_565 <ret> <fnv>" over
 *       BLR_MIN_PARALLEL_PIXELS (and _555); then "unlitgates <ret>..." for 8
 *       calls that break a gate and "unlitgatesclean <1 if none wrote
 *       anything>". Last the zoom 0/1 sprite hooks (version 8,
 *       run_sprite01): one RLE frame, a palette and a 1:1 work buffer from
 *       S1_SEED, five calls each from the initial buffer, the masks and the
 *       keyline dword (0x005881D4, a junk high word) written before each:
 *       "sprite01_p1 <ret> <hex>" (blr_sprite01, 565, P1), "sprite01_p2"
 *       (555, P2 with col1 < w), "sprite01k_p1" (blr_sprite01k, 565, key
 *       0xA5A5FFFF), "sprite01k_p1b" (555, key 0x5A5A7FFF), "sprite01k_p2"
 *       (the same, P2). The pytest tests regenerate the same inputs and
 *       compare with the x64 test library.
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

typedef int(__cdecl* InitFn)(uint32_t, void**, void**, void**, void**, void**,
                             void**, void**, void**);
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

/* blr_bg_dirty / blr_bg_unmap: the exe's saved frame (dll.c BlrHookFrame) */
typedef struct {
    uint32_t edi, esi, ebp, esp, ebx, edx, ecx, eax, eflags, ret, args[1];
} HookFrame;
typedef void(__cdecl* GroundFn)(const HookFrame*);

/* blr_sprite2, blr_sprite01 and blr_sprite01k: the 14 arguments of
 * 0x00405B20 / 0x00403F60 / 0x00402880 (wb, rle, pal, stride, x, y, w, h,
 * col0, row0, col1, row1, depth, k0) */
typedef uint32_t(__cdecl* SpriteFn)(uint32_t*, const int8_t*, const uint16_t*,
                                    int32_t, int32_t, int32_t, int32_t, int32_t,
                                    int32_t, int32_t, int32_t, int32_t, uint32_t,
                                    int32_t);

/* blr_convertu / blr_convert0u: dst, pitch, src, lut, width or halfw, rows,
 * is555 */
typedef int(__cdecl* ConvUFn)(uint8_t*, uint32_t, const uint32_t*, const uint16_t*,
                              uint32_t, uint32_t, uint32_t);

static const char* const NAMES[4] = {"LoadLibraryA", "GetProcAddress",
                                     "GetCurrentThread",
                                     "SetThreadAffinityMask"};

#define EXE_BASE 0x00400000u
#define COLOURS_LO 0x005881CCu       /* mask_quart, then mask_half; the keyline
                                      * dword at 0x005881D4 */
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

/* run_bgcache (test_fast_render_patch.py mirrors these) */
#define BGC_SEED 0x2545F491u
#define BGC_TILE 128
#define BGC_SX 2
#define BGC_SY 4
#define BGC_W 60
#define BGC_H 40
#define BGC_DX 2
#define BGC_DY 2
#define BGC_DSTRIDE 32
#define BGC_DROWS 22
#define BGC_DST (BGC_DSTRIDE * BGC_DROWS)
/* BlrBgcStats (bgcache.h), as dwords */
#define ST_MODE 0
#define ST_SERVED 5
#define ST_BUILT 6
#define ST_BLOCKS 7
#define ST_WRITES 8
#define ST_UNMAPS 9
#define ST_SITES 12
#define NSITES 13

/* run_sprite (test_fast_render_patch.py mirrors these) */
#define SP_SEED 0x6C8E9CF5u
#define SP_W 40
#define SP_H 30
#define SP_STRIDE 48
#define SP_ROWS 24
#define SP_X 7
#define SP_Y 5
#define SP_TAIL_N 8             /* copies of 0x10, 0x30..0x3F after the rows */

/* run_sprite01 (test_fast_render_patch.py mirrors these) */
#define S1_SEED 0x2F6B3A1Du
#define S1_W 40
#define S1_H 30
#define S1_STRIDE 48
#define S1_ROWS 40
#define S1_X 4
#define S1_Y 5
#define S1_KEY1 0xA5A5FFFFu             /* junk high words */
#define S1_KEY2 0x5A5A7FFFu
#define VA_KEYLINE 0x005881D4u

/* run_unlit (test_fast_render_patch.py mirrors these) */
#define UL_SEED 0x51ED270Bu
#define UW 24
#define UROWS 5
#define UPITCH (2 * UW + 8)
#define U0W 9
#define U0ROWS 4
#define U0PITCH (4 * U0W + 8)
#define UBIGW 512
#define UBIGROWS 130
#define UBIGPITCH (2 * UBIGW + 4)
#define UOVW 256
#define UOVROWS 260
#define UOVPITCH (2 * UOVW - 2)         /* overlapping rows */
#define UB0W 200
#define UB0ROWS 170
#define UB0PITCH (4 * UB0W + 8)
#define UN (2 * UB0W * UB0ROWS)         /* the largest pass's work pixels */
#define UBDST (UB0PITCH * 2 * UB0ROWS)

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
 * whose pass reads (or, past the hook, clears) the light map. s: the
 * eighteen slots. */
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

/* The dirty hook's sites as their return addresses (call site + 5), in site
 * order (dll.c DIRTY_RET). */
static const uint32_t DIRTY_RETS[NSITES] = {
    0x00414461u, 0x004151E6u, 0x004151F7u, 0x00414C03u, 0x00415883u,
    0x00415861u, 0x004324E4u, 0x00432552u, 0x0043258Bu, 0x00432602u,
    0x0041A123u, 0x00418AEDu, 0x0041F2AFu};

/* The background cache through the hooks (version 5). s: the eighteen
 * slots (version 8). */
static int run_bgcache(HMODULE h, void* const* s)
{
    static uint32_t dst[BGC_DST], frame2[BGC_DST];
    static uint8_t table[BGC_TILE * BGC_TILE];
    BgFn bg = (BgFn)s[0];
    FlushFn flush = (FlushFn)s[2];
    GroundFn dirty = (GroundFn)s[11], unmap = (GroundFn)s[12];
    const volatile uint32_t* st =
        (const volatile uint32_t*)GetProcAddress(h, "blr_bg_cache_stats");
    volatile uint32_t* ctl = (volatile uint32_t*)GetProcAddress(h, "blr_bg_cache_ctl");
    uint32_t *tile, *priv, built1, start, mode0, mode2, t1c, pbuilt3, pbuilt4;
    uint16_t quart, half, t1a;
    HANDLE section;
    HookFrame f;
    char tag[32];
    int i, written, psame;

    if (!st || !ctl) {
        printf("error no blr_bg_cache_stats / blr_bg_cache_ctl\n");
        return 3;
    }
    /* the tile is a mapped view, as the game's (the cache serves nothing
     * else); priv is aligned like one but private, as a --wide-zoom fill
     * tile could be (never served) */
    section = CreateFileMappingA(INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE, 0,
                                 4 * BGC_TILE * BGC_TILE, NULL);
    tile = section ? (uint32_t*)MapViewOfFile(section, FILE_MAP_ALL_ACCESS, 0, 0,
                                              4 * BGC_TILE * BGC_TILE)
                   : NULL;
    priv = (uint32_t*)VirtualAlloc(NULL, 4 * BGC_TILE * BGC_TILE,
                                   MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!tile || ((uintptr_t)tile & 0xFFFF) || !priv || ((uintptr_t)priv & 0xFFFF)) {
        printf("error tile %08x %08x\n", (unsigned)(uintptr_t)tile,
               (unsigned)(uintptr_t)priv);
        return 3;
    }
    g_seed = BGC_SEED;
    quart = (uint16_t)rnd();
    half = (uint16_t)rnd();
    t1a = (uint16_t)rnd();
    t1c = rnd();
    *(volatile uint16_t*)0x005881CCu = quart;
    *(volatile uint16_t*)0x005881CEu = half;
    *(volatile uint16_t*)0x0058881Au = t1a;
    *(volatile uint32_t*)0x0058881Cu = t1c;
    for (i = 0; i < BGC_TILE * BGC_TILE; ++i)
        tile[i] = rnd();
    for (i = 0; i < BGC_TILE * BGC_TILE; ++i)
        table[i] = (uint8_t)(rnd() & 1);            /* the sea's modes */
    start = *ctl;
    memset(&f, 0, sizeof f);

    /* frame 1 builds the tile's block, frame 2 is served from it */
    memset(dst, 0xAB, sizeof dst);
    bg(tile, BGC_TILE, dst, BGC_DSTRIDE, BGC_SX, BGC_SY, BGC_DX, BGC_DY, BGC_W,
       BGC_H, table);
    flush();
    built1 = st[ST_BUILT];
    memset(dst, 0xAB, sizeof dst);
    bg(tile, BGC_TILE, dst, BGC_DSTRIDE, BGC_SX, BGC_SY, BGC_DX, BGC_DY, BGC_W,
       BGC_H, table);
    flush();
    sprintf_s(tag, sizeof tag, "bgcache %u", st[ST_SERVED]);
    print_hex(tag, (const uint8_t*)dst, sizeof dst);
    printf("bgbuilt %u %u\n", built1, st[ST_BUILT]);
    memcpy(frame2, dst, sizeof dst);

    /* the same pixels in the private buffer, two frames: never given a
     * block, and the same destination */
    memcpy(priv, tile, 4 * BGC_TILE * BGC_TILE);
    memset(dst, 0xAB, sizeof dst);
    bg(priv, BGC_TILE, dst, BGC_DSTRIDE, BGC_SX, BGC_SY, BGC_DX, BGC_DY, BGC_W,
       BGC_H, table);
    flush();
    pbuilt3 = st[ST_BUILT];
    psame = !memcmp(dst, frame2, sizeof dst);
    memset(dst, 0xAB, sizeof dst);
    bg(priv, BGC_TILE, dst, BGC_DSTRIDE, BGC_SX, BGC_SY, BGC_DX, BGC_DY, BGC_W,
       BGC_H, table);
    flush();
    pbuilt4 = st[ST_BUILT];
    psame = psame && !memcmp(dst, frame2, sizeof dst);
    printf("bgprivate %u %u %u %d\n", st[ST_SERVED], pbuilt3, pbuilt4, psame);

    /* the unmap hook drops the tile's block (published at the frame's end) */
    f.args[0] = (uint32_t)(uintptr_t)tile;
    unmap(&f);
    flush();
    printf("bgunmap %u %u\n", st[ST_BLOCKS], st[ST_UNMAPS]);

    /* a call queued (its block marked, not built), then the dirty hook */
    memset(dst, 0xAB, sizeof dst);
    bg(tile, BGC_TILE, dst, BGC_DSTRIDE, BGC_SX, BGC_SY, BGC_DX, BGC_DY, BGC_W,
       BGC_H, table);
    f.ret = DIRTY_RETS[0];
    dirty(&f);
    written = !memcmp(dst, frame2, sizeof dst);
    flush();
    printf("bgdirtyflush %d\n", written);
    for (i = 1; i < NSITES; ++i) {
        f.ret = DIRTY_RETS[i];
        dirty(&f);
    }
    f.ret = 0x00401000u;                            /* no site's */
    dirty(&f);
    bg(tile, BGC_TILE, dst, BGC_DSTRIDE, BGC_SX, BGC_SY, BGC_DX, BGC_DY, BGC_W,
       BGC_H, table);
    flush();
    printf("bgdirty %u\n", st[ST_SERVED]);
    printf("bgsites %u", st[ST_WRITES]);
    for (i = 0; i < NSITES; ++i)
        printf(" %u", st[ST_SITES + i]);
    printf("\n");

    /* the switch, applied at the next frame's end */
    *ctl = 0;
    flush();
    mode0 = st[ST_MODE];
    *ctl = 2;
    flush();
    mode2 = st[ST_MODE];
    printf("bgctl %u %u %u\n", start, mode0, mode2);
    return 0;
}

/* A sprite frame from `seed`: w x h of RLE (runs and skips of 1..20, every
 * mode), SP_TAIL_N copies of 0x10 0x30..0x3F after it, 64 palette words, and
 * n work-buffer dwords whose depths are 0x1000 +- 32. */
static void sprite_inputs(uint32_t seed, int w, int h, uint8_t* shape, uint16_t* pal,
                          uint32_t* wb0, int n)
{
    uint8_t* out = shape;
    int row, i, k;

    g_seed = seed;
    for (row = 0; row < h; ++row) {
        int col = 0;
        while (col < w) {
            uint32_t v = rnd();
            int len = 1 + (int)((v >> 8) % (uint32_t)min_i(w - col, 20));
            if (v & 1) {
                *out++ = (uint8_t)len;
                for (i = 0; i < len; ++i)
                    *out++ = (uint8_t)rnd();
            } else {
                *out++ = (uint8_t)-len;
            }
            col += len;
        }
    }
    for (k = 0; k < SP_TAIL_N; ++k) {
        *out++ = 0x10;
        for (i = 0; i < 16; ++i)
            *out++ = (uint8_t)(0x30 + i);
    }
    for (i = 0; i < 64; ++i)
        pal[i] = (uint16_t)rnd();
    for (i = 0; i < n; ++i) {
        uint32_t hi = 0x1000u + rnd() % 64u - 32u;
        uint32_t lo = rnd() & 0xFFFFu;
        wb0[i] = (hi << 16) | lo;
    }
}

/* The sprite hook (version 6): two calls on the same inputs, each from the
 * initial buffer, the masks rewritten before each (the hook reads them at
 * every call). */
static int run_sprite(void* hook)
{
    static uint8_t shape[SP_H * 2 * SP_W + 17 * SP_TAIL_N];
    static uint16_t pal[64];
    static uint32_t wb0[SP_STRIDE * SP_ROWS], wb[SP_STRIDE * SP_ROWS];
    SpriteFn sprite = (SpriteFn)hook;
    uint32_t r;

    sprite_inputs(SP_SEED, SP_W, SP_H, shape, pal, wb0, SP_STRIDE * SP_ROWS);

    /* P1: unclipped, k0 crossing zero, the 565 masks */
    *(volatile uint16_t*)0x005881CCu = 0xE79Cu;
    *(volatile uint16_t*)0x005881CEu = 0xF7DEu;
    memcpy(wb, wb0, sizeof wb);
    r = sprite(wb, (const int8_t*)shape, pal, SP_STRIDE, SP_X, SP_Y, SP_W, SP_H,
               0, 0, SP_W, SP_H, 0x1000u, -3);
    print_ret_hex("sprite_p1", (int)r, (const uint8_t*)wb, sizeof wb);

    /* P3: top, right and bottom clips, the 555 masks */
    *(volatile uint16_t*)0x005881CCu = 0x739Cu;
    *(volatile uint16_t*)0x005881CEu = 0x7BDEu;
    memcpy(wb, wb0, sizeof wb);
    r = sprite(wb, (const int8_t*)shape, pal, SP_STRIDE, SP_X, SP_Y + 3, SP_W,
               SP_H, 0, 3, SP_W - 7, SP_H - 4, 0x1000u, 2);
    print_ret_hex("sprite_p3", (int)r, (const uint8_t*)wb, sizeof wb);
    return 0;
}

/* One zoom 0/1 sprite call from the initial buffer, after writing the masks
 * and the keyline dword; prints "<tag> <ret> <hex of the buffer>". */
static void sprite01_call(const char* tag, SpriteFn sprite, uint16_t m1, uint16_t m2,
                          uint32_t key, const uint8_t* shape, const uint16_t* pal,
                          const uint32_t* wb0, uint32_t* wb, size_t bytes, int clipped)
{
    uint32_t r;
    *(volatile uint16_t*)0x005881CCu = m1;
    *(volatile uint16_t*)0x005881CEu = m2;
    *(volatile uint32_t*)VA_KEYLINE = key;
    memcpy(wb, wb0, bytes);
    if (!clipped)       /* P1: unclipped, k0 crossing zero */
        r = sprite(wb, (const int8_t*)shape, pal, S1_STRIDE, S1_X, S1_Y, S1_W, S1_H, 0, 0,
                   S1_W, S1_H, 0x1000u, -3);
    else                /* P2: left, top and bottom clips, col1 < w */
        r = sprite(wb, (const int8_t*)shape, pal, S1_STRIDE, S1_X, S1_Y + 2, S1_W, S1_H, 5,
                   2, S1_W - 6, S1_H - 1, 0x1000u, 2);
    print_ret_hex(tag, (int)r, (const uint8_t*)wb, bytes);
}

/* The zoom 0/1 sprite hooks (version 8): five calls on the same inputs,
 * each from the initial buffer, the masks and the keyline dword rewritten
 * before each (the hooks read them at every call). */
static int run_sprite01(void* hook, void* hook_k)
{
    static uint8_t shape[S1_H * 2 * S1_W + 17 * SP_TAIL_N];
    static uint16_t pal[64];
    static uint32_t wb0[S1_STRIDE * S1_ROWS], wb[S1_STRIDE * S1_ROWS];
    SpriteFn plain = (SpriteFn)hook, keyed = (SpriteFn)hook_k;

    sprite_inputs(S1_SEED, S1_W, S1_H, shape, pal, wb0, S1_STRIDE * S1_ROWS);
    sprite01_call("sprite01_p1", plain, 0xE79Cu, 0xF7DEu, 0, shape, pal, wb0, wb,
                  sizeof wb, 0);
    sprite01_call("sprite01_p2", plain, 0x739Cu, 0x7BDEu, 0, shape, pal, wb0, wb,
                  sizeof wb, 1);
    sprite01_call("sprite01k_p1", keyed, 0xE79Cu, 0xF7DEu, S1_KEY1, shape, pal, wb0, wb,
                  sizeof wb, 0);
    sprite01_call("sprite01k_p1b", keyed, 0x739Cu, 0x7BDEu, S1_KEY2, shape, pal, wb0, wb,
                  sizeof wb, 0);
    sprite01_call("sprite01k_p2", keyed, 0x739Cu, 0x7BDEu, S1_KEY2, shape, pal, wb0, wb,
                  sizeof wb, 1);
    return 0;
}

/* The unlit conversions (version 7): the hooks called as the exe's thunks
 * call them, with the frame's seven values. */
static int run_unlit(void* convu_hook, void* conv0u_hook)
{
    static uint16_t lut[LUT_N];
    static uint32_t src[1 + UN];                /* [0]: the dword before src */
    static uint8_t dst[UPITCH * UROWS + 16], dst0[U0PITCH * 2 * U0ROWS + 16];
    static uint8_t bdst[UBDST];
    ConvUFn convu = (ConvUFn)convu_hook, conv0u = (ConvUFn)conv0u_hook;
    const uint32_t* s = src + 1;
    int i, r, is555, g[8];

    g_seed = UL_SEED;
    for (i = 0; i < LUT_N; ++i)
        lut[i] = (uint16_t)rnd();
    for (i = 0; i < 1 + UN; ++i)
        src[i] = rnd();
    for (is555 = 0; is555 < 2; ++is555) {
        const char* fmt = is555 ? "555" : "565";
        char tag[32];
        memset(dst, 0xAB, sizeof dst);
        r = convu(dst, UPITCH, s, lut, UW, UROWS, (uint32_t)is555);
        sprintf_s(tag, sizeof tag, "convu_%s", fmt);
        print_ret_hex(tag, r, dst, sizeof dst);
        memset(dst0, 0xAB, sizeof dst0);
        r = conv0u(dst0, U0PITCH, s, lut, U0W, U0ROWS, (uint32_t)is555);
        sprintf_s(tag, sizeof tag, "conv0u_%s", fmt);
        print_ret_hex(tag, r, dst0, sizeof dst0);
        /* over BLR_MIN_PARALLEL_PIXELS: through the DLL's pool, except the
         * overlapping rows (one thread) */
        memset(bdst, 0xAB, sizeof bdst);
        r = convu(bdst, UBIGPITCH, s, lut, UBIGW, UBIGROWS, (uint32_t)is555);
        sprintf_s(tag, sizeof tag, "bigconvu_%s", fmt);
        print_fnv(tag, r, bdst, sizeof bdst);
        memset(bdst, 0xAB, sizeof bdst);
        r = convu(bdst, UOVPITCH, s, lut, UOVW, UOVROWS, (uint32_t)is555);
        sprintf_s(tag, sizeof tag, "overconvu_%s", fmt);
        print_fnv(tag, r, bdst, sizeof bdst);
        memset(bdst, 0xAB, sizeof bdst);
        r = conv0u(bdst, UB0PITCH, s, lut, UB0W, UB0ROWS, (uint32_t)is555);
        sprintf_s(tag, sizeof tag, "bigconv0u_%s", fmt);
        print_fnv(tag, r, bdst, sizeof bdst);
    }

    /* every gate broken once: each returns 0 and writes nothing */
    memset(dst, 0xAB, sizeof dst);
    memset(dst0, 0xAB, sizeof dst0);
    g[0] = convu(dst, UPITCH, s, lut, UW - 1, UROWS, 0);          /* odd */
    g[1] = convu(dst, UPITCH, s, lut, 0, UROWS, 0);
    g[2] = convu(dst, UPITCH, s, lut, UW, 0, 0);
    g[3] = convu(dst, UPITCH, s, lut, UW, 0u - 88u, 0);           /* H < 88 */
    g[4] = conv0u(dst0, U0PITCH, s, lut, 0, U0ROWS, 0);
    g[5] = conv0u(dst0, U0PITCH, s, lut, U0W, 0, 0);
    g[6] = conv0u(dst0, 4 * U0W - 1, s, lut, U0W, U0ROWS, 0);     /* pitch */
    g[7] = conv0u(dst0, U0PITCH, s, lut, U0W, (0u - 88u) >> 1, 0);
    printf("unlitgates");
    for (i = 0; i < 8; ++i)
        printf(" %d", g[i]);
    printf("\n");
    printf("unlitgatesclean %d\n", all_bytes(dst, sizeof dst, 0xAB) &&
                                       all_bytes(dst0, sizeof dst0, 0xAB));
    return 0;
}

/* blr_init's slots (version 8) */
#define NSLOTS 18

static void print_slots(const char* tag, int r, void* const* p, int n)
{
    int i;
    printf("%s %d", tag, r);
    for (i = 0; i < n; ++i)
        printf(" %08x", (unsigned)(uintptr_t)p[i]);
}

static int check_dll(const char* dll)
{
    static const char* const EXPORTS[NSLOTS] = {
        "blr_bg_copy", "blr_convert", "blr_bg_flush", "blr_bg1_copy",
        "blr_convert0", "blr_haze", "blr_haze0", "blr_light_stamp2",
        "blr_light_stamp01", "blr_light_end_frame", "blr_light_sync",
        "blr_bg_dirty", "blr_bg_unmap", "blr_sprite2", "blr_convertu",
        "blr_convert0u", "blr_sprite01", "blr_sprite01k"};
    HMODULE h = LoadLibraryA(dll);
    InitFn init;
    /* hooks_out[0..1], flush_out, more_out[0..3], night_out[0..3],
     * ground_out[0..1], sprite_out[0], unlit_out[0..1], sprite01_out[0..1]:
     * the exe's slot order */
    void* s[NSLOTS];
    void* const sent = (void*)(uintptr_t)0xA5A5A5A5u;
    void** const bad = (void**)sent;            /* a pointer that would fault */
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
    for (i = 0; i < NSLOTS; ++i)
        s[i] = sent;
    r = init(4, s, &s[2], &s[3], &s[7], bad, bad, bad, bad);
    print_slots("abi4", r, s, NSLOTS);
    printf("\n");
    r = init(5, s, &s[2], &s[3], &s[7], &s[11], bad, bad, bad);
    print_slots("abi5", r, s, NSLOTS);
    printf("\n");
    r = init(6, s, &s[2], &s[3], &s[7], &s[11], &s[13], bad, bad);
    print_slots("abi6", r, s, NSLOTS);
    printf("\n");
    r = init(7, s, &s[2], &s[3], &s[7], &s[11], &s[13], &s[14], bad);
    print_slots("abi7", r, s, NSLOTS);
    printf("\n");
    r = init(9, s, &s[2], &s[3], &s[7], &s[11], &s[13], &s[14], &s[16]);
    print_slots("abi9", r, s, NSLOTS);
    printf("\n");
    r = init(8, NULL, &s[2], &s[3], &s[7], &s[11], &s[13], &s[14], &s[16]);
    print_slots("nullhooks", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, NULL, &s[3], &s[7], &s[11], &s[13], &s[14], &s[16]);
    print_slots("nullflush", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, &s[2], NULL, &s[7], &s[11], &s[13], &s[14], &s[16]);
    print_slots("nullmore", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, &s[2], &s[3], NULL, &s[11], &s[13], &s[14], &s[16]);
    print_slots("nullnight", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, &s[2], &s[3], &s[7], NULL, &s[13], &s[14], &s[16]);
    print_slots("nullground", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, &s[2], &s[3], &s[7], &s[11], NULL, &s[14], &s[16]);
    print_slots("nullsprite", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, &s[2], &s[3], &s[7], &s[11], &s[13], NULL, &s[16]);
    print_slots("nullunlit", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, &s[2], &s[3], &s[7], &s[11], &s[13], &s[14], NULL);
    print_slots("nullsprite01", r, s, NSLOTS);
    printf("\n");
    r = init(8, s, &s[2], &s[3], &s[7], &s[11], &s[13], &s[14], &s[16]);
    print_slots("abi8", r, s, NSLOTS);
    for (i = 0; i < NSLOTS; ++i)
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
    rc = run_late(h, s);
    if (rc)
        return rc;
    rc = run_bgcache(h, s);
    if (rc)
        return rc;
    rc = run_sprite(s[13]);
    if (rc)
        return rc;
    rc = run_unlit(s[14], s[15]);
    if (rc)
        return rc;
    return run_sprite01(s[16], s[17]);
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
