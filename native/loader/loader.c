/* ijl15.dll: the remaster's runtime loader. tools/build_render_dll.py
 * --loader builds it.
 *
 * The loader takes the place of the game's ijl15.dll, Intel's JPEG library.
 * The player's own library is renamed ijl15_game.dll beside it, and:
 *
 * The proxy. The six exports (ijl15.def, ordinals 1..6 by the original
 * names) are naked tail-jumps through this DLL's import slots for the same
 * ordinals of ijl15_game.dll (ijl15_game.def, a static import: Windows loads
 * the library with the loader and names it when it is missing). The stack
 * the library sees is the caller's, untouched, so the calling convention
 * does not matter. Each export first tests the loader's own status flag
 * (g_status, never the game's 0x0060BFF8: another host has nothing mapped
 * there) and refuses, reason 7, when it is not 1, i.e. when the patch was
 * never applied. The observe build (BLR_OBSERVE) leaves the test out.
 *
 * The trigger. DllMain(DLL_PROCESS_ATTACH) finds msvcrt.dll!__set_app_type
 * (msvcrt is mapped before any DllMain runs when the exe imports it), keeps
 * its first five bytes and writes `E9 rel32` to set_app_type_hook. When the
 * hook cannot be armed (no msvcrt, no export, a page that cannot be made
 * writable) in the game's process -- the main module at 0x00400000 with an
 * image that reaches 0x0060C000 -- DllMain logs one line and returns FALSE:
 * Windows (and Wine) then refuse to start the exe, as when the loader is
 * missing, and the stock code never runs on the remastered data. In any
 * other process (the tests' passcheck.exe) it returns TRUE unhooked. The
 * game's startup calls that function first, from 0x004EE953 (return address
 * 0x004EE959), before its static constructors and WinMain. The hook is an
 * ordinary cdecl function entered with the caller's frame as it is (the
 * jump replaced the callee's first instruction), so the compiler keeps the
 * callee-saved registers and _ReturnAddress() is the caller's return
 * address. No instruction is decoded and no trampoline is built. Windows'
 * parallel loader may still have worker threads at DllMain time, but none
 * of them calls __set_app_type (only a program's own startup does), so the
 * hook only ever runs on the thread that starts the program.
 *
 * Each time the hook is entered it runs the checks on BeachLifeRemaster.blp
 * beside the exe (the format: installer/blp.py, whose load / apply are the
 * model this code ports), in this order, stopping at the first failure with
 * nothing written:
 *
 *   1 the file is there and can be read          reason 1 (no patch file)
 *   2 it is well formed, version 1, checksum,    reason 2 (damaged patch file)
 *     every site, import slot and zero range
 *     ends at or below 0x0060C000, every string
 *     lies between the tables and the block
 *   3 the main module is at 0x00400000 and its   reason 3 (another build of
 *     image reaches 0x0060C000; every address      the game)
 *     the file names is inside the image and
 *     readable; the build ranges hash as recorded
 *   4 every site's original bytes hash as        reason 4 (different code)
 *     recorded
 *   5 the import slots and the zero ranges are   reason 5 (memory in use)
 *     zero (and the imports can be resolved)
 *   then the block is allocated                  reason 6 (out of memory)
 *
 * All pass: the relocations are applied to the loader's private copy of the
 * file, the sites are written (each page made writable for the write and
 * put back after), the imports resolved into their slots, the block copied
 * in and made read-and-execute, the instruction cache flushed; then the
 * game's dwords 0x0060BFF8 (1) and 0x0060BFFC (the block's address) record
 * it for tools, g_status becomes 1, the hook is removed for good and the
 * call goes through. A failure with the game's startup as the caller (the
 * return address 0x004EE959) is refused; with any other caller the call is
 * passed through (unhook, call, re-hook) and the hook stays armed. Once
 * anything has been written, a failure is refused whoever the caller.
 *
 * Refusing: log `refused: <reason> at 0x%08X`, the message box, then
 * ExitProcess(3).
 *
 * Report mode (tests): with the environment variable BLR_LOADER_REPORT set
 * to a file path, the loader writes `key=value` lines there after applying
 * or refusing (status, reason, at, block, sites, build, blockhash, imports)
 * and ends the process with 0 (applied) or 3 (refused), with no message box.
 * The hook's run of the game ends at the trigger, before WinMain.
 *
 * Paths are wide-character (GetModuleFileNameW, CreateFileW), so a game
 * folder named outside the system code page is still found.
 *
 * No C runtime: kernel32 and user32 only, an own entry point, own memcpy /
 * memset loops, no /GS cookie, small stack frames (no __chkstk), no 64-bit
 * multiply or shift helpers (__emulu, and 64-bit adds and compares only).
 */
