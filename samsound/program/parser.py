#!/usr/bin/env python3
"""
SAM8905 Program Parser

Parses ROM program data into compiler dataclasses for round-trip testing.
This is the inverse of program_compiler.py - it reads ROM bytes and produces
CompiledProgram instances that can be re-compiled to identical binary.

Target: MS4_05 ROM (ms4_05_r1_0.bin)

Usage:
    from program_parser import parse_program, parse_all_programs

    rom = open('ms4_05_r1_0.bin', 'rb').read()
    prog = parse_program(rom, 0x926A)  # Parse dpiano27

    # Round-trip test
    binary = prog.compile_to_binary(base_addr=0x926A)
    assert binary == rom[0x926A:0x926A + len(binary)]
"""

from dataclasses import dataclass
from typing import List, Tuple, Optional, Dict, Any

from .dram_stream import (
    DramWord,
    PitchHandler,
    AmplitudeHandler,
    XferHandler,
    SlotNopHandler,
    OutputHandler,
    handler_to_dict,
    handler_from_dict,
    HANDLER_TYPE_MAP,
    HANDLER_CLASS_TO_TYPE,
)
from .compiler import (
    CompiledProgram,
    Modulator,
    Envelope,
    EnvelopeSegment,
    KbdScaling,
    ZoneConfig,
    ZoneLinkageTables,
)


# =============================================================================
# Helper Functions
# =============================================================================

def get_word_le(data: bytes, offset: int) -> int:
    """Read little-endian 16-bit word."""
    return data[offset] | (data[offset + 1] << 8)


def get_word_be(data: bytes, offset: int) -> int:
    """Read big-endian 16-bit word."""
    return (data[offset] << 8) | data[offset + 1]


# =============================================================================
# DRAM Handler Parsing
# =============================================================================

def parse_pitch_handler(stream: bytes, offset: int, slot: int) -> Tuple[PitchHandler, int]:
    """
    Parse handler 0x08 (pitch) from stream.

    Returns (PitchHandler, bytes_consumed).

    Verified via Ghidra (dram_config_handler_08_freq CODE:adbd):
    - Byte 1 = pitch_detune: signed detune (samSOUND "Detune"). ±128 ≈ ±1 semitone.
      Applied as: offset = round(detune * (base_pitch >> 3) / 256).
    - Byte 2 = note_offset (signed, added to MIDI note)
    - Byte 3 = ctrl flags:
        bit7 = ctrl_bend: pitch bend enable. Firmware (CODE:9F88) adds pre-scaled
              pitch bend from XRAM[0x1194+chan*2] written by pitch_bend_scale_apply.
        bit6 = ctrl_wheel: mod wheel × global LFO → pitch enable.
        bit5 = ctrl_port: allow MIDI portamento (CC#5/CC#65) for this voice
        bit3 = ctrl_raw: preserve slot[3] bits 2:0 from previous handler
    - Byte 4 = modulation routing (stored & 0x7F to voice slot[4]).
        bits 6:5 = kbd_scaling_curve (0-3): selects keyboard scaling table for detune.
            kbd_scaling_lookup (CODE:b3c5) applies note-dependent scaling.
        bit 4 = lfo_enable: LFO modulation enable (INDEPENDENT flag, not mode selector)
        bit 3 = eg_enable: EG modulation enable (INDEPENDENT flag)
        bits 2:0 = mod_nb (modulator number 0-7)
      Firmware evidence at CODE:9EE1/9EE5/9EEE confirms bits 4:3 are INDEPENDENT enables,
      unlike AmplitudeHandler where bit 3 is a mode selector (mod_type).
    - Bytes 5-6 = modulation depths (NOT fine tune!), stored to voice_slot[5:6]
      Byte 5 = eg_mod_depth (samSOUND "EG amount")
      Byte 6 = lfo_mod_depth (samSOUND "LFO amount")
      Used by periodic_voice_update, NOT by initial D-RAM pitch computation.
    - Byte 7 = SKIPPED (firmware does double INC DPTR, never reads this byte)
    - Byte 8 = port_rate (portamento rate → R5)
    - Byte 9 = port_depth (portamento depth → R6)

    samSOUND pitch parameters NOT YET MAPPED:
    - Fix Freq, Absol. Detune, Pitch Bend, Kbd Amount, Dyn amount, Touch amount
    """
    b = stream[offset:offset + 10]

    dispatch = b[0]
    ctrl = b[3]
    ctrl_bend = bool(ctrl & 0x80)
    byte4 = b[4]

    handler = PitchHandler(
        slot=slot,
        dispatch_flags=dispatch & 0x07,
        pitch_detune=b[1],  # samSOUND: Detune (-127..+127, -1/2 to +1/2 tone)
        note_offset=b[2],   # samSOUND: Detone (transposition in semitones)
        ctrl_bend=ctrl_bend,
        ctrl_wheel=bool(ctrl & 0x40),  # bit6: mod wheel → pitch
        ctrl_port=bool(ctrl & 0x20),   # bit5: portamento enable
        ctrl_raw=bool(ctrl & 0x08),
        ctrl_extra=ctrl & 0x17,  # bits 4,2:0
        # Byte 4: modulation routing (same layout always, NOT bend_range)
        bend_range=byte4 & 0x7F,  # DEPRECATED: kept for backward compat
        kbd_curve=(byte4 >> 5) & 0x03,  # bits 6:5 = keyboard scaling curve index
        lfo_enable=bool(byte4 & 0x10),  # bit 4: LFO modulation enable
        eg_enable=bool(byte4 & 0x08),   # bit 3: EG modulation enable
        mod_nb=byte4 & 0x07,  # bits 2:0
        eg_mod_depth=b[5],   # samSOUND: EG amount (envelope→pitch depth)
        lfo_mod_depth=b[6],  # samSOUND: LFO amount (LFO→pitch depth)
        _skipped7=b[7],      # Byte 7: SKIPPED by firmware (never read)
        port_rate=b[8],      # samSOUND: TODO investigate (portamento rate?)
        port_depth=b[9],     # samSOUND: TODO investigate (portamento depth?)
        raw_data=bytes(b),
    )
    return handler, 10


