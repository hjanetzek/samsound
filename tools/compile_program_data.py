#!/usr/bin/env python3
"""
Compile MS4 program data to binary.

Parses all programs from ROM, compiles them back, and writes to a binary file
with program data at correct ROM offsets. Non-program regions filled with 0xFF.

Usage:
    python3 compile_program_data.py [--map] [output.bin]

Options:
    --map       Show memory map of all compiled regions
    output.bin  Output file (defaults to /tmp/ms4_program_data.bin)
"""

import sys
from samsound.program.parser import (
    parse_program, parse_zone_linkage_tables,
    get_word_be, get_word_le
)
from samsound.program.dram_stream import compile_dram_stream

ROM_PATH = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"
DEFAULT_OUTPUT = "/tmp/ms4_program_data.bin"


def compile_program_data(rom: bytes, verbose: bool = True, collect_regions: bool = False):
    """
    Compile all program data from ROM.

    Returns a bytearray with program data at correct offsets, 0xFF elsewhere.
    If collect_regions is True, returns (bytearray, region_list) where region_list
    contains (start, end, type, name) tuples.
    """
    output = bytearray([0xFF] * len(rom))
    regions = []  # (start, end, type, name)

    def mark_region(start, end, region_type, name=""):
        regions.append((start, end, region_type, name))

    def write_bytes(addr, data, region_type, name=""):
        for i, b in enumerate(data):
            output[addr + i] = b
        mark_region(addr, addr + len(data), region_type, name)

    # 1. Program pointer tables (copy from ROM - these reference compiled programs)
    write_bytes(0x0040, rom[0x0040:0x0040 + 66*2], "ptr_table", "Multi program ptrs (66)")
    write_bytes(0x00C4, rom[0x00C4:0x00C4 + 46*2], "ptr_table", "Simple program ptrs (46)")
    # Note: there's extra data 0x0120-0x0140 that's part of the table area
    write_bytes(0x0120, rom[0x0120:0x0140], "ptr_table", "Simple table extension (16)")
    write_bytes(0x0140, rom[0x0140:0x0140 + 119*2], "ptr_table", "Sub-program ptrs (119)")

    # 1b. Algorithm 0 - loaded at startup by sam_aram_load_alg0, not referenced by programs
    # Located at 0x023A (right after SILENCE program header at 0x022E + 12 bytes)
    ALG0_ADDR = 0x023A
    write_bytes(ALG0_ADDR, rom[ALG0_ADDR:ALG0_ADDR + 64], "algorithm", "alg0 (startup)")

    # 1c. kflop - unreferenced MIDI program at 0x45D4 (program 127)
    # Uses alg0 (0x023A) and modulator at 0x0B84
    KFLOP_ADDR = 0x45D4

    # 2. Parse and compile all programs
    tables = [
        (0x0040, 66, "Multi"),
        (0x00C4, 46, "Simple"),
        (0x0140, 119, "Sub"),
    ]
    # Add kflop as special case (MIDI program 127)
    special_programs = [KFLOP_ADDR]

    tested_mod = set()
    tested_env = set()
    tested_kbd = set()
    tested_aram = set()

    programs_compiled = 0

    # Collect all program addresses from tables + special cases
    all_prog_addrs = []
    for ptr_table, num_programs, _ in tables:
        for i in range(num_programs):
            prog_addr = get_word_be(rom, ptr_table + i * 2)
            if prog_addr < len(rom):
                all_prog_addrs.append(prog_addr)
    all_prog_addrs.extend(special_programs)

    for prog_addr in all_prog_addrs:
        try:
            prog = parse_program(bytes(rom), prog_addr)

            # 0-slot programs (e.g., SILENCE) have minimal 12-byte header:
            # 8 bytes name + 1 null + 1 flags + 2 aram_ptr (no voice init ptr)
            slot_count = prog.flags & 0x0F
            if slot_count == 0:
                write_bytes(prog_addr, rom[prog_addr:prog_addr + 12], "program_header", prog.name)
                programs_compiled += 1
                continue

            # Find DRAM stream start
            pos = prog_addr + 15
            if rom[pos] != 0 or rom[pos+1] != 0:
                pos += 2
                while pos + 2 <= len(rom):
                    if get_word_le(rom, pos) == 0:
                        pos += 2
                        break
                    pos += 2
            else:
                pos += 2

            dram_start = pos

            # Write program header
            write_bytes(prog_addr, rom[prog_addr:dram_start], "program_header", prog.name)

            # Write compiled DRAM stream
            compiled_stream = compile_dram_stream(prog.dram_handlers)
            write_bytes(dram_start, compiled_stream, "program_dram", prog.name)

            # Modulators
            for mod in prog.modulators:
                if mod.rom_addr and mod.rom_addr not in tested_mod:
                    tested_mod.add(mod.rom_addr)
                    write_bytes(mod.rom_addr, mod.encode(), "modulator", prog.name)

            # Envelopes
            for env in prog.envelopes:
                if env.rom_addr and env.rom_addr not in tested_env:
                    tested_env.add(env.rom_addr)
                    write_bytes(env.rom_addr, env.encode(), "envelope", prog.name)

            # Kbd scaling tables
            kbd = prog.kbd_scaling
            if kbd.rom_addr and kbd.rom_addr not in tested_kbd and kbd.tables:
                tested_kbd.add(kbd.rom_addr)
                write_bytes(kbd.tables_ptr, kbd.encode_tables(), "kbd_scaling", prog.name)

            # A-RAM
            if prog.aram_ptr and prog.aram_ptr not in tested_aram and prog.aram_words:
                tested_aram.add(prog.aram_ptr)
                aram_bytes = b''
                for word in prog.aram_words:
                    aram_bytes += bytes([word & 0xFF, (word >> 8) & 0xFF])
                write_bytes(prog.aram_ptr, aram_bytes, "algorithm", prog.name)

            programs_compiled += 1

        except Exception as e:
            if verbose:
                print(f"Error at 0x{prog_addr:04X}: {e}")

    # 3. Zone linkage tables
    linkage = parse_zone_linkage_tables(bytes(rom))
    write_bytes(0xC8E3, linkage.encode_split_point_table(), "zone_split", "Zone split points")
    write_bytes(0xCE33, linkage.encode_subprog_index_table(), "zone_subprog", "Zone subprog indices")

    if verbose:
        # Merge contiguous regions for summary
        regions.sort(key=lambda x: x[0])
        merged = []
        for start, end, rtype, name in regions:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]), merged[-1][2], merged[-1][3])
            else:
                merged.append((start, end, rtype, name))

        total_data = sum(end - start for start, end, _, _ in merged)
        print(f"Programs compiled: {programs_compiled}")
        print(f"Modulators: {len(tested_mod)}")
        print(f"Envelopes: {len(tested_env)}")
        print(f"Kbd scaling: {len(tested_kbd)}")
        print(f"A-RAM algorithms: {len(tested_aram)}")
        print(f"Zone configs: {len(linkage.configs)}")
        print(f"Contiguous regions: {len(merged)}")
        print(f"Total program data: {total_data} bytes")
        print(f"Fill (0xFF): {len(output) - total_data} bytes")

    if collect_regions:
        return output, regions
    return output


