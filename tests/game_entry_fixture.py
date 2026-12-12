"""Small on-disk PE fixture for read-only architecture checks, never executed."""
import struct
from pathlib import Path


def write_pe(path: Path, machine=0x8664):
    path.parent.mkdir(parents=True, exist_ok=True)
    optional_size = 240 if machine != 0x14c else 224
    data = bytearray(128 + 24 + optional_size + 40 + 512)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 60, 128)
    data[128:132] = b'PE\0\0'
    struct.pack_into('<HHIIIHH', data, 132, machine, 1, 0, 0, 0, optional_size, 0x22)
    struct.pack_into('<H', data, 152, 0x10b if machine == 0x14c else 0x20b)
    path.write_bytes(data)
    return path


def game_dir(root: Path, machine=0x8664):
    write_pe(root / 'MicroClient64' / 'MicroClient.exe', machine)
    return root
