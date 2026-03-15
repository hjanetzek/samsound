#!/usr/bin/env python3
"""
Verify program compiler round-trip correctness.

Compares compiled program data against original ROM to find mismatches.

Usage:
    python3 verify_program_compiler.py [--verbose] [--region START END]
"""

import sys
from samsound.program.parser import (
    parse_program, parse_zone_linkage_tables, scan_dram_stream_end,
    get_word_be, get_word_le
)
from samsound.program.dram_stream import compile_dram_stream

ROM_PATH = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"

# Program pointer tables
TABLES = [
    (0x0040, 66, "Multi"),
    (0x00C4, 46, "Simple"),
    (0x0140, 119, "Sub"),
]
UNDEFINED_ADDR = 0x022E


def get_all_program_addrs(rom):
    """Get all valid program addresses sorted by memory location."""
    addrs = set()
    for table, num, _ in TABLES:
        for i in range(num):
            addr = get_word_be(rom, table + i*2)
            if addr != UNDEFINED_ADDR and addr < len(rom):
                addrs.add(addr)
    return sorted(addrs)


def find_dram_stream_bounds(rom, addr):
    """Find DRAM stream start and end addresses."""
    pos = addr + 15
    first_mod = get_word_le(rom, pos)
    if first_mod != 0:
        pos += 2
        while pos + 2 <= len(rom):
            if get_word_le(rom, pos) == 0:
                pos += 2
                break
            pos += 2
    else:
        pos += 2
    dram_start = pos
    dram_end = scan_dram_stream_end(rom, dram_start)
    return dram_start, dram_end


def verify_dram_stream(rom, addr, verbose=False):
    """Verify DRAM stream round-trip for a program."""
    try:
        prog = parse_program(rom, addr, parse_envelopes=False)
        dram_start, dram_end = find_dram_stream_bounds(rom, addr)

        original = rom[dram_start:dram_end]
        compiled = compile_dram_stream(prog.dram_handlers)

        if original == compiled:
            return True, None
        else:
            return False, {
                'name': prog.name,
                'addr': addr,
                'dram_start': dram_start,
                'dram_end': dram_end,
                'original_len': len(original),
                'compiled_len': len(compiled),
                'original': original.hex(' '),
                'compiled': compiled.hex(' '),
            }
    except Exception as e:
        return False, {'addr': addr, 'error': str(e)}


def verify_all_programs(rom, verbose=False):
    """Verify all programs and return mismatches."""
    mismatches = []
    for table, num, table_name in TABLES:
        for i in range(num):
            addr = get_word_be(rom, table + i*2)
            if addr == UNDEFINED_ADDR or addr >= len(rom):
                continue

            ok, info = verify_dram_stream(rom, addr, verbose)
            if not ok:
                info['table'] = table_name
                info['index'] = i
                mismatches.append(info)

    return mismatches


def compare_regions(rom, compiled, start, end):
    """Compare a region byte-by-byte, return mismatch ranges."""
    mismatches = []
    for i in range(start, end):
        if rom[i] != compiled[i]:
            mismatches.append(i)

    if not mismatches:
        return []

    # Group into ranges
    ranges = []
    range_start = mismatches[0]
    range_end = mismatches[0]

    for i in mismatches[1:]:
        if i == range_end + 1:
            range_end = i
        else:
            ranges.append((range_start, range_end + 1))
            range_start = i
            range_end = i
    ranges.append((range_start, range_end + 1))

    return ranges


def main():
    verbose = '--verbose' in sys.argv or '-v' in sys.argv

    with open(ROM_PATH, 'rb') as f:
        rom = f.read()

    print(f"ROM: {ROM_PATH}")
    print()

    # 1. Verify DRAM stream round-trip
    print("=== DRAM Stream Round-Trip ===")
    mismatches = verify_all_programs(rom, verbose)
    if mismatches:
        print(f"FAILED: {len(mismatches)} programs have DRAM stream mismatches")
        for m in mismatches[:5]:
            if 'error' in m:
                print(f"  {m['addr']:04X}: ERROR: {m['error']}")
            else:
                print(f"  {m['addr']:04X} {m['name']}: {m['original_len']} vs {m['compiled_len']} bytes")
                if verbose:
                    print(f"    Original: {m['original'][:60]}...")
                    print(f"    Compiled: {m['compiled'][:60]}...")
    else:
        print("PASSED: All DRAM streams round-trip correctly")

    # 2. Compile full program data binary
    print()
    print("=== Full Binary Comparison ===")

    from compile_program_data import compile_program_data
    compiled = compile_program_data(rom, verbose=False)

    # Compare program data region (0x0040 to end of last program)
    sorted_addrs = get_all_program_addrs(rom)
    last_prog = sorted_addrs[-1]
    _, last_dram_end = find_dram_stream_bounds(rom, last_prog)

    start = 0x0040
    end = 0x92b0 # last_dram_end

    ranges = compare_regions(rom, compiled, start, end)
    if ranges:
        total_mismatch = sum(e - s for s, e in ranges)
        print(f"FAILED: {len(ranges)} mismatch ranges ({total_mismatch} bytes)")
        print(f"  Region: 0x{start:04X} - 0x{end:04X}")
        for s, e in ranges[:100]:
            size = e - s
            orig_bytes = rom[s:s+min(16, size)].hex(' ')
            print(f"  0x{s:04X} - 0x{e:04X} ({size} bytes): {orig_bytes}...")
        if len(ranges) > 100:
            print(f"  ... and {len(ranges) - 100} more ranges")
    else:
        print(f"PASSED: Region 0x{start:04X} - 0x{end:04X} matches")

    # 3. Check specific known issues
    print()
    print("=== Known Issues ===")

    # SILENCE program
    silence_data = rom[UNDEFINED_ADDR:UNDEFINED_ADDR+15]
    if compiled[UNDEFINED_ADDR] == 0xFF:
        print(f"  SILENCE (0x{UNDEFINED_ADDR:04X}): Not compiled (treated as undefined)")
    else:
        print(f"  SILENCE (0x{UNDEFINED_ADDR:04X}): Compiled")

    # Orphaned data at 0x0B84
    if compiled[0x0B84] == 0xFF:
        print(f"  Orphaned modulator (0x0B84): Not compiled")
    else:
        print(f"  Orphaned modulator (0x0B84): Compiled")

    # kflop at 0x45D4
    if compiled[0x45D4] == 0xFF:
        print(f"  kflop (0x45D4): Not compiled (orphaned)")
    else:
        print(f"  kflop (0x45D4): Compiled")

    return 0 if not mismatches and not ranges else 1


if __name__ == '__main__':
    sys.exit(main())