def print_memory_map(rom: bytes, regions: list):
    """Print memory map of all compiled regions."""
    # Sort regions by start address
    regions = sorted(regions, key=lambda x: x[0])

    # Find extent of compiled data
    if not regions:
        print("No regions compiled")
        return

    min_addr = min(r[0] for r in regions)
    max_addr = max(r[1] for r in regions)

    # Merge overlapping regions for total calculation
    merged = []
    for start, end, rtype, name in regions:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]), merged[-1][2], merged[-1][3])
        else:
            merged.append((start, end, rtype, name))

    total_bytes = sum(end - start for start, end, _, _ in merged)

    # Count by type
    type_stats = {}
    for start, end, rtype, name in regions:
        size = end - start
        if rtype not in type_stats:
            type_stats[rtype] = {'count': 0, 'bytes': 0}
        type_stats[rtype]['count'] += 1
        type_stats[rtype]['bytes'] += size

    # Find gaps (areas in ROM that are not compiled)
    gaps = []
    prev_end = min_addr
    for start, end, _, _ in merged:
        if start > prev_end:
            # Check if gap has non-0xFF data in ROM
            gap_data = rom[prev_end:start]
            non_ff = sum(1 for b in gap_data if b != 0xFF)
            if non_ff > 0:
                gaps.append((prev_end, start, non_ff))
        prev_end = max(prev_end, end)

    # Print header
    print("=" * 90)
    print("COMPILED MEMORY MAP")
    print("=" * 90)
    print()
    print(f"Compiled range: 0x{min_addr:04X} - 0x{max_addr:04X} ({max_addr - min_addr} bytes)")
    print(f"Total regions: {len(regions)} ({total_bytes} bytes)")
    print(f"Gaps with data: {len(gaps)} ({sum(g[1]-g[0] for g in gaps)} bytes)")
    print()

    # Print by type
    print("By type:")
    for rtype in sorted(type_stats.keys()):
        stats = type_stats[rtype]
        print(f"  {rtype:20s}: {stats['count']:4d} regions, {stats['bytes']:6d} bytes")
    print()

    # Print detailed map
    print("-" * 90)
    print(f"{'Start':8s} {'End':8s} {'Size':6s} {'Type':20s} {'Name'}")
    print("-" * 90)

    # Interleave regions and gaps
    all_items = []
    for start, end, rtype, name in regions:
        all_items.append((start, end, rtype, name, False))
    for start, end, non_ff in gaps:
        # Try to identify what's in the gap
        gap_preview = rom[start:start+8].hex(' ')
        all_items.append((start, end, "*** GAP ***", f"{non_ff} non-FF bytes: {gap_preview}...", True))

    all_items.sort(key=lambda x: (x[0], x[4]))  # Sort by start, gaps after regions

    for start, end, rtype, name, is_gap in all_items:
        size = end - start
        if is_gap:
            print(f"0x{start:04X}  0x{end:04X}  {size:5d}   {rtype:20s} {name}")
        else:
            print(f"0x{start:04X}  0x{end:04X}  {size:5d}   {rtype:20s} {name}")