#include <windows.h>
#include <intrin.h>

#pragma intrinsic(_ReturnAddress, __emulu)

#define BLR_TRIGGER_RET 0x004EE959u
#define BLR_IMAGE_BASE 0x00400000u
#define BLR_IMAGE_END 0x0060C000u       /* .data's end: the image must reach it, and
                                           no site, slot or zero range passes it */
#define BLR_STATUS_VA 0x0060BFF8u       /* 1 once applied */
#define BLR_BLOCK_RECORD_VA 0x0060BFFCu /* the block's address */
#define BLR_LOG_NAME L"BeachLifeRemaster.log"
#define BLR_BLP_NAME L"BeachLifeRemaster.blp"
#define BLR_REPORT_ENV L"BLR_LOADER_REPORT"
#define BLR_PATH_CAP (MAX_PATH + 32)    /* WCHARs, for any path built here */
#define BLR_MAX_FILE (1u << 20)         /* blp.MAX_FILE; a version-1 file is ~46 KB */

/* The format, version 1 (installer/blp.py). */
#define BLP_MAGIC 0x50524C42u           /* "BLRP" */
#define BLP_VERSION 1u
#define BLP_HEADER 0x50u
#define BLP_SITE 20u
#define BLP_RELOC 8u
#define BLP_IMPORT 12u
#define BLP_RANGE 8u

/* The refusal reasons (constraints.md, codes 1..7). */
#define BLR_NO_FILE 1
#define BLR_DAMAGED 2
#define BLR_OTHER_BUILD 3
#define BLR_DIFFERENT_CODE 4
#define BLR_IN_USE 5
#define BLR_NO_MEMORY 6
#define BLR_NOT_APPLIED 7

static const char *const g_reasons[8] = {
    "applied", "no patch file", "damaged patch file", "another build of the game",
    "different code", "memory in use", "out of memory", "not applied",
};

/* The compiler may emit calls to these for copies and clears; with no C
 * runtime they are ours. */
#pragma function(memcpy, memset)
void *__cdecl memcpy(void *dst, const void *src, size_t n)
{
    volatile unsigned char *d = (volatile unsigned char *)dst;
    const volatile unsigned char *s = (const volatile unsigned char *)src;
    while (n--)
        *d++ = *s++;
    return dst;
}

void *__cdecl memset(void *dst, int c, size_t n)
{
    volatile unsigned char *d = (volatile unsigned char *)dst;
    while (n--)
        *d++ = (unsigned char)c;
    return dst;
}

/* 1 once the patch is applied. The exports read it. */
static volatile LONG g_status;

typedef unsigned __int64 U64;

/* ------------------------------------------------------------------- hash */

/* FNV-1a 64 in two dwords: h * 0x100000001B3 is h * 0x1B3 + (h << 40). */
typedef struct {
    DWORD lo, hi;
} Hash64;

static void fnv_init(Hash64 *h)
{
    h->lo = 0x84222325u;
    h->hi = 0xCBF29CE4u;
}

static void fnv_bytes(Hash64 *h, const unsigned char *p, DWORD n)
{
    DWORD lo = h->lo, hi = h->hi;
    while (n--) {
        U64 t;
        lo ^= *p++;
        t = __emulu(lo, 0x1B3u);
        hi = (DWORD)(t >> 32) + hi * 0x1B3u + (lo << 8);
        lo = (DWORD)t;
    }
    h->lo = lo;
    h->hi = hi;
}

static const unsigned char *game(DWORD va)
{
    return (const unsigned char *)(UINT_PTR)va;
}

/* Little-endian dwords, bytewise: the file's fields are not all aligned. */
static DWORD rd32(const unsigned char *p)
{
    return (DWORD)p[0] | ((DWORD)p[1] << 8) | ((DWORD)p[2] << 16) | ((DWORD)p[3] << 24);
}

static void wr32(unsigned char *p, DWORD v)
{
    p[0] = (unsigned char)v;
    p[1] = (unsigned char)(v >> 8);
    p[2] = (unsigned char)(v >> 16);
    p[3] = (unsigned char)(v >> 24);
}

/* ------------------------------------------------------------------ files */

/* `name` in the exe's folder (GetModuleFileNameW(NULL)) into out[cap]
 * WCHARs. 0 when the path does not fit. */
