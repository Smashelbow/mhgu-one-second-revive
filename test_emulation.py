"""Offline ARM emulation test for the compiled one_second_revive plugin.

Loads the built ELF into Unicorn (ARM mode), binds the three Forge imports
to small ARM stubs, then runs forge_onLoad, forge_onInit, the compiled
death-timer detour and the compiled cart-respawn detour. This checks the
compiled NRO code, not a C re-implementation.
"""
import pathlib
import struct
import sys

LOCAL_TOOLS = pathlib.Path(r"C:\gu\.tools\python")
if LOCAL_TOOLS.is_dir():
    sys.path.insert(0, str(LOCAL_TOOLS))
from keystone import Ks, KS_ARCH_ARM, KS_MODE_ARM
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_MODE_LITTLE_ENDIAN, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_SP, UC_ARM_REG_LR,
)

HERE = pathlib.Path(__file__).resolve().parent
ELF = HERE / "build" / "one_second_revive.elf"

PLUGIN_BASE = 0x10000000
MAIN_BASE = 0x40000000
PLAYER = 0x50000000
STACK = 0x60000000
STACK_TOP = 0x60008000
SENTINEL = 0x6001F000
RECORD = 0x70000000
PARAMS = 0x70001000

# RECORD layout
REC_HOOKS = 0x00       # u32
REC_LOG_CALLS = 0x10   # u32
REC_SET_ACTION = 0x40  # u32 count, +0x44 group, +0x48 action, +0x4c param
REC_HOOKS_AT = 0x80    # 2 x 16 bytes: target, detour, orig_cell, orig_stub

STUB_MAIN = PLUGIN_BASE + 0x8000
STUB_ORIG_DEATH600 = PLUGIN_BASE + 0x8040
STUB_ORIG_DEATH10 = PLUGIN_BASE + 0x8080
STUB_ORIG_DEATHINF = PLUGIN_BASE + 0x80C0
STUB_ORIG_DEATHNAN = PLUGIN_BASE + 0x8100
STUB_ORIG_RESPAWN = PLUGIN_BASE + 0x8140
STUB_HOOK = PLUGIN_BASE + 0x8200
STUB_LOG = PLUGIN_BASE + 0x82C0

ks = Ks(KS_ARCH_ARM, KS_MODE_ARM)


def asm(code: str, address: int) -> bytes:
    encoding, _ = ks.asm(code, address)
    data = bytes(encoding)
    assert data, code
    return data


def cstr(buf: bytes, off: int) -> str:
    return buf[off:buf.index(b"\0", off)].decode("latin1")