def parse_amplitude_handler(stream: bytes, offset: int, slot: int) -> Tuple[AmplitudeHandler, int]:
    """
    Parse handler 0x10 (amplitude) from stream.

    Returns (AmplitudeHandler, bytes_consumed).
    """
    b = stream[offset:offset + 9]

    dispatch = b[0]
    env_ctrl = b[3]
    # FIXME rename to mod_rt
    attack = b[4]

    handler = AmplitudeHandler(
        slot=slot,
        output_sel=bool(dispatch & 0x01),
        copy_level=bool(dispatch & 0x02),
        phase_inv=bool(dispatch & 0x04),
        base_level=b[1],
        amplitude=b[2],
        env_enable=bool(env_ctrl & 0x80),
        no_vel_scale=bool(env_ctrl & 0x40),
        special_mode=bool(env_ctrl & 0x10),
        mod_enable=bool(env_ctrl & 0x01),
        kbd_curve=(attack >> 5) & 0x07,
        eg_mode=bool(attack & 0x10),
        mod_type=bool(attack & 0x08),
        mod_nb=attack & 0x07,
        sustain=b[6],
        velocity_sens=b[7],
        mod_amount=b[8],
        raw_data=bytes(b),
    )
    return handler, 9


def parse_xfer_handler(stream: bytes, offset: int, slot: int) -> Tuple[XferHandler, int]:
    """
    Parse handler 0x18 (mix) from stream.

    Returns (XferHandler, bytes_consumed).
    """
    b = stream[offset:offset + 4]

    dispatch = b[0]
    mix_val = b[1]

    handler = XferHandler(
        slot=slot,
        mix_enable=bool(dispatch & 0x01),
        mix_l=(mix_val >> 3) & 0x07,
        mix_r=mix_val & 0x07,
        mix_val_high=(mix_val >> 6) & 0x03,
        unknown2=b[2],
        unknown3=b[3],
        raw_data=bytes(b),
    )
    return handler, 4


def parse_slot_nop_handler(stream: bytes, offset: int, slot: int) -> Tuple[SlotNopHandler, int]:
    """
    Parse handler 0x38 (slot_nop) from stream.

    Writes 0x38 as DRAM placeholder for this slot (no-op).

    Returns (SlotNopHandler, bytes_consumed).
    """
    return SlotNopHandler(slot=slot), 1


def parse_output_handler(stream: bytes, offset: int, slot: int) -> Tuple[OutputHandler, int]:
    """
    Parse handler 0x20 (output) from stream.

    Output configuration handler that also terminates the dispatch loop.

    Returns (OutputHandler, bytes_consumed).
    """
    b = stream[offset:offset + 4]
    return OutputHandler(flags=b[1], unknown2=b[2], unknown3=b[3]), 4