static int exe_folder_path(const WCHAR *name, WCHAR *out, DWORD cap)
{
    DWORD n = GetModuleFileNameW(NULL, out, cap);
    DWORD cut = 0, i, len = 0;
    if (n == 0 || n >= cap)
        return 0;
    for (i = 0; i < n; i++)
        if (out[i] == L'\\' || out[i] == L'/')
            cut = i + 1;
    while (name[len])
        len++;
    if (cut + len + 1 > cap)
        return 0;
    memcpy(out + cut, name, (len + 1) * sizeof(WCHAR));
    return 1;
}

/* Append one line to BeachLifeRemaster.log beside the exe; silent when the
 * file cannot be opened (a folder the player cannot write to). */
static __declspec(noinline) void blr_log(const char *fmt, ...)
{
    WCHAR path[BLR_PATH_CAP];
    char line[1100];            /* wvsprintfA writes at most 1024 + NUL */
    va_list ap;
    int len;
    HANDLE h;
    DWORD written;

    va_start(ap, fmt);
    len = wvsprintfA(line, fmt, ap);
    va_end(ap);
    if (len < 0)
        return;
    line[len++] = '\r';
    line[len++] = '\n';
    if (!exe_folder_path(BLR_LOG_NAME, path, BLR_PATH_CAP))
        return;
    h = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                    NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return;
    WriteFile(h, line, (DWORD)len, &written, NULL);
    CloseHandle(h);
}

/* BLR_LOADER_REPORT is set (to anything not empty). */
static int report_mode(void)
{
    WCHAR v[4];
    return GetEnvironmentVariableW(BLR_REPORT_ENV, v, 4) != 0;
}

/* ------------------------------------------------------------ the patch */

/* The loader's state for one run of the checks. */
typedef struct {
    unsigned char *file;        /* the private copy (VirtualAlloc), or NULL */
    DWORD size;
    DWORD block_va, block_size, block_off;
    DWORD n_sites, n_relocs, n_imports, n_zero, n_build;
    DWORD sites, relocs, imports, zero, build;  /* the tables' offsets */
    DWORD image_end;            /* 0x00400000 + SizeOfImage */
    int readable;               /* every address the file names can be read */
    unsigned char *block;       /* the allocated block, or NULL */
    DWORD imports_done;         /* slots written */
} Patch;

static Patch g_patch;

static void patch_discard(Patch *p)
{
    if (p->block)
        VirtualFree(p->block, 0, MEM_RELEASE);
    if (p->file)
        VirtualFree(p->file, 0, MEM_RELEASE);
    memset(p, 0, sizeof *p);
}

/* Step 1: the file into a private copy. */
static DWORD read_patch_file(Patch *p)
{
    WCHAR path[BLR_PATH_CAP];
    HANDLE h;
    LARGE_INTEGER size;
    DWORD got = 0;
    BOOL ok;

    if (!exe_folder_path(BLR_BLP_NAME, path, BLR_PATH_CAP))
        return BLR_NO_FILE;
    h = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                    FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return BLR_NO_FILE;
    if (!GetFileSizeEx(h, &size) || size.HighPart != 0 ||
            size.LowPart < BLP_HEADER || size.LowPart > BLR_MAX_FILE) {
        CloseHandle(h);
        return BLR_DAMAGED;
    }
    p->file = (unsigned char *)VirtualAlloc(NULL, size.LowPart, MEM_COMMIT | MEM_RESERVE,
                                            PAGE_READWRITE);
    if (p->file == NULL) {
        CloseHandle(h);
        return BLR_NO_MEMORY;
    }
    p->size = size.LowPart;
    ok = ReadFile(h, p->file, p->size, &got, NULL);
    CloseHandle(h);
    return ok && got == p->size ? 0 : BLR_DAMAGED;
}

/* A NUL-terminated ASCII string at `off`, inside [start, limit): between
 * the tables' end and the block. */
static int string_ok(const Patch *p, DWORD off, DWORD start, DWORD limit)
{
    if (off < start || off >= limit)
        return 0;
    for (; off < limit; off++) {
        if (p->file[off] == 0)
            return 1;
        if (p->file[off] >= 0x80)
            return 0;
    }
    return 0;
}

/* Step 2: blp.load's checks, plus this loader's own: the trigger and the
 * status address are the ones it is built for. */
