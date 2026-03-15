#!/usr/bin/env python3
"""
SAM8905 Control Layer

Python implementation of the SAM8905 control layer that interprets sound
program data, manages voice state, handles envelope/modulation processing,
and drives sam_interpreter.py to generate audio waveforms.

This is developed alongside the sam_firmware C port, using the MS4 ROM
(analyzed via Ghidra at port 8195) as the source of truth.

DIFFERENCES FROM C PORT:
- Python uses native 32-bit integers, so we don't need the explicit 8×8
  multiply chains from sam_math.h
- No explicit memory layout (intmem/extmem) - we use Python dataclasses
- Envelope/LFO processing is simplified without 8051 bank switching concerns
- No interrupts - we just call update() at the appropriate rate

See: WIP_sam_control.md for design documentation
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple
import numpy as np

from ..core.interpreter import SAM8905Interpreter, MASK19
from ..program.parser import parse_program, XferWrapHandler
from ..program.compiler import CompiledProgram, Modulator, Envelope
from ..program.dram_stream import (
    PitchHandler, AmplitudeHandler, XferHandler, SlotNopHandler, OutputHandler
)

# =============================================================================
# Constants (from MS4 firmware analysis)
# =============================================================================

# Sine table (64 entries, signed) - extracted from MS4 ROM CODE:9833
# See sam_firmware/sam_lfo.c for reference
SINE_TABLE = [
    # 0x00-0x0F: Rising positive half
    0x00, 0x0C, 0x19, 0x25, 0x31, 0x3C, 0x47, 0x51,
    0x5A, 0x62, 0x6A, 0x70, 0x75, 0x7A, 0x7D, 0x7E,
    # 0x10-0x1F: Falling positive half
    0x7F, 0x7E, 0x7D, 0x7A, 0x75, 0x70, 0x6A, 0x62,
    0x5A, 0x51, 0x47, 0x3C, 0x31, 0x25, 0x19, 0x0C,
    # 0x20-0x2F: Falling negative half (two's complement)
    0x00, 0xF4, 0xE7, 0xDB, 0xCF, 0xC4, 0xB9, 0xAF,
    0xA6, 0x9E, 0x96, 0x90, 0x8B, 0x86, 0x83, 0x82,
    # 0x30-0x3F: Rising negative half
    0x81, 0x82, 0x83, 0x86, 0x8B, 0x90, 0x96, 0x9E,
    0xA6, 0xAF, 0xB9, 0xC4, 0xCF, 0xDB, 0xE7, 0xF4
]

# Convert to signed (values 0x80-0xFF are negative)
SINE_TABLE_SIGNED = [x if x < 128 else x - 256 for x in SINE_TABLE]

# Velocity curves (indexed by velocity_curve_ptr at INTMEM:4B)
# These are CODE tables that map velocity 0-127 to scaled values
# For now, we use a simple linear curve
# TODO: Extract actual curves from MS4 ROM

# LFO waveform types (from periodic_voice_update CODE:9BA7)
LFO_WAVE_SINE = 0       # Sine (and 5, 6, 7)
LFO_WAVE_RAMP_UP = 1    # Ramp up (sawtooth)
LFO_WAVE_RAMP_DOWN = 2  # Ramp down (inverted sawtooth)
LFO_WAVE_SQUARE = 3     # Square
LFO_WAVE_NOISE = 4      # Noise (LFSR)

# Modulation type byte meanings (from ModState offset 0)
MOD_TYPE_PITCH = 0x08       # Pitch modulation
MOD_TYPE_AMPLITUDE = 0x10   # Amplitude modulation
MOD_TYPE_SKIP = 0x38        # Skip processing (common for unused slots)
MOD_TYPE_PORTAMENTO = 0x80  # Bit flag: portamento enabled

# Envelope action codes (from segment byte[1] bits 2:0)
ENV_ACTION_ADVANCE = 0      # Advance to next segment
ENV_ACTION_SUSTAIN = 2      # Sustain (hold until key-off)
ENV_ACTION_STOP = 3         # Stop (envelope complete)
ENV_ACTION_LOOP = 4         # Loop back to start

# LFO control bits (from ctrl byte)
LFO_CTRL_ENV_MODE = 0x80    # bit7: envelope mode (rate countdown)
LFO_CTRL_SIGN = 0x40        # bit6: sign/invert flag
LFO_CTRL_ENABLE = 0xC0      # bits 7:6 combined for enable check

# Modulation routing (from slot[4] byte - ctrl_flags in ModState)
MOD_ROUTE_PORTAMENTO = 0x80 # bit7: portamento active
MOD_ROUTE_SOURCE_MASK = 0x18  # bits 4:3: modulation source
MOD_ROUTE_LFO_ONLY = 0x08   # 01: LFO only
MOD_ROUTE_EG_ONLY = 0x10    # 10: EG only
MOD_ROUTE_LFO_EG = 0x18     # 11: LFO + EG
MOD_ROUTE_LFO_BLOCK = 0x07  # bits 2:0: which LFO block (0-6)

# Update rate (approximate, from Timer 1 at ~90Hz)
UPDATE_RATE_HZ = 90
SAMPLE_RATE = 44100
SAMPLES_PER_UPDATE = SAMPLE_RATE // UPDATE_RATE_HZ  # ~490

# =============================================================================
# Data Structures (mirrors XRAM voice page layout from sam_types.h)
# =============================================================================

@dataclass
class LFOBlock:
    """
    LFO/Envelope state block (16 bytes in firmware XRAM).

    Firmware layout (voice_page_t.env_lfo_state, 7 blocks × 16 bytes):
      [0-1]   env_ptr: Envelope segment table pointer (CODE space)
      [2]     ctrl: Control flags (bit7=env_mode, bit6=sign, bits2:0=waveform)
      [3]     (reserved)
      [4]     attack_param: Attack/sustain time parameter
      [5]     depth_param: LFO depth / phase rate multiplier
      [6]     level: Current envelope level (0-127)
      [7]     output: LFO output value (signed)
      [8-9]   env_accum: Envelope accumulator (16-bit) for rate interpolation
      [10-11] phase: 16-bit phase accumulator (also rate countdown in env mode)
      [12]    env_ctrl: Envelope control (bit7=envelope active)
      [13-15] env_segment: Current envelope segment (target, rate|action, reserved)
    """
    env_ptr: int = 0            # [0-1] Envelope segment table pointer
    ctrl: int = 0               # [2] Control flags
    attack_param: int = 0       # [4] Attack parameter
    depth_param: int = 0        # [5] LFO depth (phase rate = depth << 5)
    level: int = 127            # [6] Current envelope level (0-127), start at max
    output: int = 0             # [7] LFO output (signed -128..127)
    env_accum: int = 0          # [8-9] Envelope rate accumulator (16-bit)
                                #       high byte & 0x7F = level, low byte = fractional
    phase: int = 0              # [10-11] Phase accumulator / rate countdown
    env_ctrl: int = 0           # [12] Envelope control (bit7=active)
    # Envelope segment: [target, rate_action, rate_hi]
    env_target: int = 127       # [13] Segment target level
    env_rate_action: int = 0    # [14] bits 7:3=rate, bits 2:0=action (also rate_lo for multiply)
    env_rate_hi: int = 0        # [15] Rate high byte (third ROM segment byte)
    env_segment_ptr: int = 0    # Current segment index (for advancement)


@dataclass
class ModState:
    """
    D-RAM slot modulation state (8 bytes in firmware XRAM).

    Firmware layout (voice_page_t.modulation_state, 16 bytes per slot):
      [0]     dispatch: handler type byte (0x08=pitch, 0x10=amp, 0x18=xfer, 0x38=skip)
              periodic_voice_update dispatch key: slot_base[0] & 0x38
      [1]     For pitch: (unused)
              For amplitude: base_level/mix_byte (bits 5:3=mixL, 2:0=mixR)
                  — written by handler init, modified by dram_config_apply_mix_lr (CC#10 pan)
                  — preserved by dram_slot_amplitude_update: D-RAM low byte = (slot[1] & 0x3F) | amp
              For xfer: mix_byte (when mix_enable) — written but never read by periodic update
      [2]     amplitude (computed with velocity/keyboard scaling)
      [3]     env_ctrl (bit7=env_enable, bit6=no_vel_scale, bit4=special, bit0=mod_enable)
      [4]     mod_route: bits4:0 stored to slot[4] (& 0x7F)
              Pitch: bit4=lfo_enable, bit3=eg_enable (INDEPENDENT flags)
              Amplitude: bit4=eg_mode, bit3=mod_type (mode selector)
              Both: bits2:0=mod_nb (modulator number 0-7)
      [5]     (unused in read path)
      [6]     sustain level
      [7]     initial amplitude (stored when copy_level or env_enable)

    Extended state (at higher offsets):
      [8-9]   envelope phase/level
      [9-11]  current_pitch: Current pitch for portamento interpolation
      [14-15] last_mod: Last modulation value (for change detection)

    Handler types in periodic_voice_update (Part 2):
      0x38: SKIP (no processing)
      0x10: dram_slot_amplitude_update() — envelope modulated amplitude
      0x08: pitch/portamento path → modulation_write_dram()
      0x18: enters pitch path but exits immediately (slot[4]=0 → no mod source)

    ctrl_flags modulation routing (stored in slot[4], mapped to ctrl_flags):
      bit 7: portamento active (overrides pitch modulation)
      bits 4:3 (MOD_SOURCE): 00=none, 01=LFO, 10=EG, 11=LFO+EG
      bits 2:0 (LFO_BLOCK): which LFO block (0-6) to read
    """
    mod_type: int = MOD_TYPE_SKIP   # Modulation type (slot_base[0] & 0x38)
    dram_addr: int = 0              # D-RAM word address
    base_value: int = 0             # Base pitch/amplitude (19-bit)
    mix_byte: int = 0               # Amplitude: base_level from slot_base[1] (bits 5:0 = mix L/R)
                                    # dram_slot_amplitude_update preserves these as D-RAM low 6 bits
    port_rate: int = 0              # Portamento rate
    port_depth: int = 0             # Portamento depth remaining
    ctrl_flags: int = 0             # Control flags (mod routing, from slot_base[4])
    bend_range: int = 2             # Pitch bend range in semitones (standard MIDI default ±2).
                                    # FIXME: investigate firmware pitch bend sensitivity source.
    current_value: int = 0          # Current value (for portamento)
    last_mod: int = 0               # Last modulation value
    bend_enable: bool = False       # ctrl byte bit7 (ctrl_bend): enables pitch bend.
                                    # periodic_voice_update (CODE:9F88) reads pre-scaled
                                    # pitch bend from XRAM[0x1194+chan*2] and adds to pitch.
    global_lfo_enable: bool = False # ctrl byte bit6 (samSOUND "Modul. Wheel"):
                                    # Enables mod wheel (CC#1) → global LFO depth → pitch.
                                    # Firmware chain: global_mod_lfo_update() produces mod_lfo_output,
                                    # cc_mod_wheel (CODE:c2ca) writes CC#1 to XRAM[0x1184+chan*2]
                                    # as per-channel sensitivity. periodic_voice_update computes
                                    # i41/i42 = ROL(|mod_lfo_output|) × sensitivity, adds to pitch.
                                    # So: mod wheel sets depth, global LFO provides oscillation.
    is_slope_mode: bool = False     # dispatch bit2: amp_slope_mode (<DA>/<DA_O> in samSOUND)
                                    # D-RAM[addr]=RATE, D-RAM[addr-1]=CLEV (convergence pair)
    mod_depth_byte: int = 0         # Modulation state slot[6]: sustain/mod depth byte.
                                    # dram_slot_apply_mod_depth (CODE:a2e3) checks this:
                                    #   == 0 → skip modulation, force_rate stays False
                                    #   != 0 → apply mod depth, set force_rate=True
                                    # force_rate bypasses the overshoot check in slope path.

    def get_lfo_block_index(self) -> int:
        """Get which LFO block to read (bits 2:0 of ctrl_flags)."""
        return self.ctrl_flags & MOD_ROUTE_LFO_BLOCK

    def get_mod_source(self) -> int:
        """Get modulation source (bits 4:3 of ctrl_flags)."""
        return self.ctrl_flags & MOD_ROUTE_SOURCE_MASK

    def is_portamento(self) -> bool:
        """Check if portamento is active."""
        return bool(self.ctrl_flags & MOD_ROUTE_PORTAMENTO)


@dataclass
class VoiceState:
    """
    Per-voice state (256 bytes in firmware XRAM page).

    This combines data from multiple firmware regions:
    - env_lfo_state (0x00-0x6F): 7 LFO/envelope blocks
    - dram_slot_flags (0x70-0x7F): D-RAM slot initialization flags
    - modulation_state (0x80-0xF7): Per-slot modulation state
    - Voice metadata (0xF8-0xFF)
    """
    # LFO/Envelope blocks (7 blocks, though not all may be used)
    lfo_blocks: List[LFOBlock] = field(default_factory=lambda: [LFOBlock() for _ in range(7)])

    # D-RAM slot mapping (which D-RAM slots this voice uses)
    dram_slots: List[int] = field(default_factory=list)

    # Per-slot modulation state
    mod_state: List[ModState] = field(default_factory=list)

    # Voice metadata
    note: int = 0                   # MIDI note number
    velocity: int = 0               # Note velocity
    channel: int = 0                # MIDI channel
    status: int = 0                 # Voice status flags
    slot_count: int = 0             # Number of D-RAM slots
    page_num: int = 0               # XRAM page number (firmware tracking)

    # Linked list (not used in Python impl, but documented)
    next_voice: int = 0xFF          # Next voice in list (0xFF = end)

    # Release state
    releasing: bool = False         # True when in release phase


# =============================================================================
# Math Utilities
# =============================================================================

def signed_byte(val: int) -> int:
    """Convert unsigned byte to signed (-128..127)."""
    val = val & 0xFF
    return val if val < 128 else val - 256


def unsigned_byte(val: int) -> int:
    """Convert signed to unsigned byte (0..255)."""
    return val & 0xFF


def clamp(val: int, min_val: int, max_val: int) -> int:
    """Clamp value to range."""
    return max(min_val, min(max_val, val))



def mul_8x16_hi(a: int, b: int) -> int:
    """
    Unsigned 8×16 multiply, return high 16 bits (>>8).

    Matches mul_u8_u16_hi from sam_math.h.
    In Python we can just do native multiplication.
    """
    a = a & 0xFF
    b = b & 0xFFFF
    product = a * b
    # Round bit from product[7]
    round_bit = (product >> 7) & 1
    return ((product >> 8) + round_bit) & 0xFFFF


def mul_16x24_hi(mod: int, base: int) -> int:
    """
    16×24 bit multiply returning high 24 bits (>>16).

    This matches the pitch modulation multiply at CODE:9FCD.
    In Python we use native multiplication since we have 64-bit ints.

    Note: The C firmware uses an exact sequence of 8×8 multiplies with
    specific carry propagation. For exact bit-compatibility, we'd need
    to replicate that. For now, we use native math which should be
    equivalent for the value ranges used.
    """
    mod = mod & 0xFFFF
    base = base & 0x7FFFF  # 19-bit
    product = mod * base
    result = product >> 16
    return result & 0x7FFFF  # Mask to 19 bits


# =============================================================================
# Noise LFSR
# =============================================================================

class NoiseLFSR:
    """
    Noise LFSR generator.

    Formula from MS4 firmware: x = x * 3 + 0x43
    This produces a pseudo-random sequence with period 256.
    """

    def __init__(self, seed: int = 0x43):
        self.state = seed & 0xFF

    def next(self) -> int:
        """Advance LFSR and return new state."""
        self.state = (self.state * 3 + 0x43) & 0xFF
        return self.state

    def get_signed(self) -> int:
        """Get current state as signed value (-128..127)."""
        return signed_byte(self.state)


# =============================================================================
# Pitch Table
# =============================================================================

class PitchTable:
    """
    MIDI note to SAM8905 pitch conversion.

    The firmware stores a 128-entry pitch table at XRAM:1000-117F (3 bytes
    per entry: lo, mid, hi). This maps MIDI notes 0-127 to 19-bit phase
    increments.

    For testing, we generate the table mathematically:
      pitch = base_freq * 2^((note - 69) / 12) / sample_rate * 2^19

    Where base_freq = 440 Hz (A4), sample_rate = 44100 Hz.

    Note: The actual firmware pitch table has specific rounding and may
    differ slightly. We can load the real table from ROM if needed.
    """

    def __init__(self, sample_rate: int = 44100):
        self.sample_rate = sample_rate
        self.table = self._generate_table()

    def _generate_table(self) -> List[int]:
        """Generate pitch table for all 128 MIDI notes."""
        table = []
        for note in range(128):
            freq = 440.0 * (2.0 ** ((note - 69) / 12.0))
            # SAM8905 phase increment: cycles per sample * 2^19
            phase_inc = int(freq / self.sample_rate * (1 << 19))
            table.append(phase_inc & MASK19)
        return table

    def get_pitch(self, note: int) -> int:
        """
        Get pitch for MIDI note.

        Bytes 5-6 of PitchHandler are eg_mod_depth/lfo_mod_depth (modulation depths),
        NOT pitch offsets. The initial D-RAM pitch is computed only from ROM tables
        + detune (byte[1]) + note_offset (byte[2]) in compute_dram_from_handlers().

        Args:
            note: MIDI note number (0-127)

        Returns:
            19-bit phase increment
        """
        note = clamp(note, 0, 127)
        return self.table[note]


# Global pitch table instance
_pitch_table = None


def get_pitch_table() -> PitchTable:
    """Get shared pitch table instance."""
    global _pitch_table
    if _pitch_table is None:
        _pitch_table = PitchTable()
    return _pitch_table


# =============================================================================
# D-RAM Initialization from Handler Objects
# =============================================================================


def midi_note_to_dphi(note: int) -> int:
    """Convert MIDI note number to 12-bit phase increment (44.1kHz).

    The SAM8905 phase register is 12-bit. At 44.1kHz sample rate,
    the phase increment for a given frequency is:
        dphi = round(4096 * freq / 44100)

    Returns:
        12-bit phase increment (0-4095), clamped.
    """
    freq = 440.0 * (2.0 ** ((note - 69) / 12.0))
    dphi = round(4096 * freq / 44100)
    return max(0, min(0xFFF, dphi))


# ROM pitch table offsets (base frequencies, 128 entries each)
_ROM_PITCH_TABLE_LO = 0x92B1   # CODE:92B1 - low byte of 19-bit pitch
_ROM_PITCH_TABLE_MID = 0x9331  # CODE:9331 - mid byte
_ROM_PITCH_TABLE_HI = 0x93B1   # CODE:93B1 - high byte (bits 2:0)

# Velocity curve table from CODE:a7b3 (128 entries).
# Raw MIDI velocity is looked up through this table before use in
# voice_trigger_note (CODE:a834). This is a fixed firmware table.
_VELOCITY_CURVE = bytes([
    0x00, 0x01, 0x02, 0x04, 0x06, 0x06, 0x06, 0x06,
    0x07, 0x07, 0x07, 0x07, 0x08, 0x08, 0x08, 0x08,
    0x09, 0x09, 0x09, 0x09, 0x0A, 0x0A, 0x0B, 0x0B,
    0x0C, 0x0C, 0x0D, 0x0D, 0x0E, 0x0E, 0x0F, 0x0F,
    0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17,
    0x18, 0x19, 0x1A, 0x1C, 0x1E, 0x1F, 0x20, 0x22,
    0x24, 0x25, 0x26, 0x28, 0x2A, 0x2B, 0x2C, 0x2E,
    0x30, 0x31, 0x33, 0x35, 0x37, 0x39, 0x3A, 0x3B,
    0x3C, 0x3D, 0x3E, 0x3F, 0x40, 0x42, 0x44, 0x46,
    0x48, 0x4A, 0x4C, 0x4E, 0x50, 0x52, 0x54, 0x56,
    0x58, 0x5B, 0x5E, 0x61, 0x64, 0x67, 0x6A, 0x6D,
    0x70, 0x71, 0x72, 0x73, 0x74, 0x75, 0x76, 0x77,
    0x78, 0x79, 0x7A, 0x7B, 0x7C, 0x7C, 0x7D, 0x7D,
    0x7E, 0x7E, 0x7E, 0x7E, 0x7F, 0x7F, 0x7F, 0x7F,
    0x7F, 0x7F, 0x7F, 0x7F, 0x7F, 0x7F, 0x7F, 0x7F,
    0x7F, 0x7F, 0x7F, 0x7F, 0x7F, 0x7F, 0x7F, 0x7F,
])

# sam_dram_write_idle pattern (CODE:b1da): written to D-RAM when
# amp_slope_mode=1 AND no_vel_scale=1. Not zero — specific idle value.
_DRAM_IDLE_PATTERN = (0x07 << 16) | (0xEA << 8) | 0x43  # 0x7EA43


def _rol8(x: int) -> int:
    """8051 RL A instruction: rotate left without carry."""
    return ((x << 1) | (x >> 7)) & 0xFF


# ROM builtin keyboard scaling table base address (CODE:9431).
# 4 tables × 48 bytes each, covering MIDI notes 12-107 (2 semitones per entry).
_ROM_KBD_SCALING_BASE = 0x9431


def _kbd_scaling_lookup(curve_num: int, midi_note: int,
                        kbd_tables: List[bytes],
                        rom: Optional[bytes] = None) -> int:
    """Keyboard scaling table lookup (firmware CODE:b3c5).

    Returns a single byte from the appropriate curve table at the index
    corresponding to the given MIDI note. The byte is treated as a signed
    value by the caller (signed_multiply_chain).

    Args:
        curve_num: Curve number (0-7). If < len(kbd_tables), uses program's
            custom table. Otherwise uses ROM builtin at CODE:9431.
        midi_note: MIDI note number (0-127)
        kbd_tables: Program's custom keyboard scaling tables (list of 48-byte)
        rom: ROM data for builtin table fallback

    Returns:
        Byte value from the curve table (unsigned 0-255, caller interprets
        as signed for signed_multiply_chain).
    """
    # Index into 48-entry table: (note - 12) / 2, clamped to 0-47
    if midi_note < 12:
        idx = 0
    else:
        idx = (midi_note - 12) >> 1
        if idx > 47:
            idx = 47

    if curve_num < len(kbd_tables):
        # Program's custom table
        return kbd_tables[curve_num][idx]
    elif rom is not None:
        # ROM builtin table: 4 tables at CODE:9431, 48 bytes each
        addr = _ROM_KBD_SCALING_BASE + curve_num * 48 + idx
        if addr < len(rom):
            return rom[addr]
    return 0


def _signed_multiply_chain(a: int, b: int, r2: int) -> int:
    """Firmware signed_multiply_chain (CODE:aa52) — two-stage signed multiply.

    Called from amplitude init handler (dram_config_handler_10_amp) when
    kbd_amount != 0. Applies keyboard scaling to the amplitude byte.

    Register inputs (from amplitude handler call site CODE:b0d3-b0da):
        A (param a)  = kbd_scaling_value (from kbd_scaling_lookup)
        B (param b)  = kbd_amount (handler byte[8])
        R2 (param r2) = amplitude after velocity sensitivity

    Two-stage formula:
        Stage 1: s1 = signed((ROL(|b|)|1) * |a| >> 8) * sign(a*b)
        Stage 2: s2 = signed((ROL(|r2|)|1) * |s1| >> 8) * sign(s1*r2)
        Result:  saturate(s2 + r2, -127, +127)

    Returns:
        Modified amplitude as unsigned byte (0-255).
    """
    # Interpret as signed bytes
    a_s = a - 256 if a >= 128 else a
    b_s = b - 256 if b >= 128 else b
    r2_s = r2 - 256 if r2 >= 128 else r2

    # Stage 1: (ROL(|b|)|1) * |a| >> 8, signed
    sign1 = (a_s < 0) != (b_s < 0)  # XOR of signs
    abs_a = abs(a_s) & 0xFF
    abs_b = abs(b_s) & 0xFF
    s1 = ((_rol8(abs_b) | 1) * abs_a) >> 8
    if sign1:
        s1 = (-s1) & 0xFF
    s1_s = s1 - 256 if s1 >= 128 else s1

    # Stage 2: (ROL(|r2|)|1) * |s1| >> 8, signed
    sign2 = (s1_s < 0) != (r2_s < 0)
    abs_s1 = abs(s1_s) & 0xFF
    abs_r2 = abs(r2_s) & 0xFF
    s2 = ((_rol8(abs_r2) | 1) * abs_s1) >> 8
    if sign2:
        s2 = (-s2) & 0xFF
    s2_s = s2 - 256 if s2 >= 128 else s2

    # Final: saturating add s2 + r2
    result = s2_s + r2_s
    if result > 127:
        result = 127
    elif result < -127:
        result = -127

    return result & 0xFF


def rom_pitch_19(rom: bytes, note: int) -> int:
    """Look up 19-bit pitch value from ROM base frequency tables.

    The firmware's pitch_table_init (CODE:9b16) copies these ROM tables
    to EXTMEM 0x1000/0x1080/0x1100 at boot (with optional transpose).
    The pitch handler (dram_config_handler_08) uses these 19-bit values
    for D-RAM init, giving full precision vs the 12-bit dphi approximation.

    Args:
        rom: MS4 firmware ROM data
        note: MIDI note number (0-127), clamped

    Returns:
        19-bit pitch value matching firmware behavior
    """
    note = max(0, min(127, note))
    lo = rom[_ROM_PITCH_TABLE_LO + note]
    mid = rom[_ROM_PITCH_TABLE_MID + note]
    hi = rom[_ROM_PITCH_TABLE_HI + note] & 0x07
    return (hi << 16) | (mid << 8) | lo


def compute_dram_from_handlers(handlers: List, aram_words: List[int],
                               midi_note: int = 60,
                               velocity: int = 100,
                               rom: Optional[bytes] = None,
                               channel_volume: int = 0x7F,
                               kbd_tables: Optional[List[bytes]] = None) -> List[int]:
    """Compute 16 initial D-RAM words from handler objects.

    Matches the firmware's voice_note_init_dram (CODE:A89B) +
    dram_config_handler_10_amp (CODE:B030) amplitude computation.

    The firmware applies these steps to amplitude:
    1. Velocity curve lookup (CODE:a7b3 table)
    2. Velocity sensitivity: ROL-based attenuation (byte[7])
    3. Keyboard scaling: kbd_scaling_lookup + signed_multiply_chain (byte[8])
    4. Channel volume scaling: ROL(scale) * val >> 8 (when applicable)
    5. 8-bit to 19-bit expansion: val << 11

    Args:
        handlers: List of handler objects from CompiledProgram.dram_handlers
        aram_words: A-RAM instruction words (for mix slot detection)
        midi_note: MIDI note number (0-127)
        velocity: MIDI velocity (1-127)
        rom: Optional ROM data for 19-bit pitch table lookup.
             When provided, uses firmware pitch tables for exact precision.
             When None, falls back to 12-bit dphi << 7 approximation.
        channel_volume: Channel volume CC#7 (0-127). Default 0x7F matches
             firmware init_channel_defaults template (CODE:DB9B).
        kbd_tables: Optional list of 48-byte keyboard scaling tables from
             program's KbdScaling. If curve_num >= len(tables), falls back
             to ROM builtin tables at CODE:9431.

    Returns:
        List of 16 D-RAM words (19-bit)
    """
    dram_words = [0] * 16

    # Firmware velocity curve lookup (voice_trigger_note CODE:a856)
    curved_vel = _VELOCITY_CURVE[min(velocity, 127)]

    for handler in handlers:
        if isinstance(handler, OutputHandler):
            # Firmware (voice_note_init_dram) always sets bit 8 of D[15]
            # in addition to the handler's own byte data.
            dram_words[15] = (handler.flags
                              | ((handler.unknown2 | 0x01) << 8)
                              | ((handler.unknown3 & 0x07) << 16))
            continue

        slot = getattr(handler, 'slot', None)
        if slot is None or slot >= 16:
            continue

        if isinstance(handler, PitchHandler):
            offset = handler.note_offset
            if offset > 127:
                offset = offset - 256
            effective_note = midi_note + offset
            if rom is not None:
                dram_words[slot] = rom_pitch_19(rom, effective_note)
            else:
                dphi = midi_note_to_dphi(effective_note)
                dram_words[slot] = dphi << 7

            # Detune: byte[1] applies a fractional pitch offset proportional
            # to the base pitch. signed_multiply_chain (CODE:aa52) is a
            # two-stage function; when bytes 8-9 are 0, byte[1] passes through
            # as the pitch offset. The firmware then multiplies it by
            # (base_pitch >> 3) and takes the high byte with RLC rounding:
            #   offset = round(detune * (base >> 3) / 256)
            # ±128 ≈ ±1 semitone.
            detune = handler.pitch_detune
            if detune > 127:
                detune = detune - 256  # sign-extend to signed
            if detune != 0:
                base = dram_words[slot]
                shifted = base >> 3
                product = abs(detune) * shifted
                # RLC rounding: bit 7 of low byte carries into high byte
                pitch_offset = (product >> 8) + ((product >> 7) & 1)
                if detune < 0:
                    dram_words[slot] = (base - pitch_offset) & 0x7FFFF
                else:
                    dram_words[slot] = (base + pitch_offset) & 0x7FFFF

        elif isinstance(handler, AmplitudeHandler):
            amp = handler.amplitude
            if amp == 0:
                # Firmware NOP path: amplitude=0 skips main calculation.
                # But if output_sel (bit0), firmware still writes base_level
                # to D-RAM via sam_write_dram(base_level, 0, 0, addr).
                if handler.output_sel:
                    dram_words[slot] = handler.base_level & 0xFF
                continue

            vel_sens = handler.velocity_sens
            mix_bits = handler.base_level & 0x3F

            # Step 1: Velocity sensitivity (CODE:b0a7)
            # val = amp - ROL(amp) * ((127-curved_vel) * ROL(vel_sens) >> 8) >> 8
            val = amp
            if vel_sens != 0:
                if curved_vel == 0:
                    if not handler.copy_level:
                        # NOP/skip path for zero velocity without copy_level
                        continue
                    vel_for_calc = 6  # firmware substitutes minimum audible
                else:
                    vel_for_calc = curved_vel
                factor_1 = ((127 - vel_for_calc) * _rol8(vel_sens)) >> 8
                attenuation = (_rol8(amp) * factor_1) >> 8
                val = (amp + ((~attenuation + 1) & 0xFF)) & 0xFF  # amp - attenuation

            # Step 2: Keyboard scaling (CODE:b0c9)
            # If byte[8] (kbd_amount) != 0, apply note-dependent scaling.
            # kbd_scaling_lookup reads curve table, signed_multiply_chain
            # applies depth, modifying val in-place.
            if handler.mod_amount != 0:
                tables = kbd_tables if kbd_tables is not None else []
                kbd_val = _kbd_scaling_lookup(handler.kbd_curve, midi_note,
                                             tables, rom)
                val = _signed_multiply_chain(kbd_val, handler.mod_amount, val)

            # Step 3: Channel volume scaling (CODE:b0e5)
            # Applied when (copy_level OR env_enable) AND NOT no_vel_scale
            if (handler.copy_level or handler.env_enable) and not handler.no_vel_scale:
                val = (_rol8(channel_volume) * val) >> 8

            # Firmware modulation skip (CODE:b0f3-b112):
            # When mod_type=1 AND mod_enable=0 AND !special_mode, the handler
            # only sets up the modulation slot index but does NOT write D-RAM.
            # The periodic modulation update system handles amplitude from the
            # first tick instead.
            if (not handler.special_mode and handler.mod_type
                    and not handler.mod_enable):
                continue

            # Step 4: Convert 8-bit val to 19-bit D-RAM value
            # Firmware: val_1 = (val<<4)>>1 | (val>>4)<<7, val_0 = val>>5
            # This is equivalent to val << 11
            amp_19 = val << 11

            if handler.phase_inv:
                # Dispatch bit2: amp_slope_mode (<DA>/<DA_O> in samSOUND).
                if handler.no_vel_scale:
                    # sam_dram_write_idle (CODE:b1da): writes specific idle pattern
                    dram_words[slot] = _DRAM_IDLE_PATTERN
                else:
                    # Dual-write: D-RAM[addr]=0 (RATE), D-RAM[addr-1]=negated_amp (CLEV).
                    # CLEV low byte = 0 (latched from first write, no mix bits).
                    dram_words[slot] = 0  # RATE = 0
                    if slot > 0:
                        neg = ((~amp_19) + 1) & 0x7FFFF  # 19-bit two's complement
                        dram_words[slot - 1] = neg
            else:
                # Non-slope: single write with mix bits in low byte
                if handler.output_sel:
                    # Mix attenuation applied via dram_config_apply_mix_lr
                    # (channel pan). For now, use raw mix_bits.
                    pass
                dram_words[slot] = amp_19 | mix_bits

        elif isinstance(handler, XferHandler):
            dram_words[slot] = handler.dram.word

        elif isinstance(handler, XferWrapHandler):
            if handler.is_write_mode:
                dram_words[slot] = handler.dram.word

        elif isinstance(handler, SlotNopHandler):
            dram_words[slot] = 0

    return dram_words


# =============================================================================
# Program Loader
# =============================================================================

class ProgramLoader:
    """
    Load program data and configure SAM8905 D-RAM.

    Takes CompiledProgram objects (from program_parser.parse_program() or
    program_compiler) and initializes the SAM interpreter state.

    This handles the functionality of:
    - voice_note_init_dram (CODE:A89B)
    - dram_param_processor (CODE:AA9A)
    - dram_config_dispatch (CODE:AB4C)

    LIMITATIONS:
    - Static D-RAM init only (no dynamic modulation from periodic_voice_update).
    - Mix slot forcing is a test hack; the firmware handles mix during note-on.
    - For testing, use load_simple_sine() which uses a minimal sine algorithm.
    """

    def __init__(self, interpreter: SAM8905Interpreter, rom: Optional[bytes] = None):
        self.sam = interpreter
        self.pitch_table = get_pitch_table()
        self.rom = rom

    def load_simple_sine(self, slot: int = 0) -> VoiceState:
        """
        Load simple sine algorithm for testing.

        This bypasses the complex MS4 program format and uses a minimal
        6-instruction sine oscillator. Good for verifying the interpreter
        and control layer work correctly.

        D-RAM layout for simple sine:
        - D[0] = pitch increment (19-bit phase step per sample)
        - D[1] = amplitude + mix (bits 18:7=amp Q0.11, bits 5:3=mix_l, bits 2:0=mix_r)
        - D[2] = phase accumulator (starts at 0, updated by algorithm)

        Args:
            slot: D-RAM slot index (0-15)

        Returns:
            Initialized VoiceState
        """
        # Load simple sine algorithm
        self.sam.load_aram(ALGORITHM_SIMPLE_SINE, offset=slot * 32)

        # Initialize D-RAM
        dram_base = slot * 16
        self.sam.state.dram[dram_base + 0] = 0        # Pitch (set by setup_note)
        self.sam.state.dram[dram_base + 1] = 0        # Amp+mix (set by setup_note)
        self.sam.state.dram[dram_base + 2] = 0        # Phase accumulator
        self.sam.state.dram[dram_base + 15] = 0       # Param15: alg=0, not idle

        # Create voice state
        voice = VoiceState()
        voice.slot_count = 1
        voice.dram_slots = [slot]

        # Simple sine: pitch mod at D[0], amp at D[1]
        pitch_mod = ModState()
        pitch_mod.mod_type = MOD_TYPE_PITCH
        pitch_mod.dram_addr = 0
        voice.mod_state.append(pitch_mod)

        amp_mod = ModState()
        amp_mod.mod_type = MOD_TYPE_AMPLITUDE
        amp_mod.dram_addr = 1
        voice.mod_state.append(amp_mod)

        return voice

    def setup_simple_sine_note(self, voice: VoiceState, note: int, velocity: int):
        """
        Configure simple sine voice for note trigger.

        Args:
            voice: VoiceState from load_simple_sine()
            note: MIDI note (0-127)
            velocity: Note velocity (0-127)
        """
        voice.note = note
        voice.velocity = velocity

        slot = voice.dram_slots[0] if voice.dram_slots else 0
        dram_base = slot * 16

        # Calculate pitch
        pitch = self.pitch_table.get_pitch(note)
        self.sam.state.dram[dram_base + 0] = pitch
        voice.mod_state[0].base_value = pitch
        voice.mod_state[0].current_value = pitch

        # Set amplitude + mix in D[1]
        # Format: bits[18:7] = Y (Q0.11 amplitude), bits[5:3] = mix_l, bits[2:0] = mix_r
        # Scale velocity to Q0.11 amplitude
        amplitude_q011 = (velocity * 0x7FF) // 127  # 0-2047
        mix_l = 7  # Full volume
        mix_r = 7
        dram1 = (amplitude_q011 << 7) | (mix_l << 3) | mix_r
        self.sam.state.dram[dram_base + 1] = dram1

        voice.mod_state[1].base_value = amplitude_q011 << 7
        voice.mod_state[1].current_value = amplitude_q011 << 7

    def load_program(self, prog: CompiledProgram, slot: int = 0,
                      note: int = 60, velocity: int = 100) -> VoiceState:
        """
        Load a CompiledProgram into SAM interpreter and create voice state.

        This is equivalent to voice_note_init_dram() in the firmware.
        Uses handler objects from program_parser to compute initial D-RAM.

        Args:
            prog: CompiledProgram (from parse_program() or compiled)
            slot: D-RAM slot index (0-15)
            note: MIDI note number for pitch calculation
            velocity: MIDI velocity for amplitude scaling

        Returns:
            Initialized VoiceState
        """
        # 1. Load A-RAM algorithm at the offset specified by param15.
        # param15 bits 10:8 encode the algorithm index (0-7 for 44.1kHz mode).
        # The DSP uses this to find the instructions: pc_start = alg_idx * 32.
        # We must load A-RAM there, not at the voice slot offset.
        if prog.aram_words and len(prog.aram_words) >= 32:
            alg_idx = slot  # default: match voice slot
            for h in prog.dram_handlers:
                if isinstance(h, OutputHandler):
                    param15 = (h.flags
                               | ((h.unknown2 | 0x01) << 8)
                               | ((h.unknown3 & 0x07) << 16))
                    alg_idx = (param15 >> 8) & 0x7
                    break
            self.sam.load_aram(prog.aram_words[:32], offset=alg_idx * 32)

        # 2. Compute and write D-RAM from handlers
        kbd_tables = prog.kbd_scaling.tables if prog.kbd_scaling else None
        dram_words = compute_dram_from_handlers(
            prog.dram_handlers, prog.aram_words or [],
            note, velocity, rom=self.rom, kbd_tables=kbd_tables)
        dram_base = slot * 16
        for i, word in enumerate(dram_words):
            self.sam.state.dram[dram_base + i] = word

        # 3. Create voice state
        voice = VoiceState()
        voice.slot_count = prog.flags & 0x0F  # bits 3:0
        voice.dram_slots = [slot]
        voice.note = note
        voice.velocity = velocity

        # 4. Build modulation states from handlers
        voice.mod_state = self._build_mod_states(
            prog.dram_handlers, slot)

        # 5. Initialize LFO blocks from modulators
        self._init_lfo_from_modulators(voice, prog.modulators, prog.envelopes)

        # 6. Ensure param15 idle bit cleared
        self.sam.state.dram[dram_base + 15] &= ~0x800

        return voice

    def _build_mod_states(self, handlers: List, slot: int) -> List[ModState]:
        """
        Build ModState list from handler objects.

        Maps PitchHandler and AmplitudeHandler fields to ModState
        for use by ModulationProcessor.

        Base values are read from D-RAM (already computed by
        compute_dram_from_handlers with note_offset, pitch_detune,
        velocity curve, etc. applied).

        This corresponds to the per-slot modulation_state init in the
        firmware's dram_config_handler_08 (pitch) and _10 (amplitude).
        """
        mod_states = []

        for handler in handlers:
            if isinstance(handler, PitchHandler):
                mod = ModState()
                mod.mod_type = MOD_TYPE_PITCH
                mod.dram_addr = handler.slot

                # Read base pitch from D-RAM (already computed by
                # compute_dram_from_handlers with note_offset + pitch_detune)
                dram_addr = slot * 16 + handler.slot
                mod.base_value = self.sam.state.dram[dram_addr]
                mod.current_value = mod.base_value

                # Pitch bend: per-channel, pre-scaled value at XRAM[0x1194+chan*2].
                # pitch_bend_scale_apply (CODE:9AB0) scales MIDI bend by bend_range
                # from XRAM[0x11C8+chan] (set by cc_pitch_bend_range, default from
                # cc_rpn_pitch_bend_apply). ctrl_bend (byte[3] bit7) enables adding
                # this pre-scaled value to pitch in periodic_voice_update (CODE:9F88).
                mod.bend_range = 2  # Default ±2 semitones (standard MIDI)
                mod.bend_enable = handler.ctrl_bend

                # Mod wheel × global LFO → pitch (ctrl byte bit6)
                # When enabled, mod wheel CC#1 controls how much the global LFO
                # modulates pitch. See ModState.global_lfo_enable for firmware details.
                mod.global_lfo_enable = handler.ctrl_wheel

                # Portamento (ctrl byte bit5)
                if handler.ctrl_port:
                    mod.port_rate = handler.port_rate

                # Modulation routing: build ctrl_flags from byte[4] fields
                ctrl = 0
                if handler.ctrl_port:
                    ctrl |= MOD_ROUTE_PORTAMENTO
                if handler.ctrl_bend:
                    # Pitch uses INDEPENDENT enable flags (unlike amplitude's mod_type)
                    if handler.eg_enable:
                        ctrl |= MOD_ROUTE_EG_ONLY   # bit pattern 0x10
                    if handler.lfo_enable:
                        ctrl |= MOD_ROUTE_LFO_ONLY   # bit pattern 0x08
                    # Together: 0x18 = MOD_ROUTE_LFO_EG
                    ctrl |= (handler.mod_nb & 0x07)
                mod.ctrl_flags = ctrl

                mod_states.append(mod)

            elif isinstance(handler, AmplitudeHandler):
                mod = ModState()
                mod.mod_type = MOD_TYPE_AMPLITUDE
                mod.dram_addr = handler.slot

                # Base amplitude (19-bit): read from init D-RAM values.
                # compute_dram_from_handlers() writes D-RAM BEFORE this function,
                # using the firmware-matching ROL-based velocity curve formula.
                # This ensures base_value matches the init target exactly.
                dram_addr = slot * 16 + handler.slot
                if handler.phase_inv and handler.slot > 0:
                    # Slope mode: D-RAM[addr-1] = -target (CLEV), so target = -CLEV
                    clev = self.sam.state.dram[dram_addr - 1]
                    mod.base_value = ((-clev) & MASK19) if clev != 0 else 0
                elif not handler.phase_inv:
                    # Direct mode: D-RAM[addr] = amp_19 | mix_bits
                    mod.base_value = self.sam.state.dram[dram_addr] & ~0x3F
                else:
                    mod.base_value = 0
                mod.current_value = mod.base_value

                # base_level = mix byte stored at slot_base[1] in firmware
                # dram_slot_amplitude_update preserves bits 5:0 as D-RAM mix routing
                mod.mix_byte = handler.base_level

                # Slope mode: dispatch bit2 = amp_slope_mode
                # D-RAM[addr] = RATE, D-RAM[addr-1] = CLEV
                mod.is_slope_mode = handler.phase_inv

                # Mod depth byte: modulation_state[6] from handler init.
                # dram_slot_apply_mod_depth reads this to decide force_rate.
                mod.mod_depth_byte = handler.sustain

                # Modulation routing
                ctrl = 0
                if handler.mod_enable:
                    if handler.mod_type:
                        ctrl |= MOD_ROUTE_LFO_EG
                    else:
                        ctrl |= MOD_ROUTE_EG_ONLY
                    ctrl |= (handler.mod_nb & 0x07)
                mod.ctrl_flags = ctrl

                mod_states.append(mod)

            elif isinstance(handler, SlotNopHandler):
                mod = ModState()
                mod.mod_type = MOD_TYPE_SKIP
                mod.dram_addr = handler.slot
                mod_states.append(mod)

            # XferHandler: firmware allocates slot but periodic_voice_update
            # enters pitch path and exits immediately (slot[4]=0 → no mod source).
            # Its slot_base[1] mix byte is written but never read.
            # OutputHandler: writes param15 to D[15], no modulation at all.

        return mod_states

    def _init_lfo_from_modulators(self, voice: VoiceState,
                                   modulators: List[Modulator],
                                   envelopes: List[Envelope]):
        """
        Initialize LFO/envelope blocks from Modulator objects.

        Maps Modulator fields to LFOBlock state. For ROM programs,
        env_ptr points directly to ROM envelope tables. For compiled
        programs, envelope data is embedded in the binary.
        """
        for i, mod in enumerate(modulators):
            if i >= len(voice.lfo_blocks):
                break
            block = voice.lfo_blocks[i]

            # Envelope pointer (resolved ROM address)
            block.env_ptr = mod.env_ptr

            # Build ctrl byte: bit7=env_enable, bit6=lsign, bit5=freerun,
            #                   bit4=nosustain, bit3=reset, bits2:0=lfo_wave
            ctrl = 0
            if mod.env_enable:
                ctrl |= 0x80
            if mod.lsign:
                ctrl |= 0x40
            if mod.freerun:
                ctrl |= 0x20
            if mod.nosustain:
                ctrl |= 0x10
            if mod.reset:
                ctrl |= 0x08
            ctrl |= (mod.lfo_wave & 0x07)
            block.ctrl = ctrl

            # Parameters
            block.attack_param = mod.attack
            block.depth_param = mod.depth

            # Initialize phase from depth (firmware: phase = depth << 2)
            block.phase = mod.depth << 2

            # Enable envelope processing if env_enable set
            if mod.env_enable:
                block.env_ctrl = 0x80


# =============================================================================
# Voice Manager
# =============================================================================

class VoiceManager:
    """
    Manage active voices and D-RAM slot allocation.

    This corresponds to the voice linked list management in the firmware:
    - active_voice_list_head (INTMEM:54)
    - dram_slot_free_list (INTMEM:53)
    - voice_slot_allocate(), voice_free(), voice_deactivate()
    """

    MAX_SLOTS = 16

    def __init__(self, interpreter: SAM8905Interpreter, loader: ProgramLoader):
        self.sam = interpreter
        self.loader = loader
        self.voices: Dict[int, VoiceState] = {}  # slot -> voice
        self.free_slots = list(range(self.MAX_SLOTS))

    def note_on(self, prog: CompiledProgram, note: int, velocity: int,
                channel: int = 0) -> Optional[int]:
        """
        Trigger a note, allocating a voice and D-RAM slot.

        Args:
            prog: CompiledProgram from parse_program() or compiler
            note: MIDI note number (0-127)
            velocity: Note velocity (1-127, 0 = note off)
            channel: MIDI channel (0-15)

        Returns:
            Slot ID if successful, None if no slots available
        """
        if velocity == 0:
            self.note_off(note, channel)
            return None

        # Allocate slot
        slot_count = prog.flags & 0x0F  # bits 3:0
        if len(self.free_slots) < slot_count:
            return None

        slot = self.free_slots.pop(0)

        # Load program with note/velocity
        voice = self.loader.load_program(prog, slot, note, velocity)
        voice.channel = channel

        # Store voice
        self.voices[slot] = voice

        return slot

    def note_off(self, note: int, channel: int = 0):
        """
        Release a note (start envelope release).

        Args:
            note: MIDI note number
            channel: MIDI channel
        """
        # Find voice playing this note on this channel
        for slot, voice in self.voices.items():
            if voice.note == note and voice.channel == channel and not voice.releasing:
                voice.releasing = True
                # Set release flag in status
                voice.status |= 0x20
                # The envelope processor will handle the actual release
                break

    def free_voice(self, slot: int):
        """
        Free a voice and return its slot to the pool.

        Called when envelope reaches zero after release.
        """
        if slot in self.voices:
            del self.voices[slot]
            self.free_slots.append(slot)
            self.free_slots.sort()  # Keep slots in order

            # Clear D-RAM param15 to idle the algorithm
            dram_base = slot * 16
            self.sam.state.dram[dram_base + 15] |= 0x800  # Set idle bit

    def get_active_voices(self) -> Dict[int, VoiceState]:
        """Return dict of active voices."""
        return self.voices.copy()


# =============================================================================
# Modulation Processor
# =============================================================================

class ModulationProcessor:
    """
    Process LFO waveforms and apply modulation to D-RAM.

    This corresponds to:
    - periodic_voice_update (CODE:9BA7)
    - global_mod_lfo_update (CODE:A314)
    - modulation_write_dram (CODE:9FCD)
    - dram_slot_amplitude_update (CODE:A18F)
    """

    def __init__(self):
        self.noise = NoiseLFSR()

        # Global mod LFO state (from XRAM:1180-1183)
        self.global_lfo_rate = 0
        self.global_lfo_phase = 0  # 16-bit
        self.global_lfo_output = 0  # signed

    def update_global_lfo(self):
        """
        Update global modulation LFO.

        Matches global_mod_lfo_update (CODE:A314).
        Phase increment = rate × 32 (5-bit left shift).
        """
        if self.global_lfo_rate == 0:
            return

        # Advance phase by rate * 32
        increment = self.global_lfo_rate << 5
        self.global_lfo_phase = (self.global_lfo_phase + increment) & 0xFFFF

        # Lookup sine value using top 6 bits of phase
        table_idx = (self.global_lfo_phase >> 9) & 0x3F  # phase_hi >> 1
        self.global_lfo_output = SINE_TABLE_SIGNED[table_idx]

    def process_lfo_block(self, block: LFOBlock, in_attack: bool = False) -> int:
        """
        Update LFO block phase and compute output.

        Matches the LFO processing in periodic_voice_update (CODE:9BA7).

        Args:
            block: LFOBlock to update
            in_attack: True if voice is in attack phase (skip level scaling)

        Returns:
            LFO output value (signed -128..127)
        """
        # Check if LFO is enabled (ctrl bit 7 or 6)
        if not (block.ctrl & LFO_CTRL_ENABLE):
            return 0

        # Skip if ctrl+1 == 0 (disabled marker)
        if (block.ctrl + 1) & 0xFF == 0:
            return 0

        # Envelope mode: rate countdown at phase[10:11]
        if block.ctrl & LFO_CTRL_ENV_MODE:
            # Decrement rate countdown (phase serves as rate counter here)
            if (block.phase & 3) == 0:
                block.phase = (block.phase - 4) & 0xFFFF
                if block.phase == 0:
                    block.phase = 1

        # LFO phase advance: phase += depth * 32
        # The depth_param is effectively the phase rate
        phase_increment = block.depth_param << 5
        block.phase = (block.phase + phase_increment) & 0xFFFF
        phase_hi = (block.phase >> 8) & 0xFF

        # Waveform selection (bits 2:0 of ctrl)
        wf_type = block.ctrl & 0x07

        if wf_type in (0, 5, 6, 7):
            # Sine (default)
            idx = (phase_hi >> 1) & 0x3F
            output = SINE_TABLE_SIGNED[idx]
        elif wf_type == 1:
            # Ramp up (sawtooth): direct phase_hi
            output = signed_byte(phase_hi)
        elif wf_type == 2:
            # Ramp down (inverted): ~phase_hi + 1
            output = signed_byte((~phase_hi + 1) & 0xFF)
        elif wf_type == 3:
            # Square: 0x7F if high bit set, else 0x81 (-127)
            output = 0x7F if (phase_hi & 0x80) else -127
        elif wf_type == 4:
            # Noise: advance LFSR
            self.noise.next()
            output = self.noise.get_signed()
        else:
            output = 0

        # Scale by level (if not in attack phase)
        if not in_attack and block.level < 127:
            # Signed multiply: output = (output * level) >> 7
            output = (output * block.level) >> 7

        block.output = clamp(output, -128, 127)
        return block.output

    def apply_pitch_modulation(self, sam: SAM8905Interpreter, slot: int,
                               mod: ModState, lfo_output: int,
                               pitch_bend: int = 8192):
        """
        Apply pitch modulation to D-RAM.

        Matches modulation_write_dram (CODE:9FCD).

        Args:
            sam: SAM interpreter instance
            slot: D-RAM slot index
            mod: ModState for this slot
            lfo_output: LFO output value (signed)
            pitch_bend: MIDI pitch bend (0-16383, center=8192)
        """
        base = mod.base_value
        current = mod.current_value

        # Portamento handling
        if mod.mod_type & MOD_TYPE_PORTAMENTO:
            # Interpolate toward base pitch
            if mod.port_rate > 0:
                diff = base - current
                step = diff >> mod.port_rate  # Exponential approach
                if step == 0:
                    step = 1 if diff > 0 else -1 if diff < 0 else 0
                current += step
                mod.current_value = current
        else:
            current = base

        # Apply LFO modulation
        if lfo_output and (mod.ctrl_flags & 0x18):  # LFO enable bits
            # Scale LFO output and add to pitch
            lfo_scaled = (lfo_output * mod.ctrl_flags) >> 7
            current += lfo_scaled

        # Apply pitch bend
        if pitch_bend != 8192 and mod.bend_range > 0:
            # Convert bend value to pitch offset
            # bend_range is in semitones, pitch_bend is 0-16383
            bend_offset = pitch_bend - 8192
            # Scale by range and convert to pitch units
            # Full bend = ±mod.bend_range semitones
            bend_semitones = (bend_offset * mod.bend_range) / 8192.0
            # Convert semitones to pitch multiplier (2^(n/12) - 1)
            # For small values, approximate as linear
            bend_pitch = int(current * bend_semitones * 0.05946)  # ~1/12 * ln(2)
            current += bend_pitch

        # Clamp to 19 bits
        current = clamp(current, 0, MASK19)

        # Write to D-RAM
        dram_addr = slot * 16 + mod.dram_addr
        old_value = sam.state.dram[dram_addr]

        # Only write if changed (optimization matching firmware)
        if current != old_value:
            sam.state.dram[dram_addr] = current
            mod.last_mod = current

    def apply_amplitude_modulation(self, sam: SAM8905Interpreter, slot: int,
                                   mod: ModState, env_accum: int):
        """
        Apply amplitude modulation to D-RAM.

        Dispatches between direct write (bit2=0) and slope convergence
        (bit2=1) based on mod.is_slope_mode.

        Matches dram_slot_amplitude_update (CODE:A18F).

        Args:
            sam: SAM interpreter instance
            slot: D-RAM slot index
            mod: ModState for this slot
            env_accum: Raw 16-bit envelope accumulator from modulator block
        """
        if mod.is_slope_mode:
            self._apply_amplitude_slope(sam, slot, mod, env_accum)
        else:
            self._apply_amplitude_direct(sam, slot, mod, env_accum)

    def _apply_amplitude_direct(self, sam: SAM8905Interpreter, slot: int,
                                mod: ModState, env_accum: int):
        """
        Direct amplitude write (dispatch bit2=0).

        Matches dram_slot_amplitude_update direct path (CODE:A18F).

        Preserves mix bits (5:0) in low byte when writing amplitude.
        Firmware reads mix from slot_base[1], stored in mod.mix_byte.
        """
        # Use firmware two-stage multiply for target (same as slope path)
        target = self._firmware_amplitude_target(mod, env_accum)
        if target is None:
            # Zero amplitude: write just mix bits
            scaled = 0
        else:
            scaled = target
        scaled = min(scaled, MASK19)

        # Mix bits from mod.mix_byte (firmware: slot_base[1] & 0x3F)
        mix_bits = mod.mix_byte & 0x3F

        # Merge amplitude (bits 18:6) with preserved mix bits
        new_value = (scaled & ~0x3F) | mix_bits

        dram_addr = slot * 16 + mod.dram_addr
        sam.state.dram[dram_addr] = new_value

    def _firmware_amplitude_target(self, mod: ModState, env_accum: int):
        """
        Firmware two-stage multiply: target = amp_byte * envelope_scale.

        Matches dram_slot_amplitude_update CODE:a1d4-a203.
        The envelope scale comes from bits 4-14 of env_accum, rearranged
        via XCHD+SWAP into two multiply operands.

        Returns the 19-bit target, or None if scale is zero (zero_amplitude_path).
        """
        accum_lo = env_accum & 0xFF
        accum_hi = (env_accum >> 8) & 0xFF

        # Firmware: scale_lo = accum_lo & 0xF0, scale_hi = accum_hi & 0x7F
        scale_lo = accum_lo & 0xF0
        scale_hi = accum_hi & 0x7F

        # Zero check (CODE:a1df-a1e2): if both are 0, zero_amplitude_path
        if scale_lo == 0 and scale_hi == 0:
            return None

        # XCHD + SWAP rearrangement (CODE:a1e5-a1ef):
        # R2 = bits 4-11 of accum = ((accum_hi & 0x0F) << 4) | (accum_lo >> 4)
        # R3 = bits 12-14 of accum = (accum_hi >> 4) & 0x07
        r2 = ((scale_hi & 0x0F) << 4) | (scale_lo >> 4)
        r3 = (scale_hi >> 4) & 0x07

        # amp_byte: the 8-bit amplitude from slot[2].
        # In Python, base_value = amp_byte << 11 (from compute_dram_from_handlers).
        amp_byte = (mod.base_value >> 11) & 0xFF

        # Two-stage multiply (CODE:a1f0-a203):
        # mul1 = amp * R2, keep top 2 bits of low byte + high byte as carry
        mul1 = amp_byte * r2
        target_lo = mul1 & 0xC0
        carry = (mul1 >> 8) & 0xFF

        # mul2 = amp * R3, add carry to low byte
        mul2 = amp_byte * r3
        mid_sum = (mul2 & 0xFF) + carry
        target_mid = mid_sum & 0xFF
        target_hi = ((mul2 >> 8) & 0xFF) + (1 if mid_sum > 0xFF else 0)

        target = (target_hi << 16) | (target_mid << 8) | target_lo
        return target & MASK19

    def _apply_amplitude_slope(self, sam: SAM8905Interpreter, slot: int,
                               mod: ModState, env_accum: int):
        """
        Slope-based amplitude update (dispatch bit2=1, amp_slope_mode).

        Firmware-matching implementation of dram_slot_amplitude_update slope
        path (CODE:A18F). Used by 62% of ROM programs.

        Two consecutive D-RAM words form a convergence pair:
          D-RAM[addr]   = RATE (added per sample by ARAM RADD instruction)
          D-RAM[addr-1] = CLEV (current level, converges toward -target)

        Algorithm (firmware behavior):
          1. target = amp_byte * envelope_scale (two-stage 8x8 multiply)
             envelope_scale = bits 4-14 of env_accum (11-bit, XCHD+SWAP)
          2. Read CLEV upper bytes only (bits 8-18, low byte discarded)
          3. distance = CLEV_upper + target_upper  (0 when converged)
          4. Sign check: if target positive but distance negative → overshoot
          5. RATE = -(distance >> 1)
          6. If |RATE| <= 1: snap reset (RATE=0, CLEV=-target exactly)

        Per tick (490 samples): delta = 490 * |dist|/512 ≈ 95.7% convergence.
        """
        dram_base = slot * 16
        rate_addr = dram_base + mod.dram_addr
        clev_addr = rate_addr - 1

        if clev_addr < 0:
            return

        # Compute target via firmware's two-stage multiply
        target = self._firmware_amplitude_target(mod, env_accum)

        if target is None:
            # --- Zero amplitude path (firmware: zero_amplitude_path CODE:a09e) ---
            # envelope scale = 0, target = 0. Firmware handles separately:
            #   Positive CLEV: do NOT write RATE (return immediately)
            #   Negative CLEV: compute positive RATE = |CLEV_upper| / 2 toward 0
            clev_raw = sam.state.dram[clev_addr]
            clev_mid = (clev_raw >> 8) & 0xFF
            clev_hi = (clev_raw >> 16) & 0x07
            if not (clev_hi & 0x04):
                # Positive or zero CLEV: firmware does not write RATE
                return
            # Negative CLEV: compute positive RATE to push toward 0
            # Check if already near zero (all FFs in mid:hi)
            if (clev_hi | 0x04) == 0x07 and clev_mid == 0xFF:
                # Near -1: snap to zero
                sam.state.dram[rate_addr] = 0
                sam.state.dram[clev_addr] = clev_raw  # preserve current
                return
            # Negate CLEV upper to get positive magnitude, then halve
            neg_mid = ((~clev_mid) + 1) & 0xFF
            neg_carry = 1 if clev_mid != 0 else 0
            neg_hi = ((~clev_hi) - neg_carry + 1) & 0x07
            # Arithmetic right shift by 1 (halve)
            rate_mid = (neg_mid >> 1) | ((neg_hi & 1) << 7)
            rate_hi = neg_hi >> 1
            if rate_mid == 0 and rate_hi == 0:
                rate_mid = 1  # minimum positive rate
            rate_19 = (rate_hi << 16) | (rate_mid << 8)
            sam.state.dram[rate_addr] = rate_19 & MASK19
            return

        target = min(target, MASK19)

        # Read CLEV upper bytes only (bits 8-18).
        # Firmware reads only mid:hi D-RAM bytes; low byte is discarded.
        clev_raw = sam.state.dram[clev_addr]
        clev_mid = (clev_raw >> 8) & 0xFF
        clev_hi = (clev_raw >> 16) & 0x07

        # Target upper bytes (mid:hi)
        target_mid = (target >> 8) & 0xFF
        target_hi = (target >> 16) & 0x07

        # Distance = CLEV_upper + target_upper (8-bit add with carry)
        # Matches CODE:a227-a22d
        dist_add = clev_mid + target_mid
        distance_mid = dist_add & 0xFF
        distance_hi = (clev_hi + target_hi + (1 if dist_add > 0xFF else 0)) & 0x07

        # Overshoot check (firmware CODE:a23d-a24a)
        # dram_slot_apply_mod_depth sets force_rate=True when mod_state[6]
        # (sustain/mod_depth) != 0. Without force_rate, compare envelope
        # direction (bit 7 of env_accum hi) with distance sign (bit 2 of
        # distance_hi). Different signs → CLEV overshot target → RATE=0.
        force_rate = mod.mod_depth_byte != 0
        if not force_rate:
            env_accum_hi = (env_accum >> 8) & 0xFF
            amp_sign = (env_accum_hi >> 7) & 1   # envelope direction bit
            dist_sign = (distance_hi >> 2) & 1    # distance sign (3-bit)
            if amp_sign != dist_sign:
                sam.state.dram[rate_addr] = 0
                return

        if distance_mid == 0 and distance_hi == 0:
            # Already converged
            sam.state.dram[rate_addr] = 0
            return

        # Compute RATE = -(distance_mid:hi >> 1) (CODE:a235-a24c)
        # Arithmetic right shift of distance_mid:distance_hi by 1 bit
        dist_hi_bit0 = distance_hi & 1
        shifted_mid = (distance_mid >> 1) | (dist_hi_bit0 << 7)

        # Firmware hi shift: ANL A,#3; XRL A,#2; ADD A,#0xFE
        # This is an arithmetic right shift of distance_hi by 1
        shifted_hi = ((distance_hi >> 1) & 0x03) ^ 0x02
        shifted_hi = (shifted_hi + 0xFE) & 0xFF

        # Negate: RATE = -(shifted_mid:shifted_hi)
        # 8051 two's complement: CPL lo; ADD #1 (CY when lo==0); CPL hi; ADDC #0
        rate_lo = ((~shifted_mid) + 1) & 0xFF
        neg_carry = 1 if shifted_mid == 0 else 0
        rate_mid_byte = ((~shifted_hi) + neg_carry) & 0xFF

        # Sign extension for high byte
        rate_hi_byte = 0xFF if (rate_mid_byte & 0x80) else 0x00

        # Snap check: (rate_lo & 0xFE)==0 && rate_mid_byte==0
        if (rate_lo & 0xFE) == 0 and rate_mid_byte == 0:
            # Snap reset: write RATE=0 AND CLEV=-target (exact)
            sam.state.dram[rate_addr] = 0
            sam.state.dram[clev_addr] = (-target) & MASK19
            return

        # Write RATE as 19-bit
        rate_19 = ((rate_hi_byte & 0x07) << 16) | (rate_mid_byte << 8) | rate_lo
        sam.state.dram[rate_addr] = rate_19 & MASK19

    def apply_portamento(self, sam: SAM8905Interpreter, slot: int, mod: ModState):
        """
        Apply portamento (pitch glide) to D-RAM.

        Matches dram_slot_portamento_update (CODE:A33E).

        Portamento smoothly interpolates from current_value toward base_value
        at a rate determined by port_rate.

        Args:
            sam: SAM interpreter instance
            slot: D-RAM slot index
            mod: ModState for this slot
        """
        base = mod.base_value
        current = mod.current_value

        # Calculate difference
        diff = base - current

        if diff == 0:
            return  # Already at target

        # Calculate step based on port_rate
        # Higher port_rate = slower glide (more steps)
        if mod.port_rate > 0:
            # Exponential approach: step = diff >> rate
            step = diff >> mod.port_rate
            if step == 0:
                # Minimum step of 1 in the correct direction
                step = 1 if diff > 0 else -1
        else:
            # Rate 0 = instant (no portamento)
            step = diff

        # Update current value
        current += step
        mod.current_value = current

        # Clamp to 19 bits
        current = clamp(current, 0, MASK19)

        # Write to D-RAM
        dram_addr = slot * 16 + mod.dram_addr
        old_value = sam.state.dram[dram_addr]

        # Only write if changed
        if current != old_value:
            sam.state.dram[dram_addr] = current
            mod.last_mod = current


# =============================================================================
# Envelope Processor
# =============================================================================

class EnvelopeProcessor:
    """
    Process envelope segments.

    This corresponds to voice_envelope_process (CODE:A589).

    Envelope segments are 3-byte entries:
      [0] target: Target level (0-127)
      [1] rate_action: bits 7:3 = rate, bits 2:0 = action
      [2] reserved

    Actions:
      0 = Advance to next segment
      2 = Sustain (hold until key-off)
      3 = Stop (disable envelope)
      4 = Loop (jump back to segment 0)

    The envelope uses a rate accumulator for smooth interpolation.
    """

    def __init__(self, rom_data: Optional[bytes] = None):
        """
        Initialize envelope processor.

        Args:
            rom_data: MS4 ROM data for reading envelope tables (optional)
        """
        self.rom = rom_data

        # Default envelope segments for simple ADSR (when no ROM)
        # Each tuple is (target, rate_action)
        self.default_attack = (127, (8 << 3) | ENV_ACTION_ADVANCE)  # Fast attack to 127
        self.default_sustain = (127, (0 << 3) | ENV_ACTION_SUSTAIN)  # Hold at 127
        self.default_release = (0, (4 << 3) | ENV_ACTION_STOP)  # Medium release to 0

    def init_block_envelope(self, block: LFOBlock, env_ptr: int = 0):
        """
        Initialize envelope state for a block.

        Called during note-on to set up envelope for attack phase.

        Args:
            block: LFOBlock to initialize
            env_ptr: ROM address of envelope table (0 = use default)
        """
        block.env_ptr = env_ptr
        block.env_ctrl = 0x80  # Enable envelope (bit 7)
        block.env_accum = 0
        block.level = 0  # Start from 0 for attack
        block.env_segment_ptr = 0

        # Load first segment (3 bytes: target, rate_action, rate_hi)
        if env_ptr and self.rom:
            self._load_segment_from_rom(block, env_ptr)
            self._apply_velocity_scaling(block)
        else:
            # Use default attack segment
            block.env_target = self.default_attack[0]
            block.env_rate_action = self.default_attack[1]
            block.env_rate_hi = 0

    def trigger_release(self, block: LFOBlock):
        """
        Trigger release phase for envelope.

        Called during note-off to switch to release segment.

        Args:
            block: LFOBlock to release
        """
        # Skip to release segment (use default if no ROM)
        block.env_target = self.default_release[0]
        block.env_rate_action = self.default_release[1]
        block.env_rate_hi = 0
        # Set high segment index to indicate release phase
        block.env_segment_ptr = 0xFF

    def _load_segment_from_rom(self, block: LFOBlock, addr: int):
        """Load envelope segment from ROM (3 bytes: target, rate_action, rate_hi)."""
        if not self.rom or addr >= len(self.rom) - 2:
            return
        block.env_target = self.rom[addr]
        block.env_rate_action = self.rom[addr + 1]
        block.env_rate_hi = self.rom[addr + 2] if addr + 2 < len(self.rom) else 0

    def process_block(self, block: LFOBlock, releasing: bool = False) -> int:
        """
        Advance envelope using firmware-matching exponential convergence.

        Matches periodic_voice_update Part 1 envelope section (CODE:9c20).
        See firmware/periodic_voice_update_envelope.c for annotated C translation.

        The envelope uses a 16-bit accumulator (env_accum):
          - High byte & 0x7F = integer level (0-127)
          - Low byte = fractional part (8 bits of sub-level precision)

        Per-tick algorithm:
          1. distance_hi = target - (accum_hi & 0x7F) - (accum_lo != 0 ? 1 : 0)
          2. If distance_hi != 0: delta = rate16 * |distance_hi| / 256
          3. env_accum += delta (signed, toward target)
          4. If distance_hi == 0: reached target → execute action

        This creates exponential convergence because delta is proportional
        to the remaining distance.

        Args:
            block: LFOBlock containing envelope state
            releasing: True if voice is in release phase

        Returns:
            Current envelope level (0-127) from env_accum high byte
        """
        # Check if envelope is enabled (env_ctrl bit 7)
        if not (block.env_ctrl & 0x80):
            return (block.env_accum >> 8) & 0x7F

        # If releasing and still in sustain, switch to release segment
        action = block.env_rate_action & 0x07
        if releasing and action == ENV_ACTION_SUSTAIN:
            self.trigger_release(block)

        target = block.env_target
        rate_action = block.env_rate_action
        rate_hi = block.env_rate_hi
        action = rate_action & 0x07

        # Extract accumulator bytes
        accum_lo = block.env_accum & 0xFF
        accum_hi = (block.env_accum >> 8) & 0xFF
        accum_hi_7bit = accum_hi & 0x7F

        # Compute signed distance (high byte of 16-bit distance)
        # distance_16 = (target << 8) - ((accum_hi & 0x7F) << 8 | accum_lo)
        borrow = 1 if accum_lo != 0 else 0
        distance_hi = (target - accum_hi_7bit - borrow) & 0xFF
        # Sign-extend from 8 bits
        if distance_hi & 0x80:
            distance_hi_signed = distance_hi - 256
        else:
            distance_hi_signed = distance_hi

        if distance_hi_signed != 0:
            # Not yet at target: compute delta using rate16
            delta16 = None  # Set by fixed-delta path, or by rate multiply

            if distance_hi_signed < 0:
                # Past target (accum > target)
                # Compute abs_dist_hi via proper 16-bit two's complement
                # negation — carry from low byte affects high byte.
                if accum_lo == 0:
                    # Negating zero lo gives carry=1
                    abs_dist = (~distance_hi + 1) & 0xFF
                else:
                    # Negating nonzero lo gives carry=0
                    abs_dist = (~distance_hi) & 0xFF

                if abs_dist == 0:
                    # abs_dist_hi == 0: check fractional distance
                    if target != 0 or (accum_lo & 0xF0) == 0:
                        # Very small distance: treat as reached target
                        self._advance_segment(block)
                        return (block.env_accum >> 8) & 0x7F
                    # Large fractional distance with hi=0: fixed delta of -16
                    # Firmware: R4=0xF0, R5=0xFF, LJMP 0x9D7C (skip rate multiply)
                    delta16 = 0xFFF0  # -16 in two's complement

                direction = True  # Approaching from above → negative delta
            else:
                # Still approaching target (accum < target)
                abs_dist = distance_hi_signed & 0xFF
                direction = False  # Approaching from below → positive delta

            # Two-stage 8x8→16 multiply: delta = rate16 * abs_dist / 256
            # (skipped if fixed delta was already set)
            if delta16 is None:
                mul1 = (rate_action & 0xFF) * abs_dist
                partial_hi = (mul1 >> 8) & 0xFF

                mul2 = (rate_hi & 0xFF) * abs_dist

                delta_lo_add = (mul2 & 0xFF) + partial_hi
                delta_lo = delta_lo_add & 0xFF
                delta_hi = ((mul2 >> 8) & 0xFF) + (1 if delta_lo_add > 0xFF else 0)

                delta16 = (delta_hi << 8) | delta_lo

                if direction:
                    # Negate delta (converge downward toward target)
                    delta16 = (-delta16) & 0xFFFF

            # Update accumulator using 8-bit ADD/ADDC chain (firmware match)
            d_lo = delta16 & 0xFF
            d_hi = (delta16 >> 8) & 0xFF
            new_lo_full = accum_lo + d_lo
            new_lo = new_lo_full & 0xFF
            carry = 1 if new_lo_full > 0xFF else 0
            new_hi = (accum_hi_7bit + d_hi + carry) & 0xFF
            if direction:
                new_hi |= 0x80  # Set direction bit
            block.env_accum = (new_hi << 8) | new_lo

            # Update block.level to match (for compatibility with LFO output scaling)
            block.level = new_hi & 0x7F

            return block.level
        else:
            # Reached target: execute segment action
            self._advance_segment(block)
            return (block.env_accum >> 8) & 0x7F

    def _advance_segment(self, block: LFOBlock):
        """Execute segment action when envelope reaches target.

        Action codes (bits 2:0 of env_rate_action):
          0: Advance to next segment (ptr += 3, read 3 bytes)
          1: Jump back by offset (loop)
          2: Sustain (hold; in loop mode: advance)
          3: Stop (clear ctrl bit6)
          4: Stop envelope
          5-7: Repeat with rate_hi=(action-4), target=0, action=3
        """
        action = block.env_rate_action & 0x07

        if action >= 4:
            if action == 4:
                # Stop: clear bit6 of ctrl
                block.ctrl &= 0xBF
            else:
                # Repeat with modified rate
                block.env_rate_hi = action - 4
                block.env_rate_action = 3  # stop action
                block.env_target = 0
            return

        if action == ENV_ACTION_ADVANCE:
            # Advance to next segment
            block.env_segment_ptr += 1
            if block.env_ptr and self.rom:
                next_addr = block.env_ptr + block.env_segment_ptr * 3
                self._load_segment_from_rom(block, next_addr)
                self._apply_velocity_scaling(block)
            else:
                # Default: attack reached 127, switch to sustain
                block.env_target = self.default_sustain[0]
                block.env_rate_action = self.default_sustain[1]
                block.env_rate_hi = 0

        elif action == 1:
            # Jump back by offset (loop)
            if block.env_ptr and self.rom:
                current_addr = block.env_ptr + block.env_segment_ptr * 3
                if current_addr + 3 < len(self.rom):
                    jump_dist = self.rom[current_addr + 3]
                    new_addr = current_addr - jump_dist
                    block.env_segment_ptr = (new_addr - block.env_ptr) // 3
                    self._load_segment_from_rom(block, new_addr)
                    self._apply_velocity_scaling(block)

        elif action == ENV_ACTION_SUSTAIN:
            # Hold at current level
            loop_mode = block.ctrl & 0x30
            if loop_mode == 0:
                # Non-looped: deactivate envelope
                block.env_ctrl &= 0x7F
            else:
                # Looped: advance to next segment
                block.env_segment_ptr += 1
                if block.env_ptr and self.rom:
                    next_addr = block.env_ptr + block.env_segment_ptr * 3
                    self._load_segment_from_rom(block, next_addr)
                    self._apply_velocity_scaling(block)

        elif action == ENV_ACTION_STOP:
            # Stop: clear bit6 of ctrl, disable envelope
            block.ctrl &= 0xBF
            block.env_ctrl &= ~0x80

    def _apply_velocity_scaling(self, block: LFOBlock):
        """Scale rate_hi by velocity factor (firmware: signed_multiply_sat).

        If (env_ctrl & 0x7F) != 0, rate_hi is scaled by this factor.
        Firmware sequence:
          RL A (vel_scale)  →  a = vel_scale * 2
          CLR C; RRC A (rate_hi)  →  b = rate_hi >> 1
          LCALL signed_multiply_sat(a, b)
          RL A  →  store ROL(result)

        signed_multiply_sat(a, b):
          Track signs, take |a| and |b|.
          ROL(|b|) | 0x01, multiply by |a|, take high byte.
          Restore sign. Saturating add with original b.
          Clamp to [-127, +127].
        """
        vel_scale = block.env_ctrl & 0x7F
        if vel_scale == 0:
            return

        rate_hi = block.env_rate_hi
        a = (vel_scale << 1) & 0xFF   # RL A
        b = rate_hi >> 1               # CLR C; RRC A (always 0-127)

        # signed_multiply_sat: sign tracking + abs
        negate = bool(a & 0x80)
        a_abs = (~a + 1) & 0xFF if negate else a
        # b is always 0-127 (logical right shift), no sign flip needed

        # ROL(|b|) | 0x01, multiply by |a|, high byte
        b_rol = ((b << 1) | (b >> 7) | 0x01) & 0xFF
        product = ((b_rol * a_abs) >> 8) & 0xFF
        if negate:
            product = (~product + 1) & 0xFF

        # Saturating add with original b (signed)
        total = (product if product < 128 else product - 256) + b
        if total > 127:
            total = 127
        elif total < -127:
            total = -127

        # RL A (rotate result left)
        r = total & 0xFF
        block.env_rate_hi = ((r << 1) | (r >> 7)) & 0xFF

    def is_complete(self, block: LFOBlock) -> bool:
        """Check if envelope has finished (level at 0 after release)."""
        action = block.env_rate_action & 0x07
        return block.level == 0 and action == ENV_ACTION_STOP


# =============================================================================
# SAM Control (Main Controller)
# =============================================================================

class SAMControl:
    """
    High-level SAM control layer.

    Ties together all components:
    - ProgramLoader: Load programs and initialize D-RAM
    - VoiceManager: Allocate/free voices
    - ModulationProcessor: LFO and modulation
    - EnvelopeProcessor: Envelope processing
    - SAM8905Interpreter: DSP execution
    """

    def __init__(self, rom_data: Optional[bytes] = None):
        """
        Initialize SAM control layer.

        Args:
            rom_data: Optional MS4 ROM for envelope tables
        """
        # Use C-accelerated interpreter when available (~10x faster)
        try:
            from ..core.interp_c import SAM8905InterpreterC
            self.sam = SAM8905InterpreterC()
        except (ImportError, OSError):
            self.sam = SAM8905Interpreter()
        # Set IDLE bit on all 16 slots (param15 bit 11)
        for slot in range(16):
            self.sam.state.dram[(slot << 4) | 15] = 0x800
        self.loader = ProgramLoader(self.sam)
        self.voices = VoiceManager(self.sam, self.loader)
        self.mod = ModulationProcessor()
        self.env = EnvelopeProcessor(rom_data)

        # Per-channel state
        self.pitch_bend = [8192] * 16  # Center position
        self.mod_wheel = [0] * 16

        # Update counter
        self.sample_counter = 0

    def note_on(self, channel: int, note: int, velocity: int,
                prog: CompiledProgram):
        """
        Trigger a note.

        Args:
            channel: MIDI channel (0-15)
            note: MIDI note number (0-127)
            velocity: Note velocity (0-127)
            prog: CompiledProgram from parse_program() or compiler
        """
        slot = self.voices.note_on(prog, note, velocity, channel)
        if slot is not None:
            voice = self.voices.voices.get(slot)
            if voice:
                # Initialize envelope for all LFO blocks
                # env_ptr was set from voice_slots data in _init_lfo_blocks()
                for block in voice.lfo_blocks:
                    self.env.init_block_envelope(block, block.env_ptr)

                # Apply current pitch bend
                if voice.mod_state:
                    self.mod.apply_pitch_modulation(
                        self.sam, slot, voice.mod_state[0],
                        0, self.pitch_bend[channel]
                    )

    def note_off(self, channel: int, note: int):
        """
        Release a note.

        Args:
            channel: MIDI channel (0-15)
            note: MIDI note number (0-127)
        """
        # Find voice playing this note
        for slot, voice in self.voices.voices.items():
            if voice.note == note and voice.channel == channel and not voice.releasing:
                # Mark voice as releasing
                voice.releasing = True
                voice.status |= 0x20

                # Trigger release phase for all envelope blocks
                for block in voice.lfo_blocks:
                    self.env.trigger_release(block)
                break

    def set_pitch_bend(self, channel: int, value: int):
        """
        Set pitch bend for channel.

        Args:
            channel: MIDI channel (0-15)
            value: Pitch bend value (0-16383, center=8192)
        """
        self.pitch_bend[channel] = clamp(value, 0, 16383)

    def set_mod_wheel(self, channel: int, value: int):
        """
        Set modulation wheel for channel.

        Args:
            channel: MIDI channel (0-15)
            value: Mod wheel value (0-127)
        """
        self.mod_wheel[channel] = clamp(value, 0, 127)
        # Update global LFO rate
        self.mod.global_lfo_rate = value

    def update(self):
        """
        Periodic update (call at ~90Hz like firmware Timer 1).

        This processes envelopes, LFOs, and applies modulation.
        Matches periodic_voice_update (CODE:9BA7).

        Processing flow:
        1. Update global mod wheel LFO
        2. For each voice:
           a. Part 1: Process all LFO/envelope blocks (store outputs)
           b. Part 2: For each mod slot, apply modulation using routed LFO output
        """
        # Update global mod LFO
        self.mod.update_global_lfo()

        # Process each active voice
        voices_to_free = []

        for slot, voice in self.voices.get_active_voices().items():
            # Determine if voice is in attack phase (level < target and rising)
            in_attack = False
            if voice.lfo_blocks and not voice.releasing:
                block0 = voice.lfo_blocks[0]
                if block0.level < block0.env_target:
                    in_attack = True

            # Part 1: Process all LFO/Envelope blocks
            # Each block stores its output in block.output for later routing
            for block in voice.lfo_blocks:
                self.mod.process_lfo_block(block, in_attack)
                self.env.process_block(block, voice.releasing)

            # Check if voice should be freed (envelope complete after release)
            if voice.releasing and self.env.is_complete(voice.lfo_blocks[0]):
                voices_to_free.append(slot)
                continue

            # Part 2: Apply modulation to D-RAM slots
            channel = voice.channel
            for mod in voice.mod_state:
                if mod.mod_type == MOD_TYPE_SKIP:
                    continue

                # Get LFO output from routed block
                lfo_block_idx = mod.get_lfo_block_index()
                lfo_output = 0
                if lfo_block_idx < len(voice.lfo_blocks):
                    lfo_output = voice.lfo_blocks[lfo_block_idx].output

                # Get modulation source flags
                mod_source = mod.get_mod_source()

                if mod.mod_type == MOD_TYPE_AMPLITUDE:
                    # Amplitude: firmware reads env_accum (block[8:9]) from
                    # ROUTED modulator block. Pass raw 16-bit accum for
                    # firmware-matching two-stage multiply (bits 4-14 = scale).
                    amp_block_idx = mod.get_lfo_block_index()
                    amp_accum = 0x7F00  # fallback: full level
                    if amp_block_idx < len(voice.lfo_blocks):
                        amp_accum = voice.lfo_blocks[amp_block_idx].env_accum
                    self.mod.apply_amplitude_modulation(
                        self.sam, slot, mod, amp_accum
                    )
                elif mod.is_portamento():
                    # Portamento: smooth pitch transition
                    self.mod.apply_portamento(self.sam, slot, mod)
                else:
                    # Pitch modulation
                    effective_lfo = 0

                    # Add LFO if enabled (bits 4:3 include LFO)
                    if mod_source & MOD_ROUTE_LFO_ONLY:
                        effective_lfo += lfo_output

                    # Add mod wheel × global LFO if enabled (ctrl byte bit6)
                    if mod.global_lfo_enable:
                        effective_lfo += self.mod.global_lfo_output

                    self.mod.apply_pitch_modulation(
                        self.sam, slot, mod, effective_lfo,
                        self.pitch_bend[channel] if mod.bend_enable else 8192
                    )

        # Free completed voices
        for slot in voices_to_free:
            self.voices.free_voice(slot)

    def generate(self, num_samples: int) -> np.ndarray:
        """
        Generate audio samples.

        Args:
            num_samples: Number of stereo sample pairs to generate

        Returns:
            numpy array of shape (num_samples, 2) with int32 samples
        """
        samples = np.zeros((num_samples, 2), dtype=np.int32)

        for i in range(num_samples):
            # Periodic update at ~90Hz
            self.sample_counter += 1
            if self.sample_counter >= SAMPLES_PER_UPDATE:
                self.sample_counter = 0
                self.update()

            # Execute one SAM frame
            l, r = self.sam.execute_frame()
            samples[i] = [l, r]

        return samples

    def get_state_summary(self) -> str:
        """Return summary of current state for debugging."""
        lines = [
            f"Active voices: {len(self.voices.voices)}",
            f"Free slots: {len(self.voices.free_slots)}",
            f"Global LFO: rate={self.mod.global_lfo_rate}, out={self.mod.global_lfo_output}",
        ]
        for slot, voice in self.voices.voices.items():
            lines.append(
                f"  Slot {slot}: note={voice.note}, vel={voice.velocity}, "
                f"releasing={voice.releasing}"
            )
        return "\n".join(lines)


# =============================================================================
# Simple Sine Algorithm (for testing)
# =============================================================================

# Simple sine oscillator from gen_test_rom.py
# Uses: D[0]=pitch, D[1]=amplitude+mix, D[2]=phase accumulator
ALGORITHM_SIMPLE_SINE = [
    0x107F,  # RM 2, WA            - Read phase from D[2] into A
    0x00BF,  # RM 0, WB            - Read pitch from D[0] into B
    0x12DF,  # RADD 2, WM          - Write A+B to D[2] (phase accumulator)
    0x11EF,  # RM 2, WPHI, WSP     - Read phase, set PHI with internal sine
    0x09F7,  # RM 1, WXY, WSP      - Read D[1], X=waveform(phi), Y=amp, set mix
    0x06FE,  # RSP, WACC           - Accumulate X*Y to output
] + [0x7FFF] * 26


def test_simple_sine():
    """Test with simple sine algorithm (no envelope complexity)."""
    import numpy as np

    print("Simple Sine Test (via SAMControl)")
    print("==================================")

    ctrl = SAMControl()

    # Use simple sine mode
    slot = 0
    voice = ctrl.loader.load_simple_sine(slot)
    ctrl.loader.setup_simple_sine_note(voice, note=60, velocity=100)  # Middle C
    ctrl.voices.voices[slot] = voice
    ctrl.voices.free_slots.remove(slot)

    print(f"Note: 60 (Middle C), Velocity: 100")
    print(f"D-RAM slot {slot}:")
    for i in range(4):
        val = ctrl.sam.state.dram[i]
        print(f"  D[{i}] = 0x{val:05X}")

    # Generate 1 second
    samples = ctrl.generate(44100)

    print(f"\nGenerated {len(samples)} samples")
    print(f"  L range: {samples[:,0].min()} to {samples[:,0].max()}")
    print(f"  R range: {samples[:,1].min()} to {samples[:,1].max()}")
    print(f"  L RMS: {np.sqrt(np.mean(samples[:,0].astype(float)**2)):.1f}")

    # Estimate frequency
    l_samples = samples[:, 0]
    zero_crossings = np.where(np.diff(np.sign(l_samples)))[0]
    if len(zero_crossings) > 2:
        avg_period = np.mean(np.diff(zero_crossings)) * 2
        measured_freq = 44100 / avg_period
        print(f"  Measured frequency: {measured_freq:.1f} Hz (expected ~261.6 Hz)")

    # Save wav
    try:
        from scipy.io import wavfile
        max_val = max(abs(samples.min()), abs(samples.max()), 1)
        normalized = (samples / max_val * 32767).astype(np.int16)
        wavfile.write('/tmp/sam_control_sine.wav', 44100, normalized)
        print(f"\nSaved to /tmp/sam_control_sine.wav")
    except ImportError:
        pass

    return samples


def test_rom_program(rom_path: Optional[str] = None, prog_addr: int = 0x844C):
    """
    Test loading a ROM program via parse_program() and compute_dram_from_handlers.

    Args:
        rom_path: Path to MS4 ROM (default: standard location)
        prog_addr: Program address in ROM (default: 0x844C = dorgan5)
    """
    print("ROM Program Handler Test")
    print("========================")

    rom_data = load_ms4_rom(rom_path)
    if not rom_data:
        print("ERROR: Cannot load ROM")
        return

    prog = parse_program(rom_data, prog_addr)
    print(f"Program: {prog.name}")
    print(f"  ROM addr: 0x{prog.rom_addr or 0:04X}")
    print(f"  Flags: 0x{prog.flags:02X} (slots={prog.flags & 0x0F})")
    print(f"  Handlers: {len(prog.dram_handlers)}")
    print(f"  Modulators: {len(prog.modulators)}")
    print(f"  Envelopes: {len(prog.envelopes)}")

    # Show handlers
    for h in prog.dram_handlers:
        slot = getattr(h, 'slot', None)
        print(f"    {type(h).__name__} slot={slot}")

    # Compute D-RAM for different notes
    aram = prog.aram_words or [0x7FFF] * 32
    for note in [48, 60, 72]:
        print(f"\n--- Note {note} (velocity 100) ---")
        kbd_tables = prog.kbd_scaling.tables if prog.kbd_scaling else None
        dram = compute_dram_from_handlers(prog.dram_handlers, aram, note, 100,
                                          rom=rom_data, kbd_tables=kbd_tables)

        print("D-RAM words:")
        for i, word in enumerate(dram):
            marker = " *" if word != 0 else ""
            print(f"  D[{i:2d}] = 0x{word:05X}{marker}")


def load_ms4_rom(path: Optional[str] = None) -> Optional[bytes]:
    """
    Load MS4 ROM data for envelope tables and other lookups.

    Args:
        path: Path to MS4 ROM (default: standard location)

    Returns:
        ROM bytes or None if not found
    """
    if path is None:
        path = '/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin'

    try:
        with open(path, 'rb') as f:
            return f.read()
    except FileNotFoundError:
        print(f"Warning: MS4 ROM not found at {path}")
        return None


def dump_envelope_table(rom: bytes, env_ptr: int, max_segments: int = 10) -> List[dict]:
    """
    Dump envelope table from ROM for debugging.

    Args:
        rom: ROM data
        env_ptr: Address of envelope table
        max_segments: Maximum segments to read

    Returns:
        List of segment dicts with target, rate, action
    """
    segments = []
    addr = env_ptr

    for i in range(max_segments):
        if addr + 2 >= len(rom):
            break

        target = rom[addr]
        rate_action = rom[addr + 1]
        rate = (rate_action >> 3) & 0x1F
        action = rate_action & 0x07

        action_names = {0: 'ADVANCE', 2: 'SUSTAIN', 3: 'STOP', 4: 'LOOP'}
        action_str = action_names.get(action, f'UNK({action})')

        segments.append({
            'addr': addr,
            'target': target,
            'rate': rate,
            'action': action,
            'action_str': action_str
        })

        # Stop at terminating actions
        if action in (ENV_ACTION_STOP, ENV_ACTION_LOOP, ENV_ACTION_SUSTAIN):
            break

        addr += 3

    return segments


def test_organ(rom_path: Optional[str] = None, prog_addr: int = 0x844C):
    """
    Test with organ program parsed from ROM.

    This tests the full flow: parse_program -> load to SAM -> generate audio.

    Args:
        rom_path: Path to MS4 ROM (default: standard location)
        prog_addr: Program address in ROM (default: 0x844C = dorgan5)
    """
    import numpy as np

    print("Organ Test - Using parse_program() + ROM Envelopes")
    print("===================================================")

    rom_data = load_ms4_rom(rom_path)
    if not rom_data:
        print("ERROR: Cannot load ROM")
        return None

    print(f"Loaded MS4 ROM: {len(rom_data)} bytes")

    ctrl = SAMControl(rom_data)
    prog = parse_program(rom_data, prog_addr)

    print(f"\nProgram: {prog.name}")
    print(f"  ROM addr: 0x{prog.rom_addr or 0:04X}")
    print(f"  Handlers: {len(prog.dram_handlers)}")
    print(f"  Modulators: {len(prog.modulators)}")

    # Show modulators with envelope info
    for i, mod in enumerate(prog.modulators):
        print(f"  Modulator[{i}]: env_ptr=0x{mod.env_ptr:04X}, "
              f"env_enable={mod.env_enable}, wave={mod.lfo_wave}, "
              f"depth={mod.depth}, rate={mod.rate}")
        if rom_data and mod.env_ptr != 0:
            segs = dump_envelope_table(rom_data, mod.env_ptr)
            for seg in segs:
                print(f"    @0x{seg['addr']:04X}: target={seg['target']:3d}, "
                      f"rate={seg['rate']:2d}, action={seg['action_str']}")

    note = 60
    velocity = 100

    # Trigger note via SAMControl
    ctrl.note_on(channel=0, note=note, velocity=velocity, prog=prog)

    print(f"\nNote: {note} (Middle C), Velocity: {velocity}")
    slot = 0
    voice = ctrl.voices.voices.get(slot)
    if voice:
        print(f"D-RAM slot {slot}:")
        dram_base = slot * 16
        for i in range(16):
            val = ctrl.sam.state.dram[dram_base + i]
            print(f"  D[{i:2d}] = 0x{val:05X}")

        print(f"\nMod states: {len(voice.mod_state)}")
        for m in voice.mod_state:
            type_names = {0x08: 'PITCH', 0x10: 'AMP', 0x38: 'SKIP'}
            tname = type_names.get(m.mod_type, f'0x{m.mod_type:02X}')
            print(f"  {tname} addr={m.dram_addr} base=0x{m.base_value:05X} "
                  f"ctrl=0x{m.ctrl_flags:02X}")
    else:
        print("WARNING: No voice allocated")

    # Generate samples
    print("\nGenerating 1 second...")
    samples = ctrl.generate(44100)

    print(f"Generated {len(samples)} samples")
    print(f"  L range: {samples[:,0].min()} to {samples[:,0].max()}")
    print(f"  R range: {samples[:,1].min()} to {samples[:,1].max()}")
    print(f"  L RMS: {np.sqrt(np.mean(samples[:,0].astype(float)**2)):.1f}")

    # Estimate frequency
    l_samples = samples[:, 0]
    zero_crossings = np.where(np.diff(np.sign(l_samples)))[0]
    if len(zero_crossings) > 2:
        avg_period = np.mean(np.diff(zero_crossings)) * 2
        measured_freq = 44100 / avg_period
        print(f"  Measured frequency: {measured_freq:.1f} Hz (expected ~261.6 Hz)")

    # Save wav
    try:
        from scipy.io import wavfile
        max_val = max(abs(samples.min()), abs(samples.max()), 1)
        normalized = (samples / max_val * 32767).astype(np.int16)
        wavfile.write('/tmp/sam_organ.wav', 44100, normalized)
        print(f"\nSaved to /tmp/sam_organ.wav")
    except ImportError:
        pass

    return samples


# =============================================================================
# Testing / Demo
# =============================================================================

def test_basic(rom_path: Optional[str] = None, prog_addr: int = 0x844C):
    """Basic functionality test using a ROM program.

    Args:
        rom_path: Path to MS4 ROM (default: standard location)
        prog_addr: Program address in ROM (default: 0x844C = dorgan5)
    """
    print("SAM Control Test")
    print("================")

    rom_data = load_ms4_rom(rom_path)
    if not rom_data:
        print("ERROR: Cannot load ROM, falling back to simple sine")
        test_simple_sine()
        return

    # Create controller with ROM (for envelope tables)
    ctrl = SAMControl(rom_data)
    print(f"Created SAMControl")
    print(f"Initial state:\n{ctrl.get_state_summary()}")

    # Parse program from ROM
    prog = parse_program(rom_data, prog_addr)
    print(f"\nLoading program: {prog.name}")
    print(f"  ROM addr: 0x{prog.rom_addr or 0:04X}")
    print(f"  Flags: 0x{prog.flags:02X} (slots={prog.flags & 0x0F})")
    print(f"  Handlers: {len(prog.dram_handlers)}")

    # Trigger a note
    ctrl.note_on(channel=0, note=60, velocity=100, prog=prog)
    print(f"\nAfter note_on(60, 100):\n{ctrl.get_state_summary()}")

    # Check D-RAM
    slot = 0
    base = slot * 16
    print(f"\nD-RAM slot {slot}:")
    for i in range(16):
        val = ctrl.sam.state.dram[base + i]
        print(f"  [{i:2d}] = 0x{val:05X}")

    # Generate a few samples
    print("\nGenerating 1000 samples...")
    samples = ctrl.generate(1000)
    print(f"  Max L: {samples[:, 0].max()}")
    print(f"  Max R: {samples[:, 1].max()}")

    # Release note
    ctrl.note_off(channel=0, note=60)
    print(f"\nAfter note_off:\n{ctrl.get_state_summary()}")

    # Generate more to see release
    samples = ctrl.generate(5000)
    print(f"After 5000 more samples:\n{ctrl.get_state_summary()}")

    print("\nTest complete!")


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1:
        if sys.argv[1] == 'sine':
            test_simple_sine()
        elif sys.argv[1] == 'organ':
            addr = int(sys.argv[2], 16) if len(sys.argv) > 2 else 0x844C
            test_organ(prog_addr=addr)
        elif sys.argv[1] == 'rom':
            addr = int(sys.argv[2], 16) if len(sys.argv) > 2 else 0x844C
            test_rom_program(prog_addr=addr)
        else:
            print(f"Unknown test: {sys.argv[1]}")
            print("Available: sine, organ, rom")
    else:
        test_basic()