# Short write handler (0x00) - decision handler for waveform/XFer entries
@dataclass
class XferWrapHandler:
    """Handler 0x00: Decision handler for waveform entries (always 4 bytes in ROM)

    Purpose: Skip capability for internal sinus waveforms at init time.
    The distinction from handler_18 is at INIT time only, not runtime.

    Behavior based on byte[3] bit 7 (spare bit, not part of 19-bit D-RAM):
    - bit 7 = 0: SKIP mode - no D-RAM write needed
    - bit 7 = 1: WRITE mode - falls through to handler_18 for D-RAM write

    ROM usage: dispatch byte always 0x00 (no modulation flags)
    """
    slot: int = 0
    data: bytes = b''

    def encode(self) -> bytes:
        return self.data

    @property
    def dram(self) -> DramWord:
        """D-RAM word interpretation."""
        if len(self.data) >= 4:
            return DramWord.from_bytes(self.data)
        return DramWord()

    @property
    def is_skip_mode(self) -> bool:
        """True if this is skip mode (no D-RAM write, internal sinus via WPHI+WSP)."""
        if len(self.data) >= 4:
            return (self.data[3] & 0xE0) == 0
        return False

    @property
    def is_write_mode(self) -> bool:
        """True if this falls through to handler_18 for D-RAM write (byte[3] bit 7)."""
        if len(self.data) >= 4:
            return bool(self.data[3] & 0x80)
        return False

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {'slot': self.slot}
        if self.data:
            d['data'] = self.data.hex(' ')
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'XferWrapHandler':
        data = b''
        if 'data' in d:
            data = bytes.fromhex(d['data'].replace(' ', ''))
        return cls(slot=d.get('slot', 0), data=data)


# Register XferWrapHandler in the shared type maps
HANDLER_TYPE_MAP['xfer_wrap'] = XferWrapHandler
HANDLER_CLASS_TO_TYPE[XferWrapHandler] = 'xfer_wrap'


def parse_xfer_wrap_handler(stream: bytes, offset: int, slot: int) -> Tuple[XferWrapHandler, int]:
    """
    Parse handler 0x00 (decision handler) from stream.

    Always consumes 4 bytes:
    - Skip mode (byte[3] & 0xE0 == 0): no D-RAM write
    - Fallthrough mode (byte[3] bit 7 set): falls through to handler_18 for D-RAM write

    Returns (XferWrapHandler, bytes_consumed).
    """
    return XferWrapHandler(slot=slot, data=stream[offset:offset + 4]), 4


# Const handler (0x28) - write constant value
@dataclass
class ConstHandler:
    """Handler 0x28: Write constant (1 byte)"""
    slot: int = 0
    value: int = 0x28

    def encode(self) -> bytes:
        return bytes([self.value])


def parse_const_handler(stream: bytes, offset: int, slot: int) -> Tuple[ConstHandler, int]:
    """Parse handler 0x28 (const) from stream."""
    return ConstHandler(slot=slot, value=stream[offset]), 1


# Skip-all handler (0x30) - terminates stream
@dataclass
class SkipAllHandler:
    """Handler 0x30: Skip all remaining slots (1 byte, terminates)"""
    slot: int = 0

    def encode(self) -> bytes:
        return bytes([0x30])




def parse_dram_stream(stream: bytes) -> List:
    """
    Parse entire DRAM stream into list of handler objects.

    Returns list of handler dataclass instances.

    Handler dispatch uses bits 5:3 of dispatch byte:
    - 0x00: decision handler (skip or fallthrough to 0x18)
    - 0x08: pitch
    - 0x10: amplitude
    - 0x18: mix/D-RAM write
    - 0x20: output/terminate
    - 0x28: const
    - 0x30: skip all (terminates)
    - 0x38: slot nop
    """
    handlers = []
    offset = 0
    slot = 0

    while offset < len(stream):
        dispatch = stream[offset]
        handler_type = dispatch & 0x38

        if handler_type == 0x00:
            handler, consumed = parse_xfer_wrap_handler(stream, offset, slot)
        elif handler_type == 0x08:
            handler, consumed = parse_pitch_handler(stream, offset, slot)
        elif handler_type == 0x10:
            handler, consumed = parse_amplitude_handler(stream, offset, slot)
        elif handler_type == 0x18:
            handler, consumed = parse_xfer_handler(stream, offset, slot)
        elif handler_type == 0x20:
            handler, consumed = parse_output_handler(stream, offset, slot)
            handlers.append(handler)
            break  # OutputHandler ends dispatch loop
        elif handler_type == 0x28:
            handler, consumed = parse_const_handler(stream, offset, slot)
        elif handler_type == 0x30:
            handlers.append(SkipAllHandler(slot=slot))
            break  # SkipAllHandler ends dispatch loop
        else:  # 0x38
            handler, consumed = parse_slot_nop_handler(stream, offset, slot)

        handlers.append(handler)
        offset += consumed
        slot += 1

    return handlers


# =============================================================================
# Modulator and Envelope Parsing
# =============================================================================