static DWORD parse_patch_file(Patch *p)
{
    static const unsigned char zero8[8] = {0};
    const unsigned char *d = p->file;
    Hash64 h;
    U64 tables;
    DWORD sea_off, sea_len, i, at;

    if (rd32(d) != BLP_MAGIC || rd32(d + 4) != BLP_VERSION || rd32(d + 8) != p->size)
        return BLR_DAMAGED;
    fnv_init(&h);
    fnv_bytes(&h, d, 0x10);
    fnv_bytes(&h, zero8, 8);
    fnv_bytes(&h, d + 0x18, p->size - 0x18);
    if (h.lo != rd32(d + 0x10) || h.hi != rd32(d + 0x14))
        return BLR_DAMAGED;
    p->block_va = rd32(d + 0x20);
    p->block_size = rd32(d + 0x24);
    p->block_off = rd32(d + 0x28);
    sea_off = rd32(d + 0x2C);
    sea_len = rd32(d + 0x30);
    p->n_sites = rd32(d + 0x34);
    p->n_relocs = rd32(d + 0x38);
    p->n_imports = rd32(d + 0x3C);
    p->n_zero = rd32(d + 0x40);
    p->n_build = rd32(d + 0x44);
    if (rd32(d + 0x48) != BLR_TRIGGER_RET || rd32(d + 0x4C) != BLR_STATUS_VA)
        return BLR_DAMAGED;

    tables = BLP_HEADER + __emulu(p->n_sites, BLP_SITE) + __emulu(p->n_relocs, BLP_RELOC)
             + __emulu(p->n_imports, BLP_IMPORT) + __emulu(p->n_zero, BLP_RANGE)
             + __emulu(p->n_build, BLP_RANGE);
    if (tables > p->size)
        return BLR_DAMAGED;
    if (tables > p->block_off || (U64)p->block_off + p->block_size != p->size)
        return BLR_DAMAGED;
    if ((U64)sea_off + sea_len > p->block_size)
        return BLR_DAMAGED;
    p->sites = BLP_HEADER;
    p->relocs = p->sites + p->n_sites * BLP_SITE;
    p->imports = p->relocs + p->n_relocs * BLP_RELOC;
    p->zero = p->imports + p->n_imports * BLP_IMPORT;
    p->build = p->zero + p->n_zero * BLP_RANGE;

    /* what is written or cleared as the game's memory ends at its image */
    for (i = 0, at = p->sites; i < p->n_sites; i++, at += BLP_SITE) {
        DWORD n = rd32(d + at + 4), off = rd32(d + at + 16);
        if (off < (DWORD)tables || (U64)off + n > p->block_off)
            return BLR_DAMAGED;
        if ((U64)rd32(d + at) + n > BLR_IMAGE_END)
            return BLR_DAMAGED;
    }
    for (i = 0, at = p->relocs; i < p->n_relocs; i++, at += BLP_RELOC) {
        DWORD off = rd32(d + at), sign = rd32(d + at + 4), j, s;
        if (sign != 1u && sign != 0xFFFFFFFFu)
            return BLR_DAMAGED;
        if (off >= p->block_off && (U64)off + 4 <= p->size)
            continue;                               /* in the block */
        for (j = 0, s = p->sites; j < p->n_sites; j++, s += BLP_SITE) {
            DWORD s_off = rd32(d + s + 16), n = rd32(d + s + 4);
            if (s_off <= off && (U64)off + 4 <= (U64)s_off + n)
                break;
        }
        if (j == p->n_sites)
            return BLR_DAMAGED;                     /* in no site, not the block */
    }
    for (i = 0, at = p->imports; i < p->n_imports; i++, at += BLP_IMPORT)
        if ((U64)rd32(d + at) + 4 > BLR_IMAGE_END ||
                !string_ok(p, rd32(d + at + 4), (DWORD)tables, p->block_off) ||
                !string_ok(p, rd32(d + at + 8), (DWORD)tables, p->block_off))
            return BLR_DAMAGED;
    for (i = 0, at = p->zero; i < p->n_zero; i++, at += BLP_RANGE)
        if ((U64)rd32(d + at) + rd32(d + at + 4) > BLR_IMAGE_END)
            return BLR_DAMAGED;
    return 0;
}

/* [va, va + n) inside the main module's image and committed, readable. */
static int readable(const Patch *p, DWORD va, DWORD n)
{
    U64 at = va, end = (U64)va + n;
    if (va < BLR_IMAGE_BASE || end > p->image_end)
        return 0;
    while (at < end) {
        MEMORY_BASIC_INFORMATION mbi;
        if (VirtualQuery((const void *)(UINT_PTR)at, &mbi, sizeof mbi) != sizeof mbi)
            return 0;
        if (mbi.State != MEM_COMMIT || mbi.Protect == 0 ||
                (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD)))
            return 0;
        at = (U64)(UINT_PTR)mbi.BaseAddress + mbi.RegionSize;
    }
    return 1;
}

/* The main module's image end (0x00400000 + SizeOfImage, capped), or 0
 * unless it is at 0x00400000 and reaches 0x0060C000: the game's shape. */
