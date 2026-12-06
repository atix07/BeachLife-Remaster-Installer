"""Run the patched exe's own code under unicorn, on crafted inputs.

Test utility only (unicorn is a dev dependency, never shipped). The whole
image is mapped the way the Windows loader lays it out -- headers, then every
section at its RVA, zero-filled past its raw data -- so original functions,
our stubs and the constants they read all execute together.

    emu = Emu(patched_bytes)
    obj = emu.alloc(0x200)
    emu.w32(obj + 0xB4, 2560)
    emu.call(0x0041AD60, ecx=obj)
    emu.r32(obj + 0xC4)

Imports are not resolved: code that reaches an IAT thunk faults, which is a
test failure rather than silent garbage. Hook the few that matter with
`emu.hook(va, fn)`.
"""
import contextlib
import faulthandler
import struct

from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE
from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EDX,
                               UC_X86_REG_EBX, UC_X86_REG_ESI, UC_X86_REG_EDI,
                               UC_X86_REG_EBP, UC_X86_REG_ESP, UC_X86_REG_EIP)

REGS = {"eax": UC_X86_REG_EAX, "ecx": UC_X86_REG_ECX, "edx": UC_X86_REG_EDX,
        "ebx": UC_X86_REG_EBX, "esi": UC_X86_REG_ESI, "edi": UC_X86_REG_EDI,
        "ebp": UC_X86_REG_EBP, "esp": UC_X86_REG_ESP}

STACK_TOP = 0x10100000
STACK_SIZE = 0x100000
HEAP = 0x20000000
HEAP_SIZE = 0x00100000        # tests allocate a few objects; keep each Uc small
SENTINEL = 0x30000000            # return address that ends a call


@contextlib.contextmanager
def _quiet_faulthandler():
    """Unicorn's Windows build raises and HANDLES an access violation inside
    Uc() / mem_map() (reproduced with a bare Uc and one mem_map). Python's
    faulthandler -- on under pytest -- reports it as "Windows fatal exception"
    although nothing failed. Silence it for those calls only, so a real crash
    anywhere else is still reported."""
    was = faulthandler.is_enabled()
    if was:
        faulthandler.disable()
    try:
        yield
    finally:
        if was:
            faulthandler.enable()


def _up(v, a=0x1000):
    return (v + a - 1) // a * a


FTOL_IAT = 0x004F31C4           # _ftol, reached via the thunk at 0x004EE6F0
IMPORT_STUBS = SENTINEL + 0x100  # fake import entry points live in the sentinel page

# _ftol as MSVC defines it: pop ST0, truncate toward zero, return edx:eax.
FTOL_CODE = bytes.fromhex(
    "83ec0c"        # sub   esp, 12
    "d93c24"        # fnstcw [esp]
    "668b0424"      # mov   ax, [esp]
    "80cc0c"        # or    ah, 0x0C          round toward zero
    "6689442402"    # mov   [esp+2], ax
    "d96c2402"      # fldcw [esp+2]
    "df7c2404"      # fistp qword [esp+4]
    "d92c24"        # fldcw [esp]
    "8b442404"      # mov   eax, [esp+4]
    "8b542408"      # mov   edx, [esp+8]
    "83c40c"        # add   esp, 12
    "c3")           # ret