def parse_modulator(rom: bytes, ptr: int) -> Modulator:
    """
    Parse 12-byte modulator at ptr into Modulator dataclass.

    Modulator structure:
        Bytes 0-1: env_ptr (LE)
        Byte 2: ctrl (bit7=env_enable, bit6=lsign)
        Byte 3: unknown
        Byte 4: attack
        Byte 5: depth
        Byte 6: rate
        Bytes 7-11: velocity modulation params
    """
    if ptr + 12 > len(rom):
        raise ValueError(f"Modulator pointer 0x{ptr:04X} out of range")

    data = rom[ptr:ptr + 12]
    env_ptr = data[0] | (data[1] << 8)
    ctrl = data[2]

    flags2 = data[3]
    return Modulator(
        env_ptr=env_ptr,
        env_enable=bool(ctrl & 0x80),
        lsign=bool(ctrl & 0x40),
        freerun=bool(ctrl & 0x20),
        nosustain=bool(ctrl & 0x10),
        reset=bool(ctrl & 0x08),
        lfo_wave=ctrl & 0x07,
        vel_output=bool(flags2 & 0x80),
        glfo_output=bool(flags2 & 0x40),
        attack=data[4],
        depth=data[5],
        rate=data[6],
        vel_level=data[7],
        unknown8=data[8],
        vel_mod_depth=data[9],
        vel_mod_attack=data[10],
        eg_kbd_curve=data[11] & 0x07,
        lfo_kbd_curve=(data[11] >> 4) & 0x0F,
        rom_addr=ptr,
    )


def parse_envelope(rom: bytes, ptr: int, max_segments: int = 9) -> Envelope:
    """
    Parse envelope table at ptr into Envelope dataclass.

    Envelope segments are 3 bytes each:
        Byte 0: target (0-127)
        Byte 1: bits 7:3 = rate, bits 2:0 = action
        Byte 2: unknown

    Actions: 0=next, 2=sustain, 3=stop, 4=loop
    """
    if ptr == 0 or ptr >= len(rom):
        return Envelope(segments=[], rom_addr=None)

    segments = []
    for i in range(max_segments):
        seg_addr = ptr + i * 3
        if seg_addr + 3 > len(rom):
            break

        target = rom[seg_addr]
        rate_action = rom[seg_addr + 1]
        unknown = rom[seg_addr + 2]
        rate = (rate_action >> 3) & 0x1F
        action = rate_action & 0x07

        segments.append(EnvelopeSegment(
            target=target,
            rate=rate,
            action=action,
            unknown=unknown,
        ))

        if action == 3:  # stop
            break

    return Envelope(segments=segments, rom_addr=ptr)


def parse_kbd_scaling_tables(rom: bytes, ptr: int, count: int) -> List[bytes]:
    """
    Parse keyboard scaling tables (48 bytes each).

    Returns list of 48-byte table data.
    """
    if ptr == 0 or count == 0:
        return []

    tables = []
    for i in range(count):
        table_ptr = ptr + i * 48
        if table_ptr + 48 > len(rom):
            break
        tables.append(rom[table_ptr:table_ptr + 48])

    return tables


# =============================================================================
# Zone Linkage Parsing
# =============================================================================

def parse_zone_config(rom: bytes, split_point_addr: int, subprog_index_addr: int,
                      config_index: int) -> ZoneConfig:
    """
    Parse a single zone config from the split point and sub-program index tables.

    Args:
        rom: ROM data
        split_point_addr: Base address of split point table
        subprog_index_addr: Base address of sub-program index table
        config_index: Index of this config (0-65)

    Returns:
        ZoneConfig with parsed split points and sub-program indices
    """
    sp_offset = split_point_addr + config_index * 16
    idx_offset = subprog_index_addr + config_index * 16

    split_points = list(rom[sp_offset:sp_offset + 16])
    subprog_indices = list(rom[idx_offset:idx_offset + 16])

    return ZoneConfig(
        config_index=config_index,
        split_points=split_points,
        subprog_indices=subprog_indices,
    )


def parse_zone_linkage_tables(rom: bytes, split_point_addr: int = 0xC8E3,
                               subprog_index_addr: int = 0xCE33,
                               num_configs: int = 85) -> ZoneLinkageTables:
    """
    Parse complete zone linkage tables from ROM.

    Args:
        rom: ROM data
        split_point_addr: Base address of split point table (default: MS4 0xC8E3)
        subprog_index_addr: Base address of sub-program index table (default: MS4 0xCE33)
        num_configs: Number of zone configs (default: 85 for MS4)

    Returns:
        ZoneLinkageTables with all zone configs
    """
    configs = []
    for i in range(num_configs):
        cfg = parse_zone_config(rom, split_point_addr, subprog_index_addr, i)
        configs.append(cfg)

    return ZoneLinkageTables(
        split_point_table_addr=split_point_addr,
        subprog_index_table_addr=subprog_index_addr,
        configs=configs,
    )


# =============================================================================
# Program Parsing
# =============================================================================