static DWORD game_image_end(void)
{
    const IMAGE_DOS_HEADER *dos;
    const IMAGE_NT_HEADERS32 *nt;
    U64 end;

    if ((UINT_PTR)GetModuleHandleW(NULL) != BLR_IMAGE_BASE)
        return 0;
    dos = (const IMAGE_DOS_HEADER *)game(BLR_IMAGE_BASE);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE ||
            (DWORD)dos->e_lfanew > 0x1000 - sizeof(IMAGE_NT_HEADERS32))
        return 0;
    nt = (const IMAGE_NT_HEADERS32 *)game(BLR_IMAGE_BASE + (DWORD)dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE ||
            nt->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR32_MAGIC)
        return 0;
    end = (U64)BLR_IMAGE_BASE + nt->OptionalHeader.SizeOfImage;
    if (end < BLR_IMAGE_END)
        return 0;
    return end > 0xFFFFF000u ? 0xFFFFF000u : (DWORD)end;
}

/* Step 3: the image's shape, then the build ranges' hash. */
static DWORD check_image(Patch *p, DWORD *where)
{
    const unsigned char *d = p->file;
    Hash64 h;
    DWORD i, at;

    p->image_end = game_image_end();
    if (p->image_end == 0)
        return BLR_OTHER_BUILD;

    /* every address the file names, before any of them is read */
    for (i = 0, at = p->sites; i < p->n_sites; i++, at += BLP_SITE)
        if (!readable(p, rd32(d + at), rd32(d + at + 4)))
            return BLR_OTHER_BUILD;
    for (i = 0, at = p->imports; i < p->n_imports; i++, at += BLP_IMPORT)
        if (!readable(p, rd32(d + at), 4))
            return BLR_OTHER_BUILD;
    for (i = 0, at = p->zero; i < p->n_zero + p->n_build; i++, at += BLP_RANGE)
        if (!readable(p, rd32(d + at), rd32(d + at + 4)))
            return BLR_OTHER_BUILD;
    if (!readable(p, BLR_STATUS_VA, 8))
        return BLR_OTHER_BUILD;
    p->readable = 1;

    fnv_init(&h);
    for (i = 0, at = p->build; i < p->n_build; i++, at += BLP_RANGE)
        fnv_bytes(&h, game(rd32(d + at)), rd32(d + at + 4));
    if (h.lo != rd32(d + 0x18) || h.hi != rd32(d + 0x1C)) {
        *where = p->n_build ? rd32(d + p->build) : 0;
        return BLR_OTHER_BUILD;
    }
    return 0;
}

/* An import's address: its DLL found or loaded, then the name. */
static FARPROC resolve(const Patch *p, DWORD at)
{
    const char *dll = (const char *)p->file + rd32(p->file + at + 4);
    const char *name = (const char *)p->file + rd32(p->file + at + 8);
    HMODULE m = GetModuleHandleA(dll);
    if (m == NULL)
        m = LoadLibraryA(dll);
    return m ? GetProcAddress(m, name) : NULL;
}

/* Steps 4 and 5, then the block. Nothing is written. */
static DWORD check_memory(Patch *p, DWORD *where)
{
    const unsigned char *d = p->file;
    DWORD i, at, j;

    for (i = 0, at = p->sites; i < p->n_sites; i++, at += BLP_SITE) {
        DWORD va = rd32(d + at);
        Hash64 h;
        fnv_init(&h);
        fnv_bytes(&h, game(va), rd32(d + at + 4));
        if (h.lo != rd32(d + at + 8) || h.hi != rd32(d + at + 12)) {
            *where = va;
            return BLR_DIFFERENT_CODE;
        }
    }
    for (i = 0, at = p->imports; i < p->n_imports; i++, at += BLP_IMPORT) {
        DWORD slot = rd32(d + at);
        if (rd32(game(slot)) != 0) {
            *where = slot;
            return BLR_IN_USE;
        }
    }
    for (i = 0, at = p->zero; i < p->n_zero; i++, at += BLP_RANGE) {
        DWORD va = rd32(d + at), n = rd32(d + at + 4);
        for (j = 0; j < n; j++)
            if (game(va)[j] != 0) {
                *where = va + j;
                return BLR_IN_USE;
            }
    }
    /* An import that cannot be resolved leaves its slot unusable. The
     * address is kept in the private copy's table entry, in place of the
     * DLL name's offset (not read again), so the strings are read before
     * any relocation touches the copy. */
    for (i = 0, at = p->imports; i < p->n_imports; i++, at += BLP_IMPORT) {
        FARPROC fn = resolve(p, at);
        if (fn == NULL) {
            *where = rd32(d + at);
            return BLR_IN_USE;
        }
        wr32(p->file + at + 4, (DWORD)(UINT_PTR)fn);
    }
    p->block = (unsigned char *)VirtualAlloc(NULL, p->block_size, MEM_COMMIT | MEM_RESERVE,
                                             PAGE_READWRITE);
    if (p->block == NULL)
        return BLR_NO_MEMORY;
    return 0;
}

