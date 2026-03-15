#!/usr/bin/env python3
"""
D-RAM Init Comparison: sam_control.py vs MAME Firmware

Compares the initial D-RAM values computed by compute_dram_from_handlers()
against real firmware D-RAM writes captured from MAME via trace_dram_timeline.lua.

Usage:
    python3 sam8905/compare_dram.py -p 67                     # Single program
    python3 sam8905/compare_dram.py -p 67 -n 48 -v 80        # Custom note/vel
    python3 sam8905/compare_dram.py --batch                   # Programs 0-126
    python3 sam8905/compare_dram.py --batch --no-cache        # Force MAME re-run
    python3 sam8905/compare_dram.py --python-only -p 67       # No MAME
    python3 sam8905/compare_dram.py --list                    # List programs
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Add parent dir for imports

from samsound.program.parser import parse_program, parse_programs_from_table
from samsound.control.sam_control import (compute_dram_from_handlers, load_ms4_rom,
                         SAMControl, MASK19)


# =============================================================================
# Constants
# =============================================================================

# MS4 ROM program pointer table
PTR_TABLE_ADDR = 0x0040
NUM_PROGRAMS = 247
UNDEFINED_ADDR = 0x022E

# First 127 entries map directly to MIDI program numbers
DIRECT_PROGRAM_COUNT = 127

# MAME paths (relative to MAME root dir)
MAME_EXE = "./mamemuse"
MAME_MACHINE = "ms4"
TRACE_SCRIPT = "sam8905/scripts/trace_dram_timeline.lua"
DEBUG_GO_SCRIPT = "sam8905/debug_go.txt"
MAME_OUTPUT_JSON = "dram_timeline.json"

# Cache directory (relative to this script)
CACHE_DIR = Path(__file__).parent / "cache" / "dram_traces"

# Caller ranges for mismatch diagnostics
CALLER_RANGES = [
    (0x9A79, 0x9BA6, "voice_init_slots"),
    (0x9BA7, 0x9FCC, "periodic_voice_update"),
    (0x9FCD, 0xA18E, "modulation_write_dram"),
    (0xA18F, 0xA33D, "dram_slot_amplitude_update"),
    (0xA33E, 0xA470, "dram_slot_portamento_update"),
    (0xA471, 0xA4BB, "envelope_write_dram"),
    (0xA4BC, 0xA4CD, "sam_write_dram"),
    (0xA4CE, 0xA50C, "sam_dram_write_wait"),
    (0xA50D, 0xA522, "sam_dram_modify_ctrl"),
    (0xA523, 0xA546, "sam_dram_write_word15"),
    (0xA9BD, 0xADBC, "voice_note_init_dram"),
    (0xADBD, 0xB02F, "dram_config_handler_08"),
    (0xB030, 0xB221, "dram_config_handler_10"),
    (0xB222, 0xB277, "dram_config_handler_18"),
    (0xB278, 0xB2FF, "dram_config_handler_20"),
]


# =============================================================================
# Program Table
# =============================================================================

_prog_map = None  # Lazy loaded: {midi_program: CompiledProgram}
_rom_data = None


def _load_program_table():
    """Load ROM and build program index. Returns (rom, prog_map)."""
    global _prog_map, _rom_data
    if _prog_map is not None:
        return _rom_data, _prog_map

    _rom_data = load_ms4_rom()
    if _rom_data is None:
        print("ERROR: Cannot load MS4 ROM")
        sys.exit(1)

    programs = parse_programs_from_table(_rom_data, PTR_TABLE_ADDR, NUM_PROGRAMS,
                                         UNDEFINED_ADDR)
    _prog_map = {idx: prog for idx, prog in programs}
    return _rom_data, _prog_map


# =============================================================================
# Python D-RAM Generation
# =============================================================================

def get_python_dram(midi_program: int, note: int, velocity: int) -> Optional[List[int]]:
    """Compute D-RAM init values via compute_dram_from_handlers().

    Returns list of 16 D-RAM words (19-bit) or None if program not found.
    """
    rom, prog_map = _load_program_table()
    prog = prog_map.get(midi_program)
    if prog is None:
        return None
    return compute_dram_from_handlers(
        prog.dram_handlers, prog.aram_words or [], note, velocity, rom=rom,
        kbd_tables=prog.kbd_scaling.tables if prog.kbd_scaling else None
    )


# =============================================================================
# MAME Trace + Cache
# =============================================================================

def _cache_path(program: int, note: int, velocity: int) -> Path:
    return CACHE_DIR / f"prog{program}_n{note}_v{velocity}.json"


def _get_mame_root() -> Path:
    """Get MAME root directory (where mamemuse lives)."""
    # Walk up from this script to find mamemuse
    d = Path(__file__).parent.parent
    if (d / "mamemuse").exists():
        return d
    # Try cwd
    if Path("mamemuse").exists():
        return Path(".")
    return d


def run_mame_trace(program: int, note: int, velocity: int,
                   duration_ms: int = 500, no_cache: bool = False) -> Optional[dict]:
    """Run MAME with trace_dram_timeline.lua, return parsed JSON.

    Uses cache by default. Pass no_cache=True to force re-run.
    """
    cp = _cache_path(program, note, velocity)

    # Check cache
    if not no_cache and cp.exists() and cp.stat().st_size > 10:
        try:
            with open(cp) as f:
                data = json.load(f)
            if data.get("program") == program:
                return data
        except (json.JSONDecodeError, KeyError):
            pass  # Stale cache, re-run

    mame_root = _get_mame_root()
    mame_exe = mame_root / MAME_EXE
    if not mame_exe.exists():
        print(f"ERROR: MAME executable not found at {mame_exe}")
        return None

    cmd = [
        str(mame_exe), MAME_MACHINE,
        "-debug",
        "-debugscript", DEBUG_GO_SCRIPT,
        "-autoboot_script", TRACE_SCRIPT,
        "-seconds_to_run", "10",
    ]

    env = os.environ.copy()
    env["DRAM_TEST_PROGRAM"] = str(program)
    env["DRAM_TEST_NOTE"] = str(note)
    env["DRAM_TEST_VELOCITY"] = str(velocity)
    env["DRAM_TEST_DURATION"] = str(duration_ms)

    print(f"  Running MAME for program {program}...")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, env=env,
            timeout=60, cwd=str(mame_root)
        )
    except subprocess.TimeoutExpired:
        print(f"  ERROR: MAME timed out for program {program}")
        return None
    except FileNotFoundError:
        print(f"  ERROR: Cannot execute {cmd[0]}")
        return None

    # MAME writes dram_timeline.json in its cwd (mame_root)
    output_json = mame_root / MAME_OUTPUT_JSON
    if not output_json.exists():
        print(f"  ERROR: MAME did not produce {MAME_OUTPUT_JSON}")
        if result.stderr:
            print(f"  stderr: {result.stderr[:200]}")
        return None

    try:
        with open(output_json) as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        print(f"  ERROR: Invalid JSON in {output_json}: {e}")
        return None

    # Verify the trace is for the right program
    if data.get("program") != program:
        print(f"  WARNING: trace has program={data.get('program')}, expected {program}")

    # Cache the parsed data (not the file, to avoid race conditions)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with open(cp, "w") as f:
        json.dump(data, f, indent=2)

    return data


def get_mame_init_dram(trace: dict) -> Tuple[Optional[List[int]], Dict[int, str]]:
    """Extract init D-RAM snapshot and per-word callers from trace JSON.

    Returns (dram_16_words, {word_idx: caller_name}).
    """
    init_tick = trace.get("init_tick", -1)
    if init_tick < 0:
        return None, {}

    # Find init snapshot
    dram = None
    for snap in trace.get("snapshots", []):
        if snap["tick"] == init_tick:
            dram = snap.get("dram", snap.get("words"))
            break

    # Extract callers for init writes
    callers = {}
    for w in trace.get("writes", []):
        if w["tick"] == init_tick:
            callers[w["word"]] = w.get("caller", "")

    return dram, callers


# =============================================================================
# Comparison
# =============================================================================

def get_caller_name(name: str) -> str:
    """Pass through caller name (already resolved in trace JSON)."""
    return name if name else "?"


def compare_single(program: int, note: int, velocity: int,
                   python_only: bool = False, no_cache: bool = False,
                   quiet: bool = False) -> Optional[dict]:
    """Compare D-RAM for one program. Returns result dict."""
    rom, prog_map = _load_program_table()
    prog = prog_map.get(program)
    if prog is None:
        if not quiet:
            print(f"Program {program}: not found in ROM table")
        return {"program": program, "status": "not_found"}

    # Python D-RAM
    py_dram = compute_dram_from_handlers(
        prog.dram_handlers, prog.aram_words or [], note, velocity, rom=rom,
        kbd_tables=prog.kbd_scaling.tables if prog.kbd_scaling else None
    )

    if python_only:
        if not quiet:
            print(f"\nProgram {program}: {prog.name}  | Note: {note}  Vel: {velocity}")
            print("-" * 50)
            for i in range(16):
                val = py_dram[i]
                marker = " *" if val != 0 else ""
                print(f"  D[{i:2d}] = 0x{val:05X}{marker}")
        return {
            "program": program, "name": prog.name,
            "status": "python_only", "py_dram": py_dram,
        }

    # MAME trace
    trace = run_mame_trace(program, note, velocity, no_cache=no_cache)
    if trace is None:
        if not quiet:
            print(f"Program {program}: MAME trace failed")
        return {
            "program": program, "name": prog.name,
            "status": "mame_failed", "py_dram": py_dram,
        }

    mame_dram, callers = get_mame_init_dram(trace)
    if mame_dram is None:
        if not quiet:
            print(f"Program {program}: no init snapshot in trace")
        return {
            "program": program, "name": prog.name,
            "status": "no_init", "py_dram": py_dram,
        }

    # Compare
    matches = 0
    mismatches = []
    for i in range(16):
        m = mame_dram[i] if i < len(mame_dram) else 0
        p = py_dram[i] if i < len(py_dram) else 0
        if m == p:
            matches += 1
        else:
            mismatches.append({
                "word": i, "mame": m, "python": p,
                "caller": callers.get(i, ""),
            })

    if not quiet:
        print(f"\nProgram {program}: {prog.name}  | Note: {note}  Vel: {velocity}")
        print("-" * 70)
        for i in range(16):
            m = mame_dram[i] if i < len(mame_dram) else 0
            p = py_dram[i] if i < len(py_dram) else 0
            caller = callers.get(i, "")
            if m == p:
                status = "OK"
            else:
                status = "MISMATCH"
            line = f"  D[{i:2d}]  MAME: 0x{m:05X}  Python: 0x{p:05X}  {status}"
            if m != p and caller:
                line += f"  ({caller})"
            print(line)
        print(f"  Result: {matches}/16 match")
        if mismatches:
            for mm in mismatches:
                diff = mm["mame"] ^ mm["python"]
                print(f"    D[{mm['word']:2d}]: MAME=0x{mm['mame']:05X} "
                      f"Py=0x{mm['python']:05X} XOR=0x{diff:05X}  {mm['caller']}")

    return {
        "program": program, "name": prog.name, "status": "compared",
        "matches": matches, "mismatches": mismatches,
        "py_dram": py_dram, "mame_dram": mame_dram,
    }


# =============================================================================
# Batch Mode
# =============================================================================

def run_batch(note: int, velocity: int, python_only: bool = False,
              no_cache: bool = False, program_range: Optional[Tuple[int, int]] = None):
    """Run comparison across all direct programs."""
    _rom, prog_map = _load_program_table()

    start, end = program_range or (0, DIRECT_PROGRAM_COUNT)
    programs = sorted(idx for idx in prog_map if start <= idx < end)

    print(f"Batch comparison: {len(programs)} programs, note={note}, vel={velocity}")
    if python_only:
        print("(Python-only mode, no MAME)")
    print("=" * 70)

    results: List[dict] = []
    for program in programs:
        r = compare_single(program, note, velocity,
                           python_only=python_only, no_cache=no_cache,
                           quiet=True)
        if r is None:
            r = {"program": program, "status": "error"}
        results.append(r)

        # Progress indicator
        status = r.get("status", "?")
        matches = r.get("matches", "?")
        name = r.get("name", "?")
        if status == "compared":
            n_mis = len(r.get("mismatches", []))
            tag = "OK" if n_mis == 0 else f"{n_mis} mismatch"
            print(f"  [{program:3d}] {name:12s}  {matches}/16  {tag}")
        elif status == "python_only":
            py = r.get("py_dram", [])
            nz = sum(1 for v in py if v != 0)
            print(f"  [{program:3d}] {name:12s}  {nz} non-zero D-RAM words")
        elif status == "not_found":
            print(f"  [{program:3d}] (not in ROM table)")
        else:
            print(f"  [{program:3d}] {name:12s}  {status}")

    # Summary
    compared = [r for r in results if r.get("status") == "compared"]
    if compared:
        perfect = sum(1 for r in compared if len(r.get("mismatches", [])) == 0)
        total = len(compared)
        print(f"\n{'=' * 70}")
        print(f"SUMMARY: {perfect}/{total} programs match perfectly")

        if perfect < total:
            print("\nMismatches:")
            for r in compared:
                mis = r.get("mismatches", [])
                if mis:
                    words = ", ".join(f"D[{m['word']}]" for m in mis)
                    print(f"  [{r['program']:3d}] {r.get('name', '?'):12s}  {words}")


# =============================================================================
# Update Tick Analysis
# =============================================================================

def _signed19(val: int) -> int:
    """Convert unsigned 19-bit to signed."""
    return val if val < 0x40000 else val - 0x80000


def _identify_slot_types(prog) -> Dict[int, str]:
    """Identify D-RAM slot types from handler data.

    Returns {slot_index: type_string} where type is:
      'pitch', 'amp_slope_rate', 'amp_slope_clev', 'amp_direct', 'xfer', 'output', 'nop'
    """
    from dram_stream_compiler import (PitchHandler, AmplitudeHandler,
                                       XferHandler, SlotNopHandler, OutputHandler)
    types = {}
    for h in prog.dram_handlers:
        if isinstance(h, PitchHandler):
            types[h.slot] = 'pitch'
        elif isinstance(h, AmplitudeHandler):
            if h.phase_inv:  # slope mode
                types[h.slot] = 'amp_slope_rate'
                types[h.slot - 1] = 'amp_slope_clev'
            else:
                types[h.slot] = 'amp_direct'
        elif isinstance(h, XferHandler):
            types[h.slot] = 'xfer'
        elif isinstance(h, SlotNopHandler):
            types[h.slot] = 'nop'
    # OutputHandler has no slot, writes D[15]
    for h in prog.dram_handlers:
        if isinstance(h, OutputHandler):
            types[15] = 'output'
            break
    return types


def show_updates(program: int, note: int, velocity: int,
                 max_ticks: int = 50, no_cache: bool = False):
    """Show D-RAM update timeline from MAME trace.

    Displays init values, then per-tick changes with slope convergence analysis.
    """
    rom, prog_map = _load_program_table()
    prog = prog_map.get(program)
    if prog is None:
        print(f"Program {program}: not found")
        return

    trace = run_mame_trace(program, note, velocity, no_cache=no_cache)
    if trace is None:
        print(f"Program {program}: no MAME trace available")
        return

    init_tick = trace.get("init_tick", -1)
    snaps = trace.get("snapshots", [])
    writes = trace.get("writes", [])
    if not snaps:
        print(f"Program {program}: no snapshots in trace")
        return

    slot_types = _identify_slot_types(prog)

    print(f"\nProgram {program}: {prog.name}  | Note: {note}  Vel: {velocity}")
    print(f"Init tick: {init_tick}  | Total snapshots: {len(snaps)}")
    print()

    # Show slot type map
    print("Slot types:")
    for s in sorted(slot_types.keys()):
        print(f"  D[{s:2d}] = {slot_types[s]}")
    print()

    # Identify slope pairs (CLEV slot, RATE slot)
    slope_pairs = []
    for s, t in slot_types.items():
        if t == 'amp_slope_rate':
            clev_slot = s - 1
            if slot_types.get(clev_slot) == 'amp_slope_clev':
                slope_pairs.append((clev_slot, s))

    # Find which words change across snapshots
    if len(snaps) < 2:
        print("Only 1 snapshot, no updates to analyze")
        return

    init_dram = snaps[0].get("dram", snaps[0].get("words", []))

    # Show slope convergence timeline
    if slope_pairs:
        for clev_slot, rate_slot in slope_pairs:
            print(f"=== Slope pair: D[{clev_slot}] (CLEV) / D[{rate_slot}] (RATE) ===")
            print(f"{'Tick':>5s}  {'CLEV':>10s}  {'RATE':>10s}  {'CLEV_signed':>12s}  "
                  f"{'delta':>8s}  Notes")
            print("-" * 70)

            prev_clev = None
            segment_count = 0
            for i, snap in enumerate(snaps[:max_ticks]):
                tick = snap["tick"]
                dram = snap.get("dram", snap.get("words", []))
                if len(dram) <= max(clev_slot, rate_slot):
                    continue

                clev = dram[clev_slot]
                rate = dram[rate_slot]
                clev_s = _signed19(clev)

                notes = []
                if prev_clev is not None:
                    delta = _signed19(clev) - _signed19(prev_clev)
                    delta_str = f"{delta:+d}"

                    # Detect segment reset: CLEV changed AND RATE=0
                    # (firmware writes RATE=0, CLEV=-target at segment boundary)
                    if delta != 0 and rate == 0:
                        segment_count += 1
                        target = -clev_s
                        target_byte = target >> 11 if target >= 0 else 0
                        notes.append(f"SEG #{segment_count} "
                                     f"(target=0x{target & 0x7FFFF:05X}, "
                                     f"byte≈{target_byte})")
                else:
                    delta_str = ""

                notes_str = "  ".join(notes)
                print(f"{tick:5d}  0x{clev:05X}  "
                      f"0x{rate:05X}  {clev_s:12d}  {delta_str:>8s}  {notes_str}")
                prev_clev = clev
            print()

    # Show non-slope word changes
    print("=== Non-slope D-RAM changes ===")
    changed_words = set()
    for i, snap in enumerate(snaps[1:max_ticks], 1):
        dram = snap.get("dram", snap.get("words", []))
        prev = snaps[i-1].get("dram", snaps[i-1].get("words", []))
        for w in range(16):
            if w < len(dram) and w < len(prev):
                stype = slot_types.get(w, '?')
                if stype in ('amp_slope_rate', 'amp_slope_clev'):
                    continue
                if dram[w] != prev[w]:
                    changed_words.add(w)
                    tick = snap["tick"]
                    print(f"  tick {tick:5d}: D[{w:2d}] ({stype:12s}) "
                          f"0x{prev[w]:05X} -> 0x{dram[w]:05X}")

    if not changed_words:
        print("  (no changes in non-slope words)")
    print()


# =============================================================================
# Simulation Comparison (Python updates vs MAME trace)
# =============================================================================

def sim_compare(program: int, note: int, velocity: int,
                max_ticks: int = 30, no_cache: bool = False):
    """Compare Python simulation D-RAM updates against MAME trace.

    Runs the Python SAMControl update() loop and compares slope pair
    values (CLEV/RATE) tick-by-tick with the MAME firmware trace.
    """
    rom, prog_map = _load_program_table()
    prog = prog_map.get(program)
    if prog is None:
        print(f"Program {program}: not found")
        return

    # Load MAME trace
    trace = run_mame_trace(program, note, velocity, no_cache=no_cache)
    if trace is None:
        print(f"Program {program}: no MAME trace available")
        return

    snaps = trace.get("snapshots", [])
    if len(snaps) < 2:
        print(f"Program {program}: insufficient snapshots")
        return

    # Run Python simulation
    ctrl = SAMControl(rom)
    ctrl.note_on(0, note, velocity, prog)
    if not ctrl.voices.voices:
        print(f"Program {program}: note_on failed")
        return

    slot = next(iter(ctrl.voices.voices))
    voice = ctrl.voices.voices[slot]
    dram_base = slot * 16

    # Identify slot types and slope pairs
    slot_types = _identify_slot_types(prog)
    slope_pairs = []
    for s, t in slot_types.items():
        if t == 'amp_slope_rate':
            clev_slot = s - 1
            if slot_types.get(clev_slot) == 'amp_slope_clev':
                slope_pairs.append((clev_slot, s))

    if not slope_pairs:
        print(f"Program {program}: no slope pairs to compare")
        return

    print(f"\nProgram {program}: {prog.name}  | Note: {note}  Vel: {velocity}")
    print(f"MAME snapshots: {len(snaps)}  | Slope pairs: {len(slope_pairs)}")
    print()

    # Capture init state (tick 0 = init snapshot)
    py_snapshots = []
    py_dram = [ctrl.sam.state.dram[dram_base + w] for w in range(16)]
    py_snapshots.append(list(py_dram))

    # Samples per update tick (~490 at 44.1kHz / 90Hz)
    samples_per_tick = 490

    # Run update ticks. We call update() directly (no ARAM execution) because:
    # 1. The MAME trace only captures firmware-written D-RAM values
    # 2. CLEV changes in the trace only at snap-reset points (firmware writes)
    # 3. Between snap resets, the trace shows stale CLEV from last firmware write
    # So we compare RATE values (written every tick) and CLEV at snap points.
    #
    # For CLEV accumulation between ticks, we manually compute what the SAM
    # chip would do: CLEV += RATE * samples_per_tick (matching ARAM RADD).
    # This simulated CLEV is used by _apply_amplitude_slope to compute RATE.
    num_ticks = min(max_ticks, len(snaps) - 1)
    for _ in range(num_ticks):
        # Simulate CLEV accumulation (SAM ARAM does CLEV += RATE per sample)
        for clev_s, rate_s in slope_pairs:
            rate_raw = ctrl.sam.state.dram[dram_base + rate_s]
            rate_signed = rate_raw if rate_raw < 0x40000 else rate_raw - 0x80000
            clev_raw = ctrl.sam.state.dram[dram_base + clev_s]
            clev_signed = clev_raw if clev_raw < 0x40000 else clev_raw - 0x80000
            new_clev = clev_signed + rate_signed * samples_per_tick
            ctrl.sam.state.dram[dram_base + clev_s] = new_clev & MASK19

        ctrl.update()
        py_dram = [ctrl.sam.state.dram[dram_base + w] for w in range(16)]
        py_snapshots.append(list(py_dram))

    # Compare slope pairs
    for clev_slot, rate_slot in slope_pairs:
        print(f"=== D[{clev_slot}]/D[{rate_slot}] (CLEV/RATE) ===")
        print(f"{'Tick':>5s}  "
              f"{'MAME_RATE':>10s} {'PY_RATE':>10s} {'Δ':>6s}  "
              f"{'MAME_CLEV':>10s} {'PY_CLEV':>10s} {'Δ':>6s}  "
              f"{'Match':>5s}")
        print("-" * 82)

        matches = 0
        rate_matches = 0
        total = 0
        for i in range(min(len(snaps), len(py_snapshots))):
            if i > max_ticks:
                break
            mame_dram = snaps[i].get("dram", snaps[i].get("words", []))
            py_d = py_snapshots[i]
            tick = snaps[i]["tick"]

            if len(mame_dram) <= max(clev_slot, rate_slot):
                continue

            m_rate = mame_dram[rate_slot]
            p_rate = py_d[rate_slot]
            m_clev = mame_dram[clev_slot]
            p_clev = py_d[clev_slot]

            rate_diff = _signed19(p_rate) - _signed19(m_rate)
            clev_diff = _signed19(p_clev) - _signed19(m_clev)
            rate_ok = m_rate == p_rate
            clev_ok = m_clev == p_clev
            total += 1
            if rate_ok and clev_ok:
                matches += 1
                mark = "OK"
            elif rate_ok or clev_ok:
                mark = "~"
            else:
                mark = "MISS"
            if rate_ok:
                rate_matches += 1

            print(f"{tick:5d}  "
                  f"0x{m_rate:05X} 0x{p_rate:05X} {rate_diff:+6d}  "
                  f"0x{m_clev:05X} 0x{p_clev:05X} {clev_diff:+6d}  "
                  f"{mark:>5s}")

        pct = 100*matches//max(total,1)
        rpct = 100*rate_matches//max(total,1)
        print(f"\n  Match: {matches}/{total} ticks ({pct}%)  "
              f"RATE-only: {rate_matches}/{total} ({rpct}%)")
        print()


# =============================================================================
# List Programs
# =============================================================================

def list_programs():
    """List available programs from ROM table."""
    _rom, prog_map = _load_program_table()

    print(f"ROM program table at 0x{PTR_TABLE_ADDR:04X}: "
          f"{len(prog_map)} valid entries (of {NUM_PROGRAMS})")
    print(f"Direct programs (MIDI 0-{DIRECT_PROGRAM_COUNT - 1}): "
          f"{sum(1 for k in prog_map if k < DIRECT_PROGRAM_COUNT)}")
    print()

    for idx in sorted(prog_map.keys()):
        prog = prog_map[idx]
        n_handlers = len(prog.dram_handlers)
        slots = prog.flags & 0x0F
        addr = prog.rom_addr or 0
        marker = " " if idx < DIRECT_PROGRAM_COUNT else "+"
        print(f" {marker}[{idx:3d}] {prog.name:12s}  addr=0x{addr:04X}  "
              f"slots={slots}  handlers={n_handlers}")


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Compare D-RAM init: sam_control.py vs MAME firmware"
    )
    parser.add_argument("-p", "--program", type=int,
                        help="MIDI program number")
    parser.add_argument("-n", "--note", type=int, default=60,
                        help="MIDI note (default: 60)")
    parser.add_argument("-v", "--velocity", type=int, default=100,
                        help="MIDI velocity (default: 100)")
    parser.add_argument("--batch", action="store_true",
                        help="Run batch comparison across programs 0-126")
    parser.add_argument("--batch-range", type=str, default=None,
                        help="Batch range, e.g. '67-80'")
    parser.add_argument("--python-only", action="store_true",
                        help="Skip MAME, show Python values only")
    parser.add_argument("--no-cache", action="store_true",
                        help="Force MAME re-run (ignore cache)")
    parser.add_argument("--updates", action="store_true",
                        help="Show D-RAM update timeline (slope convergence)")
    parser.add_argument("--sim", action="store_true",
                        help="Compare Python simulation vs MAME tick-by-tick")
    parser.add_argument("--max-ticks", type=int, default=50,
                        help="Max ticks to show in --updates/--sim (default: 50)")
    parser.add_argument("--list", action="store_true",
                        help="List available programs")

    args = parser.parse_args()

    if args.list:
        list_programs()
    elif args.sim and args.program is not None:
        sim_compare(args.program, args.note, args.velocity,
                    max_ticks=args.max_ticks, no_cache=args.no_cache)
    elif args.updates and args.program is not None:
        show_updates(args.program, args.note, args.velocity,
                     max_ticks=args.max_ticks, no_cache=args.no_cache)
    elif args.batch:
        prog_range = None
        if args.batch_range:
            parts = args.batch_range.split("-")
            prog_range = (int(parts[0]), int(parts[1]) + 1)
        run_batch(args.note, args.velocity,
                  python_only=args.python_only, no_cache=args.no_cache,
                  program_range=prog_range)
    elif args.program is not None:
        compare_single(args.program, args.note, args.velocity,
                       python_only=args.python_only, no_cache=args.no_cache)
    else:
        parser.print_help()
        print("\nExamples:")
        print("  python3 sam8905/compare_dram.py --list")
        print("  python3 sam8905/compare_dram.py -p 67")
        print("  python3 sam8905/compare_dram.py -p 67 --python-only")
        print("  python3 sam8905/compare_dram.py --batch --python-only")
        print("  python3 sam8905/compare_dram.py --batch")
        print("  python3 sam8905/compare_dram.py --batch --batch-range 67-80")


if __name__ == "__main__":
    main()
