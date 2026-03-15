#!/usr/bin/env python3
"""
Quick round-trip test runner for program compiler.

Usage:
    python3 test_round_trip.py
"""

from samsound.program.parser import test_all_programs, test_zone_linkage_round_trip

ROM_PATH = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"

def main():
    with open(ROM_PATH, 'rb') as f:
        rom = f.read()

    total_passed = 0
    total_failed = 0

    # Multi programs
    passed, failed, errors = test_all_programs(rom, 0x0040, 66)
    print(f"Multi:  {passed} passed, {failed} failed")
    total_passed += passed
    total_failed += failed
    for e in errors[:3]:
        print(f"  {e}")

    # Simple programs
    passed, failed, errors = test_all_programs(rom, 0x00C4, 46)
    print(f"Simple: {passed} passed, {failed} failed")
    total_passed += passed
    total_failed += failed
    for e in errors[:3]:
        print(f"  {e}")

    # Sub-programs
    passed, failed, errors = test_all_programs(rom, 0x0140, 119)
    print(f"Sub:    {passed} passed, {failed} failed")
    total_passed += passed
    total_failed += failed
    for e in errors[:3]:
        print(f"  {e}")

    # Zone linkage
    ok, msg = test_zone_linkage_round_trip(rom)
    print(f"Zones:  {msg}")
    if ok:
        total_passed += 1
    else:
        total_failed += 1

    print()
    print(f"TOTAL: {total_passed} passed, {total_failed} failed")

    return 0 if total_failed == 0 else 1


if __name__ == '__main__':
    import sys
    sys.exit(main())