/* All the checks, in order. 0, or the reason with *where the address. */
static DWORD check(Patch *p, DWORD *where)
{
    DWORD r;
    *where = 0;
    r = read_patch_file(p);
    if (r == 0)
        r = parse_patch_file(p);
    if (r == 0)
        r = check_image(p, where);
    if (r == 0)
        r = check_memory(p, where);
    return r;
}

/* Copy n bytes into the game at va, page by page: a page that is not
 * writable is made so for the write and put back after. 0 on a failure,
 * including a protection that cannot be put back (apply refuses). */
static int write_game(DWORD va, const unsigned char *src, DWORD n)
{
    while (n) {
        DWORD chunk = 0x1000 - (va & 0xFFF), old = 0, ignored;
        MEMORY_BASIC_INFORMATION mbi;
        int restore = 0;
        if (chunk > n)
            chunk = n;
        if (VirtualQuery(game(va), &mbi, sizeof mbi) != sizeof mbi)
            return 0;
        if (!(mbi.Protect & (PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READWRITE |
                             PAGE_EXECUTE_WRITECOPY))) {
            if (!VirtualProtect((void *)(UINT_PTR)va, chunk, PAGE_READWRITE, &old))
                return 0;
            restore = 1;
        }
        memcpy((void *)(UINT_PTR)va, src, chunk);
        /* a code page left read-write is not executable (NX): refuse
         * rather than let the game fault there */
        if (restore && !VirtualProtect((void *)(UINT_PTR)va, chunk, old, &ignored)) {
            blr_log("cannot restore the protection at 0x%08X", va);
            return 0;
        }
        va += chunk;
        src += chunk;
        n -= chunk;
    }
    return 1;
}

static __declspec(noreturn) void refuse(DWORD reason, DWORD at);

/* Relocate the private copy, write it into the game. Every check has
 * passed; a failure here comes after writing began and is refused. */
static void apply(Patch *p)
{
    unsigned char *d = p->file;
    DWORD delta = (DWORD)(UINT_PTR)p->block - p->block_va;
    DWORD i, at, old;
    const DWORD one = 1, block_addr = (DWORD)(UINT_PTR)p->block;

    for (i = 0, at = p->relocs; i < p->n_relocs; i++, at += BLP_RELOC) {
        unsigned char *field = d + rd32(d + at);
        DWORD v = rd32(field);
        wr32(field, rd32(d + at + 4) == 1u ? v + delta : v - delta);
    }
    for (i = 0, at = p->sites; i < p->n_sites; i++, at += BLP_SITE) {
        DWORD va = rd32(d + at);
        if (!write_game(va, d + rd32(d + at + 16), rd32(d + at + 4)))
            refuse(BLR_IN_USE, va);
    }
    for (i = 0, at = p->imports; i < p->n_imports; i++, at += BLP_IMPORT) {
        DWORD slot = rd32(d + at);
        if (!write_game(slot, d + at + 4, 4))       /* resolved by check_memory */
            refuse(BLR_IN_USE, slot);
        p->imports_done++;
    }
    memcpy(p->block, d + p->block_off, p->block_size);
    if (!VirtualProtect(p->block, p->block_size, PAGE_EXECUTE_READ, &old))
        refuse(BLR_IN_USE, block_addr);
    FlushInstructionCache(GetCurrentProcess(), p->block, p->block_size);
    FlushInstructionCache(GetCurrentProcess(), (void *)(UINT_PTR)BLR_IMAGE_BASE,
                          p->image_end - BLR_IMAGE_BASE);
    if (!write_game(BLR_BLOCK_RECORD_VA, (const unsigned char *)&block_addr, 4) ||
            !write_game(BLR_STATUS_VA, (const unsigned char *)&one, 4))
        refuse(BLR_IN_USE, BLR_STATUS_VA);
    InterlockedExchange(&g_status, 1);
}

/* --------------------------------------------------------------- reporting */

/* The report (report mode): the hashes of the sites' and the build ranges'
 * bytes as they are now when the checks got far enough to read them, the
 * block's when it was applied; 0 otherwise. */
