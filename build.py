"""Build the one-second-revive Forge plugin NRO.

Works both in the workspace (.research/one-second-revive-src -> mods/one-second-revive)
and in a standalone checkout (project root -> ./romfs/nativeNX/plugins/).
"""

import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

PROJECT = Path(__file__).resolve().parent
SOURCE = PROJECT / "src"
BUILD = PROJECT / "build"
if (PROJECT / "romfs").is_dir():
    OUTPUT = PROJECT / "romfs" / "nativeNX" / "plugins" / "one_second_revive.nro"
else:
    MOD_DIR = PROJECT.parent.parent / "mods" / "one-second-revive"
    OUTPUT = MOD_DIR / "romfs" / "nativeNX" / "plugins" / "one_second_revive.nro"


def page_aligned(length: int) -> int:
    return (length + 4095) & ~4095


def elf_to_nro(elf: bytes) -> bytes:
    header = struct.unpack_from("<16sHHIIIIIHHHHHH", elf)
    if not header[0].startswith(b"\x7fELF\x01\x01\x01") or header[2] != 40:
        raise ValueError("expected little-endian ARM ELF32")
    segments = []
    for index in range(header[10]):
        offset = header[5] + index * header[9]
        kind, start, address, _, stored, mapped, flags, _ = struct.unpack_from("<8I", elf, offset)
        if kind == 1:
            if stored > mapped or start + stored > len(elf):
                raise ValueError("invalid ELF load segment extent")
            segments.append((address, start, stored, mapped, flags))
    segments.sort()
    if [segment[4] for segment in segments] != [5, 4, 6]:
        raise ValueError("expected executable, read-only and writable load segments")

    image = bytearray()
    locations = []
    for address, start, stored, mapped, _ in segments:
        if address != len(image):
            raise ValueError("load segments must be contiguous after page alignment")
        padding = page_aligned(stored) - stored
        image.extend(elf[start:start + stored])
        image.extend(bytes(padding))
        locations.extend((address, stored + padding))
    module_offset, = struct.unpack_from("<I", image, 4)
    if module_offset < 0x80 or image[module_offset:module_offset + 4] != b"MOD0":
        raise ValueError("invalid NRO module record")

    writable_size = segments[-1][3]
    bss_size = page_aligned(writable_size) - locations[-1]
    struct.pack_into("<4sIII6III", image, 0x10, b"NRO0", 0, len(image), 0, *locations, bss_size, 0)
    # Kept as "step1" so the published NRO stays byte-identical to the build tested on Android.
    build_id = b"MHGU.OneSecondRevive.step1"
    image[0x40:0x60] = build_id.ljust(32, b"\0")
    return bytes(image)


def find_tool() -> tuple[str, str]:
    """Return ("zig", path) or ("gcc", path)."""
    zig_candidates = []
    if os.environ.get("ZIG"):
        zig_candidates.append(Path(os.environ["ZIG"]))
    if shutil.which("zig"):
        zig_candidates.append(Path(shutil.which("zig")))
    for candidate in zig_candidates:
        if candidate.is_file():
            return "zig", str(candidate)
    compiler = os.environ.get("ARM_CC") or shutil.which("arm-none-eabi-gcc")
    if compiler:
        return "gcc", compiler
    raise FileNotFoundError("Need zig on PATH (or set ZIG) or ARM_CC / arm-none-eabi-gcc")


def build() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    elf = BUILD / "one_second_revive.elf"
    kind, tool = find_tool()
    if kind == "zig":
        obj_c = BUILD / "one_second_revive.o"
        obj_s = BUILD / "nro_start.o"
        common = ["--target=arm-freestanding-eabi", "-mcpu=cortex_a57", "-marm"]
        subprocess.run([
            tool, "cc", *common, "-mfpu=neon", "-mfloat-abi=softfp",
            "-std=c11", "-O2", "-fPIC", "-ffreestanding", "-fno-builtin",
            "-fno-stack-protector", "-fno-unwind-tables", "-fno-asynchronous-unwind-tables",
            "-fvisibility=hidden", "-mtp=soft", "-g0", "-ffunction-sections", "-fdata-sections",
            "-Wall", "-Wextra", "-Werror", "-c",
            str(SOURCE / "one_second_revive.c"), "-o", str(obj_c),
        ], check=True)
        subprocess.run([
            tool, "cc", *common, "-g0", "-c", str(SOURCE / "nro_start.S"), "-o", str(obj_s),
        ], check=True)
        subprocess.run([
            tool, "ld.lld", "-m", "armelf", "-T", str(SOURCE / "nro.ld"),
            "-shared", "--gc-sections", "--hash-style=both",
            "--version-script=" + str(SOURCE / "exports.map"),
            "--build-id=none", "-z", "noexecstack", "-z", "max-page-size=0x1000",
            str(obj_s), str(obj_c), "-o", str(elf),
        ], check=True)
    else:
        subprocess.run([
            tool,
            "-std=c11", "-mcpu=cortex-a57", "-marm", "-mfpu=neon", "-mfloat-abi=softfp",
            "-O2", "-fPIC", "-ffreestanding", "-fno-builtin", "-fno-stack-protector",
            "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-fvisibility=hidden",
            "-nostdlib", "-shared", "-Wall", "-Wextra", "-Werror",
            str(SOURCE / "one_second_revive.c"), str(SOURCE / "nro_start.S"),
            "-Wl,-T," + str(SOURCE / "nro.ld"), "-Wl,--hash-style=both",
            "-Wl,--version-script=" + str(SOURCE / "exports.map"),
            "-Wl,--build-id=none", "-Wl,-z,noexecstack", "-Wl,-init,init,-fini,fini",
            "-o", str(elf),
        ], check=True)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    nro = elf_to_nro(elf.read_bytes())
    OUTPUT.write_bytes(nro)
    print(f"wrote {OUTPUT} ({len(nro)} bytes)")


if __name__ == "__main__":
    try:
        build()
    except Exception as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        raise
