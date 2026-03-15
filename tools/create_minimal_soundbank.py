#!/usr/bin/env python3
"""
Create a minimal self-contained soundbank for SAM8905 testing.

Packs program table, algorithms, envelopes, modulators, and program data
into a compact binary with relocated pointers.

Usage:
    python3 create_minimal_soundbank.py [--program NAME] [output.bin]
"""

import sys
from dataclasses import dataclass
from typing import List, Optional
from samsound.program.parser import parse_program, get_word_be

# Source ROM for extracting program data
ROM_PATH = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"

BIN_START = 0x2000
#BIN_START = 0x0800


def get_word_le(data: bytes, offset: int) -> int:
    return data[offset] | (data[offset + 1] << 8)


def put_word_be(data: bytearray, offset: int, value: int):
    data[offset] = (value >> 8) & 0xFF
    data[offset + 1] = value & 0xFF


def put_word_le(data: bytearray, offset: int, value: int):
    data[offset] = value & 0xFF
    data[offset + 1] = (value >> 8) & 0xFF


def find_program_by_name(rom: bytes, name: str) -> Optional[int]:
    """Find program address by name."""
    tables = [
        (0x0040, 66),   # Multi
        (0x00C4, 46),   # Simple
        (0x0140, 119),  # Sub
    ]
    # Also check kflop special address
    if name.lower() == 'kflop':
        return 0x45D4

    for ptr_table, num_programs in tables:
        for i in range(num_programs):
            prog_addr = get_word_be(rom, ptr_table + i * 2)
            if prog_addr < len(rom):
                prog_name = rom[prog_addr:prog_addr + 8].rstrip(b'\x00 ').decode('ascii', errors='replace')
                if prog_name.lower() == name.lower():
                    return prog_addr
    return None