def scan_dram_stream_end(rom: bytes, start: int) -> int:
    """
    Scan forward to find end of DRAM stream.

    Returns address past last consumed byte.

    Only handler 0x20 (OutputHandler) or 0x30 (SkipAllHandler) ends the stream.
    """
    pos = start

    while pos < len(rom):
        dispatch = rom[pos]
        handler = dispatch & 0x38

        if handler == 0x00:
            pos += 4  # Always 4 bytes (skip or fallthrough mode)
        elif handler == 0x08:
            pos += 10
        elif handler == 0x10:
            pos += 9
        elif handler == 0x18:
            pos += 4
        elif handler == 0x20:
            pos += 4
            break  # OutputHandler ends dispatch loop
        elif handler == 0x28:
            pos += 1
        elif handler == 0x30:
            pos += 1
            break  # SkipAllHandler ends dispatch loop
        else:  # 0x38
            pos += 1

    return pos


def parse_program(rom: bytes, addr: int, parse_envelopes: bool = True) -> CompiledProgram:
    """
    Parse a complete program from ROM into CompiledProgram dataclass.

    Args:
        rom: ROM data bytes
        addr: Program start address
        parse_envelopes: If True, follow envelope pointers and parse segments

    Returns:
        CompiledProgram instance ready for round-trip compilation
    """
    if addr + 17 > len(rom):
        raise ValueError(f"Program address 0x{addr:04X} out of range")

    # Parse header
    name = rom[addr:addr + 8].decode('ascii', errors='replace').rstrip('\x00 ')
    flags = rom[addr + 9]
    aram_ptr = get_word_le(rom, addr + 10)

    # Keyboard scaling (offset 12-14)
    kbd_table_count = rom[addr + 12]
    kbd_tables_ptr = get_word_le(rom, addr + 13)
    kbd_tables = parse_kbd_scaling_tables(rom, kbd_tables_ptr, kbd_table_count)
    kbd_scaling = KbdScaling(
        table_count=kbd_table_count,
        tables_ptr=kbd_tables_ptr,
        tables=kbd_tables,
        rom_addr=kbd_tables_ptr if kbd_tables_ptr != 0 else None,
    )

    # Parse modulator pointer list (offset 15+, NULL-terminated)
    modulators = []
    envelopes = []
    dram_handlers = []

    slot_count = flags & 0x0F

    # Programs with 0 slots (e.g., SILENCE) have no modulator list or DRAM stream
    if slot_count == 0:
        return CompiledProgram(
            name=name,
            flags=flags,
            aram_ptr=aram_ptr,
            aram_words=[],
            kbd_scaling=kbd_scaling,
            modulators=[],
            envelopes=[],
            dram_handlers=[],
        )

    first_mod_ptr = get_word_le(rom, addr + 15)
    dram_stream_offset = 17

    if first_mod_ptr != 0 and first_mod_ptr != 0xFFFF:
        # Parse first modulator
        mod = parse_modulator(rom, first_mod_ptr)
        modulators.append(mod)

        if parse_envelopes and mod.env_ptr != 0:
            env = parse_envelope(rom, mod.env_ptr)
            envelopes.append(env)

        # Additional modulator pointers
        pos = addr + 17
        while pos + 2 <= len(rom):
            mod_ptr = get_word_le(rom, pos)
            if mod_ptr == 0:
                pos += 2
                break

            mod = parse_modulator(rom, mod_ptr)
            modulators.append(mod)

            if parse_envelopes and mod.env_ptr != 0:
                # Check if we already have this envelope
                env_exists = any(e for i, e in enumerate(envelopes)
                               if i < len(modulators) - 1 and
                               modulators[i].env_ptr == mod.env_ptr)
                if not env_exists:
                    env = parse_envelope(rom, mod.env_ptr)
                    envelopes.append(env)

            pos += 2

        dram_stream_offset = pos - addr

    # Parse DRAM stream
    stream_start = addr + dram_stream_offset
    stream_end = scan_dram_stream_end(rom, stream_start)
    stream_bytes = rom[stream_start:stream_end]
    dram_handlers = parse_dram_stream(stream_bytes)

    # Parse A-RAM data (if needed for round-trip)
    aram_words = None
    if aram_ptr != 0 and aram_ptr + 64 <= len(rom):
        aram_words = []
        for i in range(32):
            lo = rom[aram_ptr + i * 2]
            hi = rom[aram_ptr + i * 2 + 1]
            aram_words.append((hi << 8) | lo)

    return CompiledProgram(
        name=name,
        flags=flags,
        aram_ptr=aram_ptr,
        aram_words=aram_words,
        kbd_scaling=kbd_scaling,
        modulators=modulators,
        envelopes=envelopes,
        dram_handlers=dram_handlers,
        rom_addr=addr,
    )