static __declspec(noinline) void write_report(DWORD reason, DWORD at)
{
    WCHAR path[BLR_PATH_CAP];
    char text[400];
    const Patch *p = &g_patch;
    const unsigned char *d = p->file;
    Hash64 sites, build, block;
    DWORD i, at2, n, len, written, applied = g_status == 1;
    HANDLE h;

    sites.lo = sites.hi = build.lo = build.hi = block.lo = block.hi = 0;
    if (d && p->readable) {
        fnv_init(&sites);
        for (i = 0, at2 = p->sites; i < p->n_sites; i++, at2 += BLP_SITE)
            fnv_bytes(&sites, game(rd32(d + at2)), rd32(d + at2 + 4));
        fnv_init(&build);
        for (i = 0, at2 = p->build; i < p->n_build; i++, at2 += BLP_RANGE)
            fnv_bytes(&build, game(rd32(d + at2)), rd32(d + at2 + 4));
    }
    if (applied && p->block) {
        fnv_init(&block);
        fnv_bytes(&block, p->block, p->block_size);
    }
    len = (DWORD)wsprintfA(text,
        "status=%u\r\nreason=%u\r\nat=0x%08X\r\nblock=0x%08X\r\n"
        "sites=%08X%08X\r\nbuild=%08X%08X\r\nblockhash=%08X%08X\r\nimports=%u\r\n",
        applied, reason, at, applied ? (DWORD)(UINT_PTR)p->block : 0,
        sites.hi, sites.lo, build.hi, build.lo, block.hi, block.lo,
        p->imports_done);
    n = GetEnvironmentVariableW(BLR_REPORT_ENV, path, BLR_PATH_CAP);
    if (n == 0 || n >= BLR_PATH_CAP)
        return;
    h = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return;
    WriteFile(h, text, len, &written, NULL);
    CloseHandle(h);
}

/* --------------------------------------------------------------- refusing */

/* The game must not run: say why, end the process. */
static __declspec(noreturn) void refuse(DWORD reason, DWORD at)
{
    char text[512];
    blr_log("refused: %s at 0x%08X", g_reasons[reason], at);
    if (report_mode()) {
        write_report(reason, at);
        ExitProcess(3);
    }
    wsprintfA(text,
        "The remaster does not fit this BeachLife.exe, so the game was not started.\n"
        "\n"
        "Nothing was changed. To play the original game, open the Beach Life Remaster "
        "launcher and choose Uninstall remaster in Game files.\n"
        "\n"
        "Details for a bug report: %s at 0x%08X.",
        g_reasons[reason], at);
    MessageBoxA(NULL, text, "Beach Life Remaster",
                MB_OK | MB_ICONERROR | MB_SETFOREGROUND | MB_TOPMOST);
    ExitProcess(3);
}

/* The exports' refusal: `at` is the JPEG call's return address. */
static void __stdcall blr_refuse(DWORD reason, DWORD at)
{
    refuse(reason, at);
}

/* ------------------------------------------------------------- the proxy */

/* The import slots of the player's library, by ordinal (ijl15_game.def:
 * NONAME). The C name _imp__X is the linker's __imp__X, the slot itself:
 * the jumps below go through it. */
extern void *_imp__ijlGetLibVersion;
extern void *_imp__ijlInit;
extern void *_imp__ijlFree;
extern void *_imp__ijlRead;
extern void *_imp__ijlWrite;
extern void *_imp__ijlErrorStr;

/* Reached by a jump from an export when the status is not 1: the export's
 * caller's return address is at [esp]. Does not return. */
static __declspec(naked) void refuse_not_applied(void)
{
    __asm {
        push dword ptr [esp]
        push BLR_NOT_APPLIED
        call blr_refuse
        int 3
    }
}

#ifdef BLR_OBSERVE
#define BLR_CHECK_STATUS
#else
/* C4414: the assembler turns the short `jne` to a function into the near
 * form (0F 85 rel32), which is what is meant. */
#pragma warning(disable: 4414)
#define BLR_CHECK_STATUS                                \
    __asm cmp dword ptr [g_status], 1                   \
    __asm jne refuse_not_applied
#endif

