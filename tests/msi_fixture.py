"""Offline fixtures shared by MSI import checks and PowerShell staging tests."""

import shutil
import struct
from pathlib import Path


def stage_checkout(root: Path) -> tuple[Path, Path]:
    """Copy the real build script and import checker alongside a synthetic client."""
    repo = Path(__file__).resolve().parents[1]
    script = root / "clients/windows/packaging/build-msi.ps1"
    checker = root / "scripts/ci/check_msi.py"
    for dest in (script, checker):
        dest.parent.mkdir(parents=True)
        shutil.copyfile(repo / dest.relative_to(root), dest)
    client = root / "clients/target/release/freefall-windows.exe"
    client.parent.mkdir(parents=True)
    client.write_bytes(pe(["kernel32.dll"]))
    return script, client


def pe(imports: list[str], delay: list[str] = (), *, pe32: bool = False) -> bytes:
    """A minimal PE file: one section holding import and delay-import descriptors and their names."""
    va, raw, opt_size = 0x1000, 0x200, 224 if pe32 else 240
    sec = bytearray(0x200)
    names_at = 0x100
    name_rva = {}
    for n in [*imports, *delay]:
        name_rva[n] = va + names_at
        sec[names_at : names_at + len(n) + 1] = n.encode() + b"\0"
        names_at += len(n) + 1
    for i, n in enumerate(imports):
        struct.pack_into("<IIIII", sec, 20 * i, 0, 0, 0, name_rva[n], 0)
    for i, n in enumerate(delay):
        struct.pack_into("<II", sec, 0x80 + 32 * i, 1, name_rva[n])
    head = bytearray(raw)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x40)
    head[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<HH", head, 0x44, 0x8664, 1)
    struct.pack_into("<H", head, 0x44 + 16, opt_size)
    opt = 0x58
    struct.pack_into("<H", head, opt, 0x10B if pe32 else 0x20B)
    dd = opt + (96 if pe32 else 112)
    struct.pack_into("<II", head, dd + 8, va, 20 * (len(imports) + 1))
    if delay:
        struct.pack_into("<II", head, dd + 8 * 13, va + 0x80, 32 * (len(delay) + 1))
    struct.pack_into("<8sIIII", head, opt + opt_size, b".idata", len(sec), va, len(sec), raw)
    return bytes(head + sec)