# =============================================================================
# Batch Parsing
# =============================================================================

def parse_programs_from_table(rom: bytes, ptr_table: int, num_programs: int,
                              undefined_addr: int = 0x022E) -> List[Tuple[int, CompiledProgram]]:
    """
    Parse all programs from a pointer table.

    Args:
        rom: ROM data bytes
        ptr_table: Address of program pointer table
        num_programs: Number of entries
        undefined_addr: Address used for undefined programs

    Returns:
        List of (index, CompiledProgram) tuples
    """
    programs = []

    for i in range(num_programs):
        ptr_addr = ptr_table + i * 2
        prog_addr = get_word_be(rom, ptr_addr)

        if prog_addr == undefined_addr or prog_addr >= len(rom):
            continue

        try:
            prog = parse_program(rom, prog_addr)
            programs.append((i, prog))
        except Exception as e:
            print(f"Warning: Failed to parse program {i} at 0x{prog_addr:04X}: {e}")

    return programs


# =============================================================================
# Round-Trip Testing
# =============================================================================

def test_dram_stream_round_trip(rom: bytes, addr: int) -> Tuple[bool, str]:
    """
    Test that DRAM stream parsing and re-encoding produces identical bytes.

    This verifies handler encoding is correct without worrying about
    address layout (which depends on where data is placed in ROM).

    Returns (success, message).
    """
    try:
        prog = parse_program(rom, addr, parse_envelopes=False)

        # Find original DRAM stream in ROM
        # Skip header and modulator pointers
        first_mod_ptr = get_word_le(rom, addr + 15)
        stream_offset = 17

        if first_mod_ptr != 0 and first_mod_ptr != 0xFFFF:
            pos = addr + 17
            while pos + 2 <= len(rom):
                mod_ptr = get_word_le(rom, pos)
                pos += 2
                if mod_ptr == 0:
                    break
            stream_offset = pos - addr

        stream_start = addr + stream_offset
        stream_end = scan_dram_stream_end(rom, stream_start)
        original_stream = rom[stream_start:stream_end]

        # Re-encode parsed handlers
        from dram_stream_compiler import compile_dram_stream
        recompiled_stream = compile_dram_stream(prog.dram_handlers)

        if original_stream != recompiled_stream:
            diff_info = []
            diff_info.append(f"Original ({len(original_stream)} bytes): {original_stream.hex(' ')}")
            diff_info.append(f"Recompiled ({len(recompiled_stream)} bytes): {recompiled_stream.hex(' ')}")

            # Find first difference
            for i in range(min(len(original_stream), len(recompiled_stream))):
                if original_stream[i] != recompiled_stream[i]:
                    diff_info.append(f"First diff at byte {i}: 0x{original_stream[i]:02X} vs 0x{recompiled_stream[i]:02X}")
                    break

            return False, "DRAM stream mismatch:\n" + "\n".join(diff_info)

        return True, f"DRAM stream OK ({len(original_stream)} bytes)"

    except Exception as e:
        import traceback
        return False, f"Error: {e}\n{traceback.format_exc()}"


def test_modulator_round_trip(rom: bytes, mod_ptr: int) -> Tuple[bool, str]:
    """
    Test that modulator parsing and re-encoding produces identical bytes.

    Returns (success, message).
    """
    try:
        original = rom[mod_ptr:mod_ptr + 12]
        mod = parse_modulator(rom, mod_ptr)
        recompiled = mod.encode()

        if original != recompiled:
            return False, f"Modulator mismatch at 0x{mod_ptr:04X}:\n" \
                         f"  Original:   {original.hex(' ')}\n" \
                         f"  Recompiled: {recompiled.hex(' ')}"

        return True, f"Modulator OK at 0x{mod_ptr:04X}"

    except Exception as e:
        return False, f"Error: {e}"


def test_envelope_round_trip(rom: bytes, env_ptr: int) -> Tuple[bool, str]:
    """
    Test that envelope parsing and re-encoding produces identical bytes.

    Returns (success, message).
    """
    try:
        env = parse_envelope(rom, env_ptr)
        if not env.segments:
            return True, f"Empty envelope at 0x{env_ptr:04X}"

        original_len = len(env.segments) * 3
        original = rom[env_ptr:env_ptr + original_len]
        recompiled = env.encode()

        if original != recompiled:
            return False, f"Envelope mismatch at 0x{env_ptr:04X}:\n" \
                         f"  Original:   {original.hex(' ')}\n" \
                         f"  Recompiled: {recompiled.hex(' ')}"

        return True, f"Envelope OK at 0x{env_ptr:04X} ({len(env.segments)} segments)"

    except Exception as e:
        return False, f"Error: {e}"


