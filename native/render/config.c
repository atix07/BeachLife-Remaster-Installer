/* See config.h. */
#include "config.h"

static int is_space(char c)
{
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

static char lower(char c)
{
    return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
}

int blr_parse_threads(const char* value, uint32_t logical)
{
    const char *p, *end;
    int auto_workers;

    if (logical > 32)
        logical = 32;
    auto_workers = logical > 1 ? (int)logical - 1 : 0;
    if (auto_workers > BLR_MAX_THREADS - 1)
        auto_workers = BLR_MAX_THREADS - 1;

    if (!value)
        return auto_workers;
    p = value;
    while (is_space(*p))
        ++p;
    end = p;
    while (*end && *end != ';')             /* an inline comment ends it */
        ++end;
    while (end > p && is_space(end[-1]))
        --end;
    if (end == p)
        return auto_workers;

    if (end - p == 3 && lower(p[0]) == 'o' && lower(p[1]) == 'f' &&
        lower(p[2]) == 'f')
        return -1;

    {
        uint32_t n = 0;
        const char* q;
        for (q = p; q < end; ++q) {
            if (*q < '0' || *q > '9')
                return auto_workers;            /* "auto", junk, "-3" */
            if (n < 1000)
                n = n * 10 + (uint32_t)(*q - '0');
        }
        if (n < 1)
            n = 1;
        if (n > BLR_MAX_THREADS)
            n = BLR_MAX_THREADS;
        return (int)n - 1;
    }
}

uint32_t blr_cpu_count(uint64_t mask)
{
    uint32_t n = 0;
    for (; mask; mask &= mask - 1)
        ++n;
    return n;
}

uint32_t blr_lowest_cpu(uint64_t mask)
{
    uint32_t i = 0;
    if (!mask)
        return 0;
    while (!(mask & 1)) {
        mask >>= 1;
        ++i;
    }
    return i;
}

uint64_t blr_worker_mask(uint64_t proc, uint32_t main_cpu, uint64_t sib)
{
    uint64_t main_bit = main_cpu < 64 ? (uint64_t)1 << main_cpu : 0;
    uint64_t others = proc & ~main_bit;
    if (blr_cpu_count(others & ~sib) >= 2)
        others &= ~sib;
    return others ? others : main_bit;              /* a single CPU: share it */
}

int blr_abi_ok(uint32_t abi)
{
    return abi == BLR_ABI;
}

int blr_haze_ok(uint32_t width, uint32_t rows, uint32_t pitch)
{
    return width != 0 && (width & 1) == 0 && rows != 0 && rows <= BLR_MAX_ROWS &&
           (uint64_t)pitch >= 2 * (uint64_t)width;
}

int blr_zoom0_ok(uint32_t halfw, uint32_t rows, uint32_t pitch)
{
    return halfw != 0 && rows != 0 && rows <= BLR_MAX_ROWS &&
           (uint64_t)pitch >= 4 * (uint64_t)halfw;
}

uint32_t blr_out_pixels(uint32_t per_row, uint32_t rows)
{
    uint64_t n = (uint64_t)per_row * rows;
    return n > 0xFFFFFFFFu ? 0xFFFFFFFFu : (uint32_t)n;
}

int blr_ini_path(char* out, uint32_t cap, const char* module_path, uint32_t n)
{
    static const char name[] = BLR_INI_NAME;
    uint32_t dir = n, i;
    while (dir > 0 && module_path[dir - 1] != '\\' && module_path[dir - 1] != '/')
        --dir;
    if (cap == 0)
        return 0;
    if (dir + sizeof name > cap) {          /* sizeof counts the NUL */
        out[0] = 0;
        return 0;
    }
    for (i = 0; i < dir; ++i)
        out[i] = module_path[i];
    for (i = 0; i < sizeof name; ++i)
        out[dir + i] = name[i];
    return 1;
}

uint32_t blr_threads_for(uint32_t pixels, uint32_t nthreads)
{
    return pixels < BLR_MIN_PARALLEL_PIXELS ? 1u : nthreads;
}

uint32_t blr_conv_threads(uint32_t width, uint32_t rows, uint32_t pitch,
                          uint32_t nthreads)
{
    if ((uint64_t)pitch < 2 * (uint64_t)width)
        return 1;               /* overlapping rows: top-down, as the original */
    return blr_threads_for(width * rows, nthreads);
}