def verify_against_original(original: bytes, compiled: bytes) -> bool:
    """Verify compiled program data matches original ROM."""
    mismatches = 0

    i = 0
    while i < len(compiled):
        if compiled[i] != 0xFF:
            if compiled[i] != original[i]:
                mismatches += 1
                if mismatches <= 5:
                    print(f"  Mismatch at 0x{i:04X}: orig=0x{original[i]:02X} compiled=0x{compiled[i]:02X}")
        i += 1

    return mismatches == 0


def main():
    show_map = '--map' in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    output_path = args[0] if args else DEFAULT_OUTPUT

    with open(ROM_PATH, 'rb') as f:
        rom = f.read()

    print(f"Input ROM: {ROM_PATH} ({len(rom)} bytes)")
    print()

    if show_map:
        compiled, regions = compile_program_data(rom, verbose=True, collect_regions=True)
        print()
        print_memory_map(rom, regions)
    else:
        compiled = compile_program_data(rom, verbose=True)

    # Verify
    print()
    if verify_against_original(rom, bytes(compiled)):
        print("✓ All program data matches original ROM")
    else:
        print("✗ Mismatches found!")
        return 1

    # Write output
    with open(output_path, 'wb') as f:
        f.write(compiled)

    print(f"\nOutput: {output_path}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