def test_kbd_scaling_round_trip(rom: bytes, ptr: int, count: int) -> Tuple[bool, str]:
    """
    Test that keyboard scaling table parsing and re-encoding produces identical bytes.

    Returns (success, message).
    """
    try:
        if ptr == 0 or count == 0:
            return True, f"No kbd scaling tables (count={count})"

        total_size = count * 48
        original = rom[ptr:ptr + total_size]
        tables = parse_kbd_scaling_tables(rom, ptr, count)

        if len(tables) != count:
            return False, f"Kbd scaling parse error: expected {count} tables, got {len(tables)}"

        recompiled = b''.join(tables)

        if original != recompiled:
            return False, f"Kbd scaling mismatch at 0x{ptr:04X}:\n" \
                         f"  Original:   {original[:48].hex(' ')}...\n" \
                         f"  Recompiled: {recompiled[:48].hex(' ')}..."

        return True, f"Kbd scaling OK at 0x{ptr:04X} ({count} tables)"

    except Exception as e:
        return False, f"Error: {e}"


def test_aram_round_trip(rom: bytes, ptr: int) -> Tuple[bool, str]:
    """
    Test that A-RAM parsing and re-encoding produces identical bytes.

    Returns (success, message).
    """
    try:
        if ptr == 0 or ptr + 64 > len(rom):
            return True, f"Invalid A-RAM ptr 0x{ptr:04X}"

        original = rom[ptr:ptr + 64]

        # Parse words (little-endian)
        words = []
        for i in range(32):
            lo = rom[ptr + i * 2]
            hi = rom[ptr + i * 2 + 1]
            words.append((hi << 8) | lo)

        # Re-encode
        recompiled = b''
        for w in words:
            recompiled += bytes([w & 0xFF, (w >> 8) & 0xFF])

        if original != recompiled:
            return False, f"A-RAM mismatch at 0x{ptr:04X}"

        return True, f"A-RAM OK at 0x{ptr:04X}"

    except Exception as e:
        return False, f"Error: {e}"


def test_zone_linkage_round_trip(rom: bytes, split_point_addr: int = 0xC8E3,
                                   subprog_index_addr: int = 0xCE33,
                                   num_configs: int = 85) -> Tuple[bool, str]:
    """
    Test that zone linkage table parsing and re-encoding produces identical bytes.

    Returns (success, message).
    """
    try:
        # Parse tables
        linkage = parse_zone_linkage_tables(rom, split_point_addr, subprog_index_addr, num_configs)

        # Compare split point table
        split_size = num_configs * 16
        original_split = rom[split_point_addr:split_point_addr + split_size]
        recompiled_split = linkage.encode_split_point_table()

        if original_split != recompiled_split:
            return False, f"Split point table mismatch at 0x{split_point_addr:04X}"

        # Compare sub-program index table
        idx_size = num_configs * 16
        original_idx = rom[subprog_index_addr:subprog_index_addr + idx_size]
        recompiled_idx = linkage.encode_subprog_index_table()

        if original_idx != recompiled_idx:
            return False, f"Sub-program index table mismatch at 0x{subprog_index_addr:04X}"

        return True, f"Zone linkage OK ({num_configs} configs, {split_size + idx_size} bytes)"

    except Exception as e:
        return False, f"Error: {e}"


def test_all_programs(rom: bytes, ptr_table: int, num_programs: int,
                       undefined_addr: int = 0x022E) -> Tuple[int, int, List[str]]:
    """
    Test round-trip for all programs in a pointer table.

    Returns (passed, failed, error_messages).
    """
    passed = 0
    failed = 0
    errors = []

    tested_modulators = set()
    tested_envelopes = set()
    tested_kbd_scaling = set()
    tested_aram = set()

    for i in range(num_programs):
        ptr_addr = ptr_table + i * 2
        prog_addr = get_word_be(rom, ptr_addr)

        if prog_addr == undefined_addr or prog_addr >= len(rom):
            continue

        try:
            prog = parse_program(rom, prog_addr)

            # Test DRAM stream
            success, msg = test_dram_stream_round_trip(rom, prog_addr)
            if not success:
                errors.append(f"[{i}] {prog.name} DRAM: {msg}")
                failed += 1
            else:
                passed += 1

            # Test modulators (deduplicated by rom_addr)
            for mod in prog.modulators:
                if mod.rom_addr and mod.rom_addr not in tested_modulators:
                    tested_modulators.add(mod.rom_addr)
                    success, msg = test_modulator_round_trip(rom, mod.rom_addr)
                    if not success:
                        errors.append(f"[{i}] {prog.name} modulator: {msg}")
                        failed += 1
                    else:
                        passed += 1

            # Test envelopes (deduplicated by rom_addr)
            for env in prog.envelopes:
                if env.rom_addr and env.rom_addr not in tested_envelopes:
                    tested_envelopes.add(env.rom_addr)
                    success, msg = test_envelope_round_trip(rom, env.rom_addr)
                    if not success:
                        errors.append(f"[{i}] {prog.name} envelope: {msg}")
                        failed += 1
                    else:
                        passed += 1

            # Test keyboard scaling tables (deduplicated by rom_addr)
            kbd = prog.kbd_scaling
            if kbd.rom_addr and kbd.rom_addr not in tested_kbd_scaling:
                tested_kbd_scaling.add(kbd.rom_addr)
                success, msg = test_kbd_scaling_round_trip(rom, kbd.tables_ptr, kbd.table_count)
                if not success:
                    errors.append(f"[{i}] {prog.name} kbd_scaling: {msg}")
                    failed += 1
                else:
                    passed += 1

            # Test A-RAM algorithm (deduplicated by aram_ptr)
            if prog.aram_ptr and prog.aram_ptr not in tested_aram:
                tested_aram.add(prog.aram_ptr)
                success, msg = test_aram_round_trip(rom, prog.aram_ptr)
                if not success:
                    errors.append(f"[{i}] {prog.name} aram: {msg}")
                    failed += 1
                else:
                    passed += 1

        except Exception as e:
            errors.append(f"[{i}] Parse error at 0x{prog_addr:04X}: {e}")
            failed += 1

    return passed, failed, errors