def create_minimal_soundbank(rom: bytes, prog_addr: int, base_addr: int = 0x0000,
                              num_programs: int = 16) -> bytes:
    """
    Create a minimal self-contained soundbank from a program.

    Layout (relative to base_addr):
        +0x0000: Program pointer table (num_programs * 2 bytes)
        +0x0020: Algorithm data (64 bytes)
        +0x0060: Envelope data (variable)
        +0x00XX: Modulator data (12 bytes each)
        +0x00XX: Program data (header + DRAM stream)
    """
    prog = parse_program(rom, prog_addr)
    print(f"Source program: {prog.name} at 0x{prog_addr:04X}")
    print(f"  aram_ptr: 0x{prog.aram_ptr:04X}")
    print(f"  modulators: {len(prog.modulators)}")
    print(f"  envelopes: {len(prog.envelopes)}")
    print(f"  dram_handlers: {len(prog.dram_handlers)}")

    # Extract algorithm data (64 bytes)
    if prog.aram_ptr and prog.aram_ptr < len(rom):
        aram_data = rom[prog.aram_ptr:prog.aram_ptr + 64]
    else:
        aram_data = bytes([0xFF] * 64)
        print("  WARNING: No algorithm data!")

    # Extract envelope data
    envelope_data_list = []
    envelope_orig_addrs = []
    for env in prog.envelopes:
        if env.rom_addr:
            env_bytes = env.encode()
            envelope_data_list.append(env_bytes)
            envelope_orig_addrs.append(env.rom_addr)

    # Extract modulator data
    modulator_data_list = []
    modulator_orig_addrs = []
    modulator_env_indices = []  # Which envelope each modulator references
    for mod in prog.modulators:
        if mod.rom_addr:
            mod_bytes = bytearray(mod.encode())
            modulator_data_list.append(mod_bytes)
            modulator_orig_addrs.append(mod.rom_addr)
            # Find which envelope this modulator references
            env_idx = -1
            for i, orig_addr in enumerate(envelope_orig_addrs):
                if mod.env_ptr == orig_addr:
                    env_idx = i
                    break
            modulator_env_indices.append(env_idx)

    # Find program data extent
    # Header is 15 bytes, then modulator list, then DRAM stream
    pos = prog_addr + 15
    # Skip modulator list
    while pos + 2 <= len(rom):
        mod_ptr = get_word_le(rom, pos)
        pos += 2
        if mod_ptr == 0:
            break
    dram_start = pos

    # Find DRAM stream end by compiling handlers
    from dram_stream_compiler import compile_dram_stream
    dram_compiled = compile_dram_stream(prog.dram_handlers)
    dram_end = dram_start + len(dram_compiled)

    header_data = bytearray(rom[prog_addr:prog_addr + 15])
    modlist_data = bytearray(rom[prog_addr + 15:dram_start])
    dram_data = rom[dram_start:dram_end]

    print(f"  header: {len(header_data)} bytes")
    print(f"  modlist: {len(modlist_data)} bytes ({len(prog.modulators)} ptrs)")
    print(f"  dram: {len(dram_data)} bytes")

    # Calculate layout
    ptr_table_size = num_programs * 2
    aram_offset = ptr_table_size

    envelope_offset = aram_offset + len(aram_data)
    total_envelope_size = sum(len(e) for e in envelope_data_list)

    modulator_offset = envelope_offset + total_envelope_size
    total_modulator_size = sum(len(m) for m in modulator_data_list)

    program_offset = modulator_offset + total_modulator_size
    program_size = len(header_data) + len(modlist_data) + len(dram_data)

    total_size = program_offset + program_size

    # Create output buffer
    output = bytearray(total_size)

    # Calculate absolute addresses
    aram_addr = base_addr + aram_offset
    program_addr_new = base_addr + program_offset

    # Build envelope address map (old -> new)
    envelope_new_addrs = []
    env_pos = envelope_offset
    for env_bytes in envelope_data_list:
        envelope_new_addrs.append(base_addr + env_pos)
        env_pos += len(env_bytes)

    # Build modulator address map (old -> new)
    modulator_new_addrs = []
    mod_pos = modulator_offset
    for mod_bytes in modulator_data_list:
        modulator_new_addrs.append(base_addr + mod_pos)
        mod_pos += len(mod_bytes)

    # 1. Write program pointer table
    for i in range(num_programs):
        put_word_be(output, i * 2, program_addr_new)

    # 2. Write algorithm data
    output[aram_offset:aram_offset + len(aram_data)] = aram_data

    # 3. Write envelope data
    env_pos = envelope_offset
    for env_bytes in envelope_data_list:
        output[env_pos:env_pos + len(env_bytes)] = env_bytes
        env_pos += len(env_bytes)

    # 4. Write modulator data (update envelope pointers)
    mod_pos = modulator_offset
    for i, mod_bytes in enumerate(modulator_data_list):
        env_idx = modulator_env_indices[i]
        if env_idx >= 0:
            new_env_addr = envelope_new_addrs[env_idx]
            put_word_le(mod_bytes, 0, new_env_addr)  # env_ptr is LE at offset 0
        output[mod_pos:mod_pos + len(mod_bytes)] = mod_bytes
        mod_pos += len(mod_bytes)

    # 5. Write program data
    # Update aram_ptr in header (offset 10-11, LE)
    put_word_le(header_data, 10, aram_addr)

    # Update modulator pointers in mod list
    modlist_pos = 0
    for i, orig_addr in enumerate(modulator_orig_addrs):
        # Find this modulator in the modlist and update its pointer
        search_pos = 0
        while search_pos + 2 <= len(modlist_data):
            ptr = get_word_le(modlist_data, search_pos)
            if ptr == 0:
                break
            if ptr == orig_addr:
                put_word_le(modlist_data, search_pos, modulator_new_addrs[i])
            search_pos += 2

    # Write header + modlist + dram
    pos = program_offset
    output[pos:pos + len(header_data)] = header_data
    pos += len(header_data)
    output[pos:pos + len(modlist_data)] = modlist_data
    pos += len(modlist_data)
    output[pos:pos + len(dram_data)] = dram_data

    # Print layout info
    print(f"\nMinimal soundbank layout (base=0x{base_addr:04X}):")
    print(f"  0x{base_addr:04X}: Program table ({num_programs} entries, {ptr_table_size} bytes)")
    print(f"  0x{aram_addr:04X}: Algorithm ({len(aram_data)} bytes)")
    for i, (env_addr, env_bytes) in enumerate(zip(envelope_new_addrs, envelope_data_list)):
        print(f"  0x{env_addr:04X}: Envelope[{i}] ({len(env_bytes)} bytes)")
    for i, (mod_addr, mod_bytes) in enumerate(zip(modulator_new_addrs, modulator_data_list)):
        env_idx = modulator_env_indices[i]
        env_ref = f"-> env[{env_idx}]" if env_idx >= 0 else "-> ???"
        print(f"  0x{mod_addr:04X}: Modulator[{i}] ({len(mod_bytes)} bytes) {env_ref}")
    print(f"  0x{program_addr_new:04X}: Program {prog.name} ({program_size} bytes)")
    print(f"  Total: {total_size} bytes")

    return bytes(output)


def main():
    # program_name = "kflop"
    #output_path = "/tmp/minimal_soundbank.bin"
    program_name = "epiano9"
    output_path = "/home/jeff/bastel/mame/mame/roms/ms4/minimal_epiano9.bin"
    # program_name = "drotoorg"
    # output_path = "/home/jeff/bastel/mame/mame/roms/ms4/minimal_drotorg.bin"
    # program_name = "whistle"
    #program_name = "wind"

    #output_path = "/home/jeff/bastel/mame/mame/roms/ms4/extprog.bin"

    # Parse args
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--program" and i + 1 < len(args):
            program_name = args[i + 1]
            i += 2
        elif not args[i].startswith("-"):
            output_path = args[i]
            i += 1
        else:
            i += 1

    with open(ROM_PATH, 'rb') as f:
        rom = f.read()

    prog_addr = find_program_by_name(rom, program_name)
    if prog_addr is None:
        print(f"Error: Program '{program_name}' not found")
        return 1

    soundbank = create_minimal_soundbank(rom, prog_addr, base_addr=BIN_START, num_programs=16)

    with open(output_path, 'wb') as f:
        f.write(soundbank)

    print(f"\nOutput: {output_path}")

    # Hex dump first 64 bytes
    print("\nHex dump (first 64 bytes):")
    for i in range(0, min(64, len(soundbank)), 16):
        hex_str = ' '.join(f'{b:02X}' for b in soundbank[i:i+16])
        print(f"  {BIN_START+i:04X}: {hex_str}")

    return 0


if __name__ == '__main__':
    sys.exit(main())