/* An export: the status test, then a jump through the import slot. */
#define BLR_FORWARD(name)                               \
    __declspec(naked) void blr_##name(void)             \
    {                                                   \
        BLR_CHECK_STATUS                                \
        __asm jmp dword ptr [_imp__##name]              \
    }

BLR_FORWARD(ijlGetLibVersion)
BLR_FORWARD(ijlInit)
BLR_FORWARD(ijlFree)
BLR_FORWARD(ijlRead)
BLR_FORWARD(ijlWrite)
BLR_FORWARD(ijlErrorStr)

/* -------------------------------------------------------------- the hook */

typedef int (__cdecl *SetAppTypeFn)(int);

static unsigned char *g_target;     /* msvcrt!__set_app_type, or NULL */
static unsigned char g_saved[5];    /* its first five bytes */
static unsigned char g_jump[5];     /* E9 rel32 to set_app_type_hook */
static int g_armed;                 /* the jump is in place */

/* Write five bytes of code at g_target. 0 when the page cannot be made
 * writable (nothing written then). */
static int write_code(const unsigned char *bytes)
{
    DWORD old, ignored;
    if (!VirtualProtect(g_target, 5, PAGE_EXECUTE_READWRITE, &old))
        return 0;
    memcpy(g_target, bytes, 5);
    VirtualProtect(g_target, 5, old, &ignored);
    FlushInstructionCache(GetCurrentProcess(), g_target, 5);
    return 1;
}

/* Put __set_app_type's own bytes back. 0 (logged) when they cannot be. */
static int unhook(void)
{
    if (!write_code(g_saved)) {
        blr_log("cannot restore __set_app_type at 0x%08X", (DWORD)(UINT_PTR)g_target);
        return 0;
    }
    g_armed = 0;
    return 1;
}

/* Entered by the jump at __set_app_type's first byte, with its caller's
 * frame: the caller's return address, then its one argument. */
static int __cdecl set_app_type_hook(int app_type)
{
    DWORD ret = (DWORD)(UINT_PTR)_ReturnAddress();
    DWORD reason, at;
    int result;

    if (ret == BLR_TRIGGER_RET)
        blr_log("trigger from 0x%08X", ret);
    reason = check(&g_patch, &at);
    if (reason == 0) {
        apply(&g_patch);
        blr_log("applied, block at 0x%08X", (DWORD)(UINT_PTR)g_patch.block);
        if (report_mode()) {
            write_report(0, 0);
            ExitProcess(0);
        }
        g_patch.block = NULL;           /* the game's now: never freed */
        patch_discard(&g_patch);
        if (!unhook())
            return 0;                   /* calling it would enter the hook again */
        return ((SetAppTypeFn)(void *)g_target)(app_type);
    }
    if (ret == BLR_TRIGGER_RET)
        refuse(reason, at);
    blr_log("call from 0x%08X, passed through: %s at 0x%08X", ret, g_reasons[reason], at);
    patch_discard(&g_patch);
    if (!unhook())
        return 0;
    result = ((SetAppTypeFn)(void *)g_target)(app_type);
    if (write_code(g_jump))
        g_armed = 1;
    else
        blr_log("cannot hook __set_app_type again at 0x%08X", (DWORD)(UINT_PTR)g_target);
    return result;
}

/* The export hooked. The test build (BLR_TEST_UNHOOKABLE, never shipped)
 * asks for one msvcrt does not have, so the hook cannot be armed. */
#ifdef BLR_TEST_UNHOOKABLE
#define BLR_HOOKED "__set_app_type_not_there"
#else
#define BLR_HOOKED "__set_app_type"
#endif

/* Arm the hook. NULL when it is armed, else why not. */
static const char *install_hook(void)
{
    HMODULE crt = GetModuleHandleA("msvcrt.dll");
    unsigned char *fn;
    DWORD rel;
    if (crt == NULL)
        return "msvcrt.dll is not loaded";
    fn = (unsigned char *)(void *)GetProcAddress(crt, BLR_HOOKED);
    if (fn == NULL)
        return "msvcrt.dll has no " BLR_HOOKED;
    g_target = fn;
    memcpy(g_saved, fn, 5);
    rel = (DWORD)(UINT_PTR)set_app_type_hook - ((DWORD)(UINT_PTR)fn + 5);
    g_jump[0] = 0xE9;
    memcpy(g_jump + 1, &rel, 4);
    if (!write_code(g_jump)) {
        g_target = NULL;
        return "its code cannot be made writable";
    }
    g_armed = 1;
    return NULL;
}

BOOL WINAPI blr_dll_main(HINSTANCE inst, DWORD reason, LPVOID reserved)
{
    if (reason == DLL_PROCESS_ATTACH) {
        const char *why;
        DisableThreadLibraryCalls(inst);
        why = install_hook();
        if (why != NULL && game_image_end() != 0) {
            /* the game would start unpatched: fail the load instead, so
             * the exe is not started, as with no loader at all */
            blr_log("cannot hook __set_app_type: %s; the game was not started", why);
            return FALSE;
        }
    } else if (reason == DLL_PROCESS_DETACH && reserved == NULL && g_armed) {
        /* unloaded by FreeLibrary with the hook still in place: the jump
         * would lead into unmapped memory */
        unhook();
    }
    return TRUE;
}