# =============================================================================
# Main / CLI
# =============================================================================

if __name__ == '__main__':
    import sys

    ROM_PATH = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"

    with open(ROM_PATH, 'rb') as f:
        rom = f.read()

    print(f"ROM: {ROM_PATH} ({len(rom)} bytes)")

    # Test parsing a known program (dpiano27 at index 0)
    PROGRAM_PTR_TABLE = 0x0040

    # Get first program address
    prog_addr = get_word_be(rom, PROGRAM_PTR_TABLE)
    print(f"\nParsing program at 0x{prog_addr:04X}...")

    prog = parse_program(rom, prog_addr)

    print(f"\nProgram: {prog.name}")
    print(f"  ROM addr: 0x{prog.rom_addr:04X}")
    print(f"  Flags: 0x{prog.flags:02X}")
    print(f"  A-RAM ptr: 0x{prog.aram_ptr:04X}")
    print(f"  Kbd scaling: {prog.kbd_scaling.table_count} tables at 0x{prog.kbd_scaling.tables_ptr:04X}")
    print(f"  Modulators: {len(prog.modulators)}")
    for i, mod in enumerate(prog.modulators):
        print(f"    [{i}] rom_addr=0x{mod.rom_addr:04X}, env_ptr=0x{mod.env_ptr:04X}, depth={mod.depth}, rate={mod.rate}")
    print(f"  Envelopes: {len(prog.envelopes)}")
    for i, env in enumerate(prog.envelopes):
        rom_str = f"rom_addr=0x{env.rom_addr:04X}" if env.rom_addr else "rom_addr=None"
        print(f"    [{i}] {rom_str}, {len(env.segments)} segments")
    print(f"  DRAM handlers: {len(prog.dram_handlers)}")
    for h in prog.dram_handlers:
        print(f"    {type(h).__name__}: slot={getattr(h, 'slot', '?')}")

    # Test round-trip for DRAM stream
    print("\nTesting DRAM stream round-trip...")
    success, msg = test_dram_stream_round_trip(rom, prog_addr)
    print(f"  {msg}")

    # Test round-trip for modulators
    print("\nTesting modulator round-trip...")
    for mod in prog.modulators:
        if mod.rom_addr:
            success, msg = test_modulator_round_trip(rom, mod.rom_addr)
            print(f"  {msg}")

    # Test round-trip for envelopes
    print("\nTesting envelope round-trip...")
    for env in prog.envelopes:
        if env.rom_addr:
            success, msg = test_envelope_round_trip(rom, env.rom_addr)
            print(f"  {msg}")

    # Batch test with --all flag
    if '--all' in sys.argv:
        print("\n" + "=" * 60)
        print("BATCH TESTING ALL PROGRAMS")
        print("=" * 60)

        PROGRAM_PTR_TABLE = 0x0040
        NUM_PROGRAMS = 247
        UNDEFINED_ADDR = 0x022E

        passed, failed, errors = test_all_programs(
            rom, PROGRAM_PTR_TABLE, NUM_PROGRAMS, UNDEFINED_ADDR
        )

        print(f"\nResults: {passed} passed, {failed} failed")

        if errors:
            print(f"\nErrors ({len(errors)}):")
            for err in errors[:20]:  # Show first 20 errors
                print(f"  {err}")
            if len(errors) > 20:
                print(f"  ... and {len(errors) - 20} more")