def sections(elf: bytes):
    e_shoff = struct.unpack_from("<I", elf, 0x20)[0]
    e_shentsize = struct.unpack_from("<H", elf, 0x2E)[0]
    e_shnum = struct.unpack_from("<H", elf, 0x30)[0]
    e_shstrndx = struct.unpack_from("<H", elf, 0x32)[0]
    sh = [struct.unpack_from("<10I", elf, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    names = {cstr(elf, sh[e_shstrndx][4] + s[0]): s for s in sh}
    return sh, names


def symbols(elf: bytes) -> dict[str, int]:
    sh, names = sections(elf)
    s = names[".symtab"]
    strtab = sh[s[6]][4]
    result = {}
    for j in range(1, s[5] // 16):
        st_name, st_value, st_size, st_info, st_other, st_shndx = struct.unpack_from("<IIIBBH", elf, s[4] + j * 16)
        result[cstr(elf, strtab + st_name)] = st_value
    return result


def dynamic_imports(elf: bytes) -> dict[int, str]:
    sh, names = sections(elf)
    ds = names[".dynsym"]
    dstr = sh[ds[6]][4]
    dynsym = []
    for j in range(ds[5] // 16):
        st_name, st_value, st_size, st_info, st_other, st_shndx = struct.unpack_from("<IIIBBH", elf, ds[4] + j * 16)
        dynsym.append(cstr(elf, dstr + st_name))
    rel = names[".rel.plt"]
    out = {}
    for j in range(rel[5] // 8):
        offset, info = struct.unpack_from("<II", elf, rel[4] + j * 8)
        out[offset] = dynsym[info >> 8]
    return out


def load_elf_segments(elf: bytes):
    hdr = struct.unpack_from("<16sHHIIIIIHHHHHH", elf)
    assert hdr[2] == 40, "not ARM ELF"
    segments = []
    for index in range(hdr[10]):
        offset = hdr[5] + index * hdr[9]
        kind, start, address, _, stored, mapped, flags, _ = struct.unpack_from("<8I", elf, offset)
        if kind == 1:
            segments.append((address, start, stored, mapped, flags))
    return segments


def call(mu, entry: int, a0: int = 0, a1: int = 0):
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.reg_write(UC_ARM_REG_LR, SENTINEL)
    mu.reg_write(UC_ARM_REG_R0, a0)
    mu.reg_write(UC_ARM_REG_R1, a1)
    mu.reg_write(UC_ARM_REG_R2, 0)
    mu.reg_write(UC_ARM_REG_R3, 0)
    mu.mem_write(STACK_TOP, struct.pack("<I", 0))
    mu.emu_start(entry, SENTINEL, count=300000)
    return mu.reg_read(UC_ARM_REG_R0)


def main() -> int:
    elf = ELF.read_bytes()
    sym = symbols(elf)
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM | UC_MODE_LITTLE_ENDIAN)
    mu.mem_map(PLUGIN_BASE, 0x10000, UC_PROT_ALL)
    mu.mem_map(MAIN_BASE, 0x400000, UC_PROT_ALL)
    mu.mem_map(PLAYER, 0x10000, UC_PROT_ALL)
    mu.mem_map(STACK, 0x20000, UC_PROT_ALL)
    mu.mem_map(RECORD, 0x4000, UC_PROT_ALL)

    for address, start, stored, mapped, flags in load_elf_segments(elf):
        mu.mem_write(PLUGIN_BASE + address, elf[start:start + stored])

    # Fake main text: entry words of both hooked functions.
    mu.mem_write(MAIN_BASE + 0x2C3220, struct.pack("<II", 0xE92D4070, 0xE24DD008))
    mu.mem_write(MAIN_BASE + 0x2AD6FC, struct.pack("<II", 0xE92D4FF0, 0xE24DD004))

    def lo(x):
        return f"#{x & 0xFFFF:#x}"

    def hi(x):
        return f"#{(x >> 16) & 0xFFFF:#x}"

    # ---- stubs implementing the Forge imports ----
    mu.mem_write(STUB_MAIN, asm(
        f"movw r0, {lo(MAIN_BASE)}\n"
        f"movt r0, {hi(MAIN_BASE)}\n"
        "bx lr", STUB_MAIN))

    for stub, float_bits, retval in (
        (STUB_ORIG_DEATH600, 0x44160000, 0x12345678),
        (STUB_ORIG_DEATH10, 0x41200000, 0xABCD0001),
        (STUB_ORIG_DEATHINF, 0x7F800000, 0x22222222),
        (STUB_ORIG_DEATHNAN, 0x7FC00000, 0x33333333),
    ):
        mu.mem_write(stub, asm(
            f"movw r2, {lo(float_bits)}\n"
            f"movt r2, {hi(float_bits)}\n"
            "movw r1, #0x27a0\n"
            "str r2, [r0, r1]\n"
            f"movw r0, {lo(retval)}\n"
            f"movt r0, {hi(retval)}\n"
            "bx lr", stub))

    # Simulated mode-3 respawn: mode -> 0, wake timer = 600.0f, hold = 20.0f,
    # action = 0x200:0.
    mu.mem_write(STUB_ORIG_RESPAWN, asm(
        "movw r1, #0x1470\n"
        "mov r2, #0\n"
        "str r2, [r0, r1]\n"
        "movw r1, #0x2b40\n"
        "movw r2, #0\n"
        "movt r2, #0x4416\n"
        "str r2, [r0, r1]\n"
        "movw r1, #0x1464\n"
        "movw r2, #0\n"
        "movt r2, #0x41a0\n"
        "str r2, [r0, r1]\n"
        "movw r1, #0x2506\n"
        "movw r2, #0x200\n"
        "strh r2, [r0, r1]\n"
        "movw r1, #0x250a\n"
        "mov r2, #0\n"
        "strh r2, [r0, r1]\n"
        "bx lr", STUB_ORIG_RESPAWN))

    # Fake game set-action function at main+0x2831E0 (called by the detour).
    mu.mem_write(MAIN_BASE + 0x2831E0, asm(
        "push {r4, r5, r6, r7, lr}\n"
        "mov r4, r0\n"
        "mov r5, r1\n"
        "mov r6, r2\n"
        "mov r7, r3\n"
        f"movw r1, {lo(RECORD)}\n"
        f"movt r1, {hi(RECORD)}\n"
        "ldr r2, [r1, #0x40]\n"
        "add r2, r2, #1\n"
        "str r2, [r1, #0x40]\n"
        "str r5, [r1, #0x44]\n"
        "str r6, [r1, #0x48]\n"
        "str r7, [r1, #0x4c]\n"
        "movw r1, #0x2506\n"
        "movw r2, #1\n"
        "strh r2, [r4, r1]\n"
        "movw r1, #0x250a\n"
        "mov r2, #0\n"
        "strh r2, [r4, r1]\n"
        "pop {r4, r5, r6, r7, pc}", MAIN_BASE + 0x2831E0))

    # forge_hook_create(out=Hook*, target, detour, original**), two hooks:
    # records every hook, picks an original stub by target, stores orig in
    # *original and in out.
    mu.mem_write(STUB_HOOK, asm(
        "push {r4, r5, r6, r7, r8, lr}\n"
        "mov r4, r0\n"
        "mov r5, r1\n"
        "mov r6, r2\n"
        "mov r7, r3\n"
        f"movw r8, {lo(RECORD)}\n"
        f"movt r8, {hi(RECORD)}\n"
        "ldr r0, [r8, #0]\n"
        "add r1, r0, #1\n"
        "str r1, [r8, #0]\n"
        "add ip, r8, #0x80\n"
        "add ip, ip, r0, lsl #4\n"
        "str r5, [ip, #0]\n"
        "str r6, [ip, #4]\n"
        "str r7, [ip, #8]\n"
        f"movw r0, {lo(MAIN_BASE + 0x2C3220)}\n"
        f"movt r0, {hi(MAIN_BASE + 0x2C3220)}\n"
        "cmp r5, r0\n"
        f"movweq r2, {lo(STUB_ORIG_DEATH600)}\n"
        f"movteq r2, {hi(STUB_ORIG_DEATH600)}\n"
        f"movwne r2, {lo(STUB_ORIG_RESPAWN)}\n"
        f"movtne r2, {hi(STUB_ORIG_RESPAWN)}\n"
        "str r2, [r7]\n"
        "str r2, [ip, #12]\n"
        "str r5, [r4, #0]\n"
        "str r6, [r4, #4]\n"
        "str r2, [r4, #8]\n"
        "pop {r4, r5, r6, r7, r8, pc}", STUB_HOOK))

    # forge_log: count calls at RECORD+0x10
    mu.mem_write(STUB_LOG, asm(
        f"movw r2, {lo(RECORD)}\n"
        f"movt r2, {hi(RECORD)}\n"
        "ldr r3, [r2, #0x10]\n"
        "add r3, r3, #1\n"
        "str r3, [r2, #0x10]\n"
        "bx lr", STUB_LOG))

    # Bind .rel.plt imports to the stubs.
    for offset, name in dynamic_imports(elf).items():
        stub = {"forge_mem_getMainTextAddr": STUB_MAIN, "forge_hook_create": STUB_HOOK, "forge_log": STUB_LOG}[name]
        mu.mem_write(PLUGIN_BASE + offset, struct.pack("<I", stub))

    checks = []

    def check(name, ok, detail=""):
        checks.append(ok)
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))

    def read32(addr):
        return struct.unpack("<I", mu.mem_read(addr, 4))[0]

    def read16(addr):
        return struct.unpack("<H", mu.mem_read(addr, 2))[0]

    # ---- forge_onLoad ----
    mu.mem_write(PARAMS, bytes(128))
    call(mu, PLUGIN_BASE + sym["forge_onLoad"], PARAMS)
    major, minor, patch = struct.unpack_from("<HHH", mu.mem_read(PARAMS, 6))
    raw = bytes(mu.mem_read(PARAMS + 6, 64))
    name = raw.split(b"\0", 1)[0].decode()
    check("forge_onLoad version 2.0.0", (major, minor, patch) == (2, 0, 0), f"{major}.{minor}.{patch}")
    check("forge_onLoad name", name == "One Second Revive (step 2: death + cart skip)", name)

    # ---- forge_onInit ----
    call(mu, PLUGIN_BASE + sym["forge_onInit"])
    hook_count = read32(RECORD + REC_HOOKS)
    check("two hooks created", hook_count == 2, str(hook_count))
    death_entry = struct.unpack("<4I", mu.mem_read(RECORD + REC_HOOKS_AT, 16))
    respawn_entry = struct.unpack("<4I", mu.mem_read(RECORD + REC_HOOKS_AT + 16, 16))
    death_function = PLUGIN_BASE + sym["death_timer_detour"]
    respawn_function = PLUGIN_BASE + sym["cart_respawn_detour"]
    check("death hook target", death_entry[0] == MAIN_BASE + 0x2C3220, hex(death_entry[0]))
    check("death detour address", death_entry[1] == death_function, hex(death_entry[1]))
    check("death original stored", death_entry[3] == STUB_ORIG_DEATH600 and
          read32(PLUGIN_BASE + sym["orig_death"]) == STUB_ORIG_DEATH600)
    check("respawn hook target", respawn_entry[0] == MAIN_BASE + 0x2AD6FC, hex(respawn_entry[0]))
    check("respawn detour address", respawn_entry[1] == respawn_function, hex(respawn_entry[1]))
    check("respawn original stored", respawn_entry[3] == STUB_ORIG_RESPAWN and
          read32(PLUGIN_BASE + sym["orig_respawn"]) == STUB_ORIG_RESPAWN)
    check("set_action pointer resolved", read32(PLUGIN_BASE + sym["set_action"]) == MAIN_BASE + 0x2831E0)
    logs = read32(RECORD + REC_LOG_CALLS)
    check("two installation logs", logs == 2, str(logs))

    # ---- death timer detour ----
    def set_death_orig(stub):
        mu.mem_write(PLUGIN_BASE + sym["orig_death"], struct.pack("<I", stub))

    def run_death(local, orig_stub, initial_timer=0):
        mu.mem_write(PLAYER, bytes(0x3000))
        mu.mem_write(PLAYER + 0x13CC, struct.pack("<I", 1 if local else 0))
        mu.mem_write(PLAYER + 0x27A0, struct.pack("<I", initial_timer))
        set_death_orig(orig_stub)
        ret = call(mu, death_function, PLAYER, 0)
        timer = read32(PLAYER + 0x27A0)
        return ret, timer

    mu.mem_write(PLUGIN_BASE + sym["logged_clamp"], b"\0")
    ret, timer = run_death(True, STUB_ORIG_DEATH600)
    check("local death 600.0f -> 60.0f", timer == 0x42700000, hex(timer))
    check("death return value preserved", ret == 0x12345678, hex(ret))
    logs_now = read32(RECORD + REC_LOG_CALLS)
    check("first clamp logged once", logs_now == 3, str(logs_now))

    ret, timer = run_death(False, STUB_ORIG_DEATH600)
    check("remote/NPC death untouched", timer == 0x44160000 and ret == 0x12345678, f"{timer:#x} {ret:#x}")

    ret, timer = run_death(True, STUB_ORIG_DEATH10)
    check("local death 10.0f untouched", timer == 0x41200000 and ret == 0xABCD0001, f"{timer:#x} {ret:#x}")

    ret, timer = run_death(True, STUB_ORIG_DEATHINF)
    check("local death +inf untouched", timer == 0x7F800000 and ret == 0x22222222, f"{timer:#x} {ret:#x}")

    ret, timer = run_death(True, STUB_ORIG_DEATHNAN)
    check("local death NaN untouched", timer == 0x7FC00000 and ret == 0x33333333, f"{timer:#x} {ret:#x}")

    # ---- cart respawn detour ----
    def run_respawn(local, mode):
        mu.mem_write(PLAYER + 0x13CC, struct.pack("<I", 1 if local else 0))
        mu.mem_write(PLAYER + 0x1470, struct.pack("<I", mode))
        mu.mem_write(PLAYER + 0x2B40, struct.pack("<I", 0x11111111))
        mu.mem_write(PLAYER + 0x1464, struct.pack("<I", 0x22222222))
        before = read32(RECORD + REC_SET_ACTION)
        call(mu, respawn_function, PLAYER)
        after = read32(RECORD + REC_SET_ACTION)
        return {
            "set_action_calls": after - before,
            "set_action_group": read32(RECORD + REC_SET_ACTION + 4),
            "set_action_action": read32(RECORD + REC_SET_ACTION + 8),
            "timer": read32(PLAYER + 0x2B40),
            "hold": read32(PLAYER + 0x1464),
            "act": (read16(PLAYER + 0x2506), read16(PLAYER + 0x250A)),
            "mode": read32(PLAYER + 0x1470),
        }

    # (the zero above started 0x1000 before PLAYER; use a clean explicit clear)
    def clear_player():
        mu.mem_write(PLAYER, bytes(0x3000))

    clear_player()
    result = run_respawn(True, 3)
    check("local cart respawn: set_action(player, 1, 0, 0) called once",
          result["set_action_calls"] == 1 and result["set_action_action"] == 0 and result["set_action_group"] == 1,
          f"calls={result['set_action_calls']} group={result['set_action_group']} action={result['set_action_action']}")
    check("local cart respawn: wake timer cleared", result["timer"] == 0, hex(result["timer"]))
    check("local cart respawn: input hold cleared", result["hold"] == 0, hex(result["hold"]))
    check("local cart respawn: action is standing 0x0001:0", result["act"] == (1, 0), f"{result['act'][0]:#06x}:{result['act'][1]:#06x}")
    logs_now = read32(RECORD + REC_LOG_CALLS)
    check("cart skip logged once", logs_now == 4, str(logs_now))

    clear_player()
    result = run_respawn(False, 3)
    check("remote/NPC cart respawn untouched",
          result["set_action_calls"] == 0 and result["timer"] == 0x44160000 and result["hold"] == 0x41A00000 and
          result["act"] == (0x200, 0), f"calls={result['set_action_calls']} timer={result['timer']:#x} act={result['act']}")

    clear_player()
    result = run_respawn(True, 2)
    check("local normal respawn (mode 2) untouched",
          result["set_action_calls"] == 0 and result["timer"] == 0x44160000 and result["hold"] == 0x41A00000 and
          result["act"] == (0x200, 0), f"calls={result['set_action_calls']} timer={result['timer']:#x} act={result['act']}")

    logs_now = read32(RECORD + REC_LOG_CALLS)
    check("no extra logs after first cart skip", logs_now == 4, str(logs_now))

    print(f"\n{sum(checks)}/{len(checks)} checks passed")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
