/* passcheck.exe: a 32-bit TEST helper for tests/test_loader_proxy.py. Never
 * shipped. tools/build_render_dll.py --passcheck OUT_DIR builds it.
 *
 * A console exe with no C runtime of its own. It imports ijl15.dll (the
 * loader; ordinal 1, as lib /DEF makes the import from ijl15.def) and,
 * statically through an import library made from msvcrt.def, msvcrt.dll,
 * so msvcrt is mapped before the loader's DllMain runs, as it is in the
 * game. It calls __set_app_type(1) twice (the loader's
 * hook sees a caller other than the game's startup each time), then the
 * library's ijlGetLibVersion(), and prints:
 *
 *     set_app_type 1 returned
 *     set_app_type 2 returned
 *     version <the struct's address> <major>.<minor>.<build>
 *
 * (the address 00000000 and 0.0.0 when the library returned NULL).
 */
#include <windows.h>

/* Intel's IJLibVersion, as far as it is read here. */
typedef struct {
    int major;
    int minor;
    int build;
} IjlVersion;

__declspec(dllimport) void __cdecl __set_app_type(int);
/* __stdcall in Intel's header; with no arguments the call is the same. */
__declspec(dllimport) const IjlVersion *__cdecl ijlGetLibVersion(void);

static void say(const char *fmt, ...)
{
    char line[1100];
    va_list ap;
    int len;
    DWORD written;
    va_start(ap, fmt);
    len = wvsprintfA(line, fmt, ap);
    va_end(ap);
    if (len < 0)
        return;
    line[len++] = '\r';
    line[len++] = '\n';
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), line, (DWORD)len, &written, NULL);
}

void __cdecl passcheck_main(void)
{
    const IjlVersion *v;
    __set_app_type(1);
    say("set_app_type 1 returned");
    __set_app_type(1);
    say("set_app_type 2 returned");
    v = ijlGetLibVersion();
    if (v)
        say("version %08X %d.%d.%d", (DWORD)(UINT_PTR)v, v->major, v->minor, v->build);
    else
        say("version 00000000 0.0.0");
    ExitProcess(0);
}