class Emu:
    def __init__(self, image: bytes, heap_size=HEAP_SIZE):
        pe = struct.unpack_from("<I", image, 0x3C)[0]
        nsec = struct.unpack_from("<H", image, pe + 6)[0]
        optsz = struct.unpack_from("<H", image, pe + 20)[0]
        self.base = struct.unpack_from("<I", image, pe + 24 + 28)[0]
        size_of_image = struct.unpack_from("<I", image, pe + 24 + 56)[0]
        size_of_headers = struct.unpack_from("<I", image, pe + 24 + 60)[0]

        with _quiet_faulthandler():
            self.uc = Uc(UC_ARCH_X86, UC_MODE_32)
            self.uc.mem_map(self.base, _up(size_of_image))
            self.uc.mem_map(STACK_TOP - STACK_SIZE, STACK_SIZE)
            self.uc.mem_map(HEAP, _up(heap_size))
            self.uc.mem_map(SENTINEL, 0x1000)
        self.uc.mem_write(self.base, image[:size_of_headers])
        sec = pe + 24 + optsz
        for i in range(nsec):
            o = sec + i * 40
            vs, va, rs, rp = struct.unpack_from("<4I", image, o + 8)
            # Like the Windows loader: raw data up to the PAGE-ALIGNED virtual
            # size. --camera-fix's stubs live in .text past VirtualSize, in
            # exactly that tail; cutting at VirtualSize would zero them.
            self.uc.mem_write(self.base + va, image[rp:rp + min(rs, _up(vs or rs))])

        self._brk = HEAP
        self._heap_end = HEAP + _up(heap_size)
        self._next_stub = IMPORT_STUBS
        self._hooks = {}
        self._watch = set()

    # -- memory ------------------------------------------------------------
    def alloc(self, n):
        a = self._brk
        self._brk = _up(a + n, 16)
        if self._brk > self._heap_end:
            raise MemoryError(f"emulator heap exhausted ({n} bytes asked)")
        self.uc.mem_write(a, b"\0" * n)
        return a

    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def r32(self, a):
        return struct.unpack("<i", self.uc.mem_read(a, 4))[0]

    def wf(self, a, v):
        self.uc.mem_write(a, struct.pack("<f", v))

    def rf(self, a):
        return struct.unpack("<f", self.uc.mem_read(a, 4))[0]

    def read(self, a, n):
        return bytes(self.uc.mem_read(a, n))

    def write(self, a, data):
        self.uc.mem_write(a, data)

    # -- execution ---------------------------------------------------------
    def hook(self, va, fn):
        """Run fn(emu) instead of the instruction at va, then return to the caller.

        For stdcall/cdecl helpers: fn may set eax; the hook pops the return
        address and `pop_args` dwords (stdcall) before resuming."""
        if va not in self._hooks:
            # one ranged hook per address: a hook on EVERY instruction would
            # cross into Python each time and make long loops crawl
            self.uc.hook_add(UC_HOOK_CODE, self._on_code, begin=va, end=va)
        self._hooks[va] = fn

    def watch(self, va, fn):
        """Run fn(emu) when va is reached, then let the instruction run."""
        self.hook(va, fn)
        self._watch.add(va)

    def _on_code(self, uc, address, size, _):
        fn = self._hooks.get(address)
        if fn is None:
            return
        if address in self._watch:
            fn(self)
            return
        pop_args = fn(self) or 0
        esp = uc.reg_read(UC_X86_REG_ESP)
        ret = struct.unpack("<I", uc.mem_read(esp, 4))[0]
        uc.reg_write(UC_X86_REG_ESP, esp + 4 + 4 * pop_args)
        uc.reg_write(UC_X86_REG_EIP, ret)

    def import_hook(self, iat_va, fn):
        """Point an IAT slot at a fake entry and run fn there (see hook)."""
        stub = self._next_stub
        self._next_stub += 0x10
        self.w32(iat_va, stub)
        self.hook(stub, fn)

    def install_ftol(self):
        """Real code for _ftol, so float->int truncation runs as on Windows."""
        stub = self._next_stub
        self._next_stub += _up(len(FTOL_CODE), 0x10)
        self.write(stub, FTOL_CODE)
        self.w32(FTOL_IAT, stub)

    def set(self, name, value):
        self.uc.reg_write(REGS[name], value & 0xFFFFFFFF)

    def reg(self, name):
        return self.uc.reg_read(REGS[name])

    def call(self, va, ecx=0, args=(), regs=None, max_insns=5_000_000, ret=SENTINEL):
        """Call va (thiscall when ecx is given) and run until it returns.

        `ret` is the return address pushed -- give a real call site's to look
        like that caller; execution stops on reaching it, without running it."""
        esp = STACK_TOP - 0x100
        for a in reversed(args):
            esp -= 4
            self.w32(esp, a)
        esp -= 4
        self.w32(esp, ret)
        self.uc.reg_write(UC_X86_REG_ESP, esp)
        self.uc.reg_write(UC_X86_REG_ECX, ecx)
        for k, v in (regs or {}).items():
            self.uc.reg_write(REGS[k], v & 0xFFFFFFFF)
        self.uc.emu_start(va, ret, count=max_insns)
        return self.uc.reg_read(UC_X86_REG_EAX)

    def run_range(self, start, stop, regs, max_insns=50_000_000):
        """Set `regs`, run from `start` until EIP == stop (without running the
        instruction there): a code region rather than a whole function, such
        as a loop inside a function on a hand-built frame. esp defaults to
        the emulator's stack. RuntimeError if `stop` is not reached within
        max_insns instructions."""
        self.uc.reg_write(UC_X86_REG_ESP, STACK_TOP - 0x100)
        for k, v in regs.items():
            self.uc.reg_write(REGS[k], v & 0xFFFFFFFF)
        self.uc.emu_start(start, stop, count=max_insns)
        eip = self.uc.reg_read(UC_X86_REG_EIP)
        if eip != stop:
            raise RuntimeError(f"run_range stopped at {eip:#010x}, not {stop:#010x}")
