#!/usr/bin/env python3
"""
SAM8905 Program Compiler

Compiles human-readable sound program descriptions into binary data
compatible with MS4/Keyfox10 firmware.

Components:
- DRAM stream handlers (PitchHandler, AmplitudeHandler, etc.)
- A-RAM algorithm assembly (via sam8905_assembler.py)
- Voice init / modulator configuration
- Envelope generators
- Complete program binary generation

Usage:
    from program_compiler import CompiledProgram, Envelope, VoiceInit
    from program_compiler import PitchHandler, AmplitudeHandler, XferHandler

    prog = CompiledProgram(
        name="TESTSINE",
        flags=0x01,
        aram_asm='''
            PHI=1
            DPHI=0
            RM PHI, <WA,WPHI,WSP>
            RM DPHI, <WB>
            ...
            FIN
        ''',
        modulators=[Modulator(lsign=True)],
        envelopes=[Envelope.organ()],
        dram_handlers=[
            PitchHandler(slot=0, note_offset=0xF4),
            SlotNopHandler(slot=1),
            AmplitudeHandler(slot=5, amplitude=0x7F),
            XferHandler(slot=6, mix_l=7, mix_r=7),
            OutputHandler(),
        ]
    )

    binary = prog.compile_to_binary(base_addr=0x8000)
"""

from dataclasses import dataclass, field
from typing import List, Optional, Any, Dict, Union

import yaml


class _FlowList(list):
    """List subclass that PyYAML renders in flow style (inline)."""
    pass


yaml.add_representer(_FlowList, lambda dumper, data:
    dumper.represent_sequence('tag:yaml.org,2002:seq', data, flow_style=True))

from ..core.assembler import SAM8905Assembler
from .dram_stream import (
    PitchHandler,
    AmplitudeHandler,
    XferHandler,
    SlotNopHandler,
    OutputHandler,
    compile_dram_stream,
    _dc_to_dict,
    _dc_from_dict,
    handler_to_dict,
    handler_from_dict,
)


# =============================================================================
# Envelope Generators
# =============================================================================

@dataclass
class EnvelopeSegment:
    """
    Single envelope segment (3 bytes).

    Format:
        Byte 0: target amplitude (0-127)
        Byte 1: bits 7:3 = rate (1-31), bits 2:0 = action
        Byte 2: reserved (usually 0x00, but preserved for round-trip)

    Actions:
        0 = advance to next segment
        2 = sustain (hold until key-off)
        3 = stop (envelope complete)
        4 = loop start
    """
    target: int = 127      # Target amplitude 0-127
    rate: int = 15         # Rate to reach target 1-31
    action: int = 0        # 0=next, 2=sustain, 3=stop, 4=loop
    unknown: int = 0       # Byte 2: TODO investigate - usually 0x00 but not always

    def encode(self) -> bytes:
        rate_action = ((self.rate & 0x1F) << 3) | (self.action & 0x07)
        return bytes([self.target & 0xFF, rate_action, self.unknown & 0xFF])

    def to_dict(self) -> Dict[str, Any]:
        return _dc_to_dict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'EnvelopeSegment':
        return _dc_from_dict(cls, d)


@dataclass
class Envelope:
    """
    Complete envelope generator (multiple segments).

    Each segment is 3 bytes. The envelope terminates when a segment
    with action=3 (stop) is reached.
    """
    segments: List[EnvelopeSegment] = field(default_factory=list)
    rom_addr: Optional[int] = None  # ROM address where this was parsed from

    def encode(self) -> bytes:
        result = b''
        for seg in self.segments:
            result += seg.encode()
        return result

    @classmethod
    def adsr(cls, attack_rate: int = 15, decay_rate: int = 10,
             sustain_level: int = 80, release_rate: int = 8) -> 'Envelope':
        """
        Create standard ADSR envelope.

        Args:
            attack_rate: Rate for attack phase (1-31, higher=faster)
            decay_rate: Rate for decay phase (1-31)
            sustain_level: Sustain amplitude (0-127)
            release_rate: Rate for release phase (1-31)
        """
        return cls(segments=[
            EnvelopeSegment(target=127, rate=attack_rate, action=0),
            EnvelopeSegment(target=sustain_level, rate=decay_rate, action=2),
            EnvelopeSegment(target=0, rate=release_rate, action=3),
        ])

    @classmethod
    def organ(cls) -> 'Envelope':
        """
        Organ-style envelope (instant attack, sustain, instant release).
        """
        return cls(segments=[
            EnvelopeSegment(target=127, rate=31, action=2),  # Instant attack, sustain
            EnvelopeSegment(target=0, rate=31, action=3),    # Instant release
        ])

    @classmethod
    def percussive(cls, attack_rate: int = 31, decay_rate: int = 8) -> 'Envelope':
        """
        Percussive envelope (instant attack, decay to zero).
        """
        return cls(segments=[
            EnvelopeSegment(target=127, rate=attack_rate, action=0),
            EnvelopeSegment(target=0, rate=decay_rate, action=3),
        ])

    @classmethod
    def pad(cls, attack_rate: int = 5, release_rate: int = 5) -> 'Envelope':
        """
        Pad envelope (slow attack, sustain, slow release).
        """
        return cls(segments=[
            EnvelopeSegment(target=127, rate=attack_rate, action=2),
            EnvelopeSegment(target=0, rate=release_rate, action=3),
        ])

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {}
        if self.segments:
            d['segments'] = [s.to_dict() for s in self.segments]
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'Envelope':
        segments = [EnvelopeSegment.from_dict(s) for s in d.get('segments', [])]
        return cls(segments=segments)


# =============================================================================
# Modulator Configuration (LFO/Envelope)
# =============================================================================

@dataclass
class Modulator:
    """
    Modulator data (12 bytes) - LFO/envelope configuration.

    Located at pointers in program header offset 15+.
    Editor manual calls these "Modulators" (SCREEN 3).

    Format (from Ghidra analysis of voice_init_copy_and_envelope @ CODE:AB73
    and periodic_voice_update @ CODE:9BA7):

        Bytes 0-6: Copied to XRAM slot
            [0-1]: env_ptr - Envelope segment table pointer (LE)
            [2]: ctrl - Control flags:
                 bit7 (0x80): ENV - envelope processing enable
                 bit6 (0x40): LSIGN - level sign (ORs 0x80 into slot[0xC])
                 bit5 (0x20): FREERUN - free run mode (skips sustain)
                 bit4 (0x10): NOSUS - no sustain flag
                 bit3 (0x08): RESET - affects slot[8:9] clearing
                 bits2:0: LFO_WAVE - waveform select:
                          0,5,6,7 = Sine (table lookup)
                          1 = Ramp up
                          2 = Ramp down (inverted)
                          3 = Square
                          4 = S&H (LFSR noise)
            [3]: flags2 - Additional flags:
                 bit7 (0x80): VEL - velocity to output scaling
                 bit6 (0x40): GLFO - global LFO to output modulation
                 bits5:0: unused (always 0x00 in MS4 ROM)
            [4]: attack - Envelope attack/sustain parameter (LFO attack)
            [5]: depth - LFO depth / modulation amount
            [6]: rate - LFO rate (shifted left 2 to slot[10:11])

        Bytes 7-11: Read in-place for velocity modulation
            [7]: vel_level - Velocity-to-level modifier (signed)
            [8]: (skipped - never read by firmware)
            [9]: vel_mod_depth - Velocity mod amount for slot[5]
            [10]: vel_mod_attack - Velocity mod amount for slot[4]
            [11]: kbd_curves - keyboard curve indices:
                  bits7:4 = LFO Kbd curve (index into 48-byte tables)
                  bits2:0 = EG Kbd curve (index for kbd_scaling_lookup)

    Note: Bytes 3, 7-11 are all zeros in MS4 ROM - the sounds don't use velocity
          modulation or keyboard tracking features, even though firmware supports them.

    FIXME: These UI parameters (Screen 3) must be in the 12-byte modulator but
           location not yet identified. MS4 programs don't use them so can't verify
           from ROM - need samSOUND .SND files that use these features:
        - LFO delay (could be in byte[3] bits 5:0 or byte[8])
        - Kbd to EG rates (flag)
        - Kbd to LFO speed (flag)
        - Kbd to LFO attack (flag)
           Candidates: byte[3] bits 5:0 (copied to slot[3], used by periodic_voice_update)
                       byte[8] (marked skipped but may be read elsewhere)
                       byte[11] bit 3 (gap between EG curve bits 2:0 and LFO curve bits 7:4)

    See WIP_samsound_editor_ui.md Screen 3 for UI reference.
    """
    env_ptr: int = 0         # Envelope table pointer (calculated during layout)
    # ctrl byte[2] flags
    env_enable: bool = False # ctrl bit7: ENV - envelope processing enable
    lsign: bool = True       # ctrl bit6: LSIGN - level sign (usually set)
    freerun: bool = False    # ctrl bit5: FREERUN - free run mode (skips sustain)
    nosustain: bool = False  # ctrl bit4: NOSUS - no sustain
    reset: bool = False      # ctrl bit3: RESET - affects slot[8:9] clearing
    lfo_wave: int = 0        # ctrl bits2:0: LFO waveform (0=Sin,1=RampUp,2=RampDn,3=Sqr,4=S&H)
    # flags2 byte[3]
    vel_output: bool = False # flags2 bit7: VEL - velocity to output scaling
    glfo_output: bool = False # flags2 bit6: GLFO - global LFO to output
    # Envelope/LFO parameters
    attack: int = 0          # LFO attack (byte[4])
    depth: int = 0           # LFO depth (byte[5], 0 = no LFO)
    rate: int = 0            # LFO rate (byte[6])
    # Velocity modulation (usually all zeros in MS4)
    vel_level: int = 0       # Velocity-to-level modifier (byte[7])
    unknown8: int = 0        # byte[8]: skipped by MS4 firmware, may be used in newer versions
    vel_mod_depth: int = 0   # Velocity mod for depth (byte[9])
    vel_mod_attack: int = 0  # Velocity mod for attack (byte[10])
    # Keyboard curves (byte[11])
    eg_kbd_curve: int = 0    # bits2:0: EG Kbd curve index (for kbd_scaling_lookup)
    lfo_kbd_curve: int = 0   # bits7:4: LFO Kbd curve index
    rom_addr: Optional[int] = None  # ROM address where this was parsed from

    def encode(self) -> bytes:
        # Build ctrl byte[2]
        ctrl = self.lfo_wave & 0x07
        if self.reset:
            ctrl |= 0x08
        if self.nosustain:
            ctrl |= 0x10
        if self.freerun:
            ctrl |= 0x20
        if self.lsign:
            ctrl |= 0x40
        if self.env_enable:
            ctrl |= 0x80

        # Build flags2 byte[3]
        flags2 = 0
        if self.glfo_output:
            flags2 |= 0x40
        if self.vel_output:
            flags2 |= 0x80

        # Build kbd_curves byte[11]
        kbd_curves = (self.eg_kbd_curve & 0x07) | ((self.lfo_kbd_curve & 0x0F) << 4)

        return bytes([
            self.env_ptr & 0xFF,
            (self.env_ptr >> 8) & 0xFF,
            ctrl,
            flags2,
            self.attack,
            self.depth,
            self.rate,
            self.vel_level,
            self.unknown8,
            self.vel_mod_depth,
            self.vel_mod_attack,
            kbd_curves,
        ])

    def to_dict(self) -> Dict[str, Any]:
        return _dc_to_dict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'Modulator':
        return _dc_from_dict(cls, d)


# =============================================================================
# Keyboard Scaling
# =============================================================================

@dataclass
class KbdScaling:
    """
    Keyboard scaling entry (3 bytes at program offset 12-14) plus table data.

    Provides per-note amplitude adjustment via velocity_curve_lookup.

    Header format (3 bytes):
        Byte 0: table_count - number of 48-byte scaling tables (0-4)
        Bytes 1-2: tables_ptr - pointer to scaling tables (little-endian)

    Table format (48 bytes each):
        - 48 entries covering MIDI notes 12-107 (2 semitones per entry)
        - Values are subtracted from amplitude (0 = no change, higher = quieter)

    When table_count=0, firmware uses fallback table at ROM 0x9431.
    """
    table_count: int = 0
    tables_ptr: int = 0
    tables: List[bytes] = field(default_factory=list)  # Actual 48-byte table data
    rom_addr: Optional[int] = None  # ROM address of tables (same as tables_ptr when parsed)

    def encode(self) -> bytes:
        """Encode header bytes (3 bytes). Use encode_tables() for table data."""
        return bytes([
            self.table_count & 0xFF,
            self.tables_ptr & 0xFF,
            (self.tables_ptr >> 8) & 0xFF,
        ])

    def encode_tables(self) -> bytes:
        """Encode all keyboard scaling tables (48 bytes each)."""
        result = b''
        for table in self.tables:
            if len(table) != 48:
                raise ValueError(f"Keyboard scaling table must be 48 bytes, got {len(table)}")
            result += table
        return result

    def tables_size(self) -> int:
        """Total size of table data in bytes."""
        return len(self.tables) * 48

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {}
        if self.table_count != 0:
            d['table_count'] = self.table_count
        if self.tables_ptr != 0:
            d['tables_ptr'] = self.tables_ptr
        if self.tables:
            d['tables'] = [t.hex(' ') for t in self.tables]
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'KbdScaling':
        tables = [bytes.fromhex(t.replace(' ', '')) for t in d.get('tables', [])]
        return cls(
            table_count=d.get('table_count', 0),
            tables_ptr=d.get('tables_ptr', 0),
            tables=tables,
        )


# =============================================================================
# Multi-Zone Program Linkage
# =============================================================================

@dataclass
class ZoneConfig:
    """
    Zone configuration for multi-zone programs (keyboard splits).

    MS4 firmware uses two parallel tables:
    - Split point table at 0xC8E3: 66 configs × 16 bytes (note thresholds)
    - Sub-program index table at 0xCE33: 66 configs × 16 bytes (program indices)

    Algorithm (in handle_note_on_off CODE:B75F):
    1. Get zone config index from INTMEM[0x57 + channel]
    2. If 0xFF, skip zone processing (simple programs)
    3. Loop through split points to find zone where note < split_point[zone]
    4. Look up sub-program global index from subprog_indices[zone]
    5. Use that index to get program address

    Each config supports up to 16 zones, unused zones have split_point=0xFF.
    """
    config_index: int = 0                        # Index in zone config tables (0-65)
    split_points: List[int] = field(default_factory=lambda: [0xFF] * 16)
    subprog_indices: List[int] = field(default_factory=lambda: [0] * 16)

    def encode_split_points(self) -> bytes:
        """Encode split point table entry (16 bytes)."""
        if len(self.split_points) != 16:
            raise ValueError(f"Split points must have 16 entries, got {len(self.split_points)}")
        return bytes(self.split_points)

    def encode_subprog_indices(self) -> bytes:
        """Encode sub-program index table entry (16 bytes)."""
        if len(self.subprog_indices) != 16:
            raise ValueError(f"Subprog indices must have 16 entries, got {len(self.subprog_indices)}")
        return bytes(self.subprog_indices)

    def zone_count(self) -> int:
        """Return number of active zones (non-0xFF split points)."""
        count = 0
        for sp in self.split_points:
            if sp == 0xFF:
                break
            count += 1
        return count + 1  # +1 for the final zone (>= last split point)

    def get_zone_for_note(self, note: int) -> int:
        """Return zone index for a MIDI note."""
        for i, sp in enumerate(self.split_points):
            if sp == 0xFF or note < sp:
                return i
        return len(self.split_points) - 1


@dataclass
class ZoneLinkageTables:
    """
    Complete zone linkage tables for all program configs.

    MS4_05 has 66 zone configs (one per multi program 0-65).
    Simple programs (66+) use zone config index 0xFF (skip zone processing).
    """
    split_point_table_addr: int = 0xC8E3   # ROM address of split point table
    subprog_index_table_addr: int = 0xCE33 # ROM address of sub-program index table
    configs: List[ZoneConfig] = field(default_factory=list)

    def encode_split_point_table(self) -> bytes:
        """Encode complete split point table."""
        result = b''
        for cfg in self.configs:
            result += cfg.encode_split_points()
        return result

    def encode_subprog_index_table(self) -> bytes:
        """Encode complete sub-program index table."""
        result = b''
        for cfg in self.configs:
            result += cfg.encode_subprog_indices()
        return result


# =============================================================================
# Complete Program Compiler
# =============================================================================

@dataclass
class CompiledProgram:
    """
    Complete compiled program with all components.

    A program consists of:
    - Header (17 bytes): name, flags, pointers
    - Modulator pointer list (2 bytes each, NULL-terminated)
    - D-RAM stream (variable): handler configuration
    - Modulator data (12 bytes each): LFO/envelope config
    - Envelope tables (3 bytes per segment): amplitude contours
    - A-RAM algorithm (64 bytes): DSP instructions (usually shared)
    """
    name: str
    flags: int = 0x01                              # bit7=complex_init, bits3:0=slot_count
    aram_asm: Optional[str] = None                 # A-RAM assembly source
    aram_words: Optional[List[int]] = None         # Pre-assembled A-RAM words
    aram_ptr: int = 0                              # A-RAM pointer (set externally or calculated)
    kbd_scaling: KbdScaling = field(default_factory=KbdScaling)
    modulators: List[Modulator] = field(default_factory=list)
    envelopes: List[Envelope] = field(default_factory=list)
    dram_handlers: List = field(default_factory=list)
    rom_addr: Optional[int] = None                 # ROM address where this was parsed from

    # Calculated during layout
    _modulator_ptrs: List[int] = field(default_factory=list)
    _envelope_ptrs: List[int] = field(default_factory=list)
    _dram_stream: bytes = b''
    _total_size: int = 0

    def compile(self, base_addr: int = 0x8000) -> Dict[str, Any]:
        """
        Compile program and calculate memory layout.

        Args:
            base_addr: Starting address for program in ROM

        Returns:
            Dict with compiled components and layout info
        """
        # Compile A-RAM if source provided
        if self.aram_asm:
            asm = SAM8905Assembler(algorithm_size=32)
            words, errors = asm.assemble(self.aram_asm)
            if errors:
                raise ValueError(f"A-RAM assembly errors: {errors}")
            self.aram_words = words
        elif self.aram_words is None:
            self.aram_words = [0x7FFF] * 32  # NOP fill

        # Compile DRAM stream
        self._dram_stream = compile_dram_stream(self.dram_handlers)

        # Calculate layout
        addr = base_addr

        # Header (17 bytes)
        header_start = addr
        addr += 17

        # Modulator pointer list (after first pointer in header)
        # First modulator ptr is at offset 15-16 in header
        # Additional pointers follow, NULL-terminated
        modulator_list_start = addr
        if len(self.modulators) > 1:
            addr += (len(self.modulators) - 1) * 2  # Additional pointers
        addr += 2  # NULL terminator

        # D-RAM stream
        dram_stream_start = addr
        addr += len(self._dram_stream)

        # Modulator data (12 bytes each)
        modulator_data_start = addr
        self._modulator_ptrs = []
        for i in range(len(self.modulators)):
            self._modulator_ptrs.append(addr)
            addr += 12

        # Envelope tables
        self._envelope_ptrs = []
        for i, env in enumerate(self.envelopes):
            self._envelope_ptrs.append(addr)
            # Update corresponding voice init to point here
            if i < len(self.modulators):
                self.modulators[i].env_ptr = addr
            addr += len(env.encode())

        self._total_size = addr - base_addr

        return {
            'base_addr': base_addr,
            'total_size': self._total_size,
            'header_start': header_start,
            'modulator_list_start': modulator_list_start,
            'dram_stream_start': dram_stream_start,
            'modulator_data_start': modulator_data_start,
            'modulator_ptrs': self._modulator_ptrs,
            'envelope_ptrs': self._envelope_ptrs,
            'aram_words': self.aram_words,
            'dram_stream': self._dram_stream,
        }

    def get_header_bytes(self) -> bytes:
        """Generate 17-byte program header."""
        name_bytes = self.name.encode('ascii')[:8].ljust(8)

        # First modulator pointer (or 0 if none)
        first_mod_ptr = self._modulator_ptrs[0] if self._modulator_ptrs else 0

        header = bytes([
            *name_bytes,                            # 0-7: name
            0x00,                                   # 8: null terminator
            self.flags,                             # 9: flags
            self.aram_ptr & 0xFF,                   # 10: A-RAM ptr low
            (self.aram_ptr >> 8) & 0xFF,            # 11: A-RAM ptr high
            *self.kbd_scaling.encode(),             # 12-14: keyboard scaling
            first_mod_ptr & 0xFF,                   # 15: first modulator ptr low
            (first_mod_ptr >> 8) & 0xFF,            # 16: first modulator ptr high
        ])
        return header

    def get_modulator_list_bytes(self) -> bytes:
        """Generate modulator pointer list (additional pointers + NULL terminator)."""
        result = b''
        # Additional modulator pointers (skip first, it's in header)
        for ptr in self._modulator_ptrs[1:]:
            result += bytes([ptr & 0xFF, (ptr >> 8) & 0xFF])
        # NULL terminator
        result += bytes([0x00, 0x00])
        return result

    def get_modulator_data_bytes(self) -> bytes:
        """Generate all modulator data (12 bytes each)."""
        result = b''
        for vi in self.modulators:
            result += vi.encode()
        return result

    def get_envelope_bytes(self) -> bytes:
        """Generate all envelope tables."""
        result = b''
        for env in self.envelopes:
            result += env.encode()
        return result

    def compile_to_binary(self, base_addr: int = 0x8000) -> bytes:
        """
        Compile complete program to binary blob.

        Args:
            base_addr: Starting address for program in ROM

        Returns:
            Complete binary data for the program
        """
        self.compile(base_addr)

        result = b''
        result += self.get_header_bytes()
        result += self.get_modulator_list_bytes()
        result += self._dram_stream
        result += self.get_modulator_data_bytes()
        result += self.get_envelope_bytes()

        return result

    def compile_aram_to_binary(self) -> bytes:
        """
        Compile A-RAM algorithm to binary (64 bytes, little-endian).

        This is typically stored separately from the program data
        and shared between multiple programs.
        """
        if self.aram_words is None:
            if self.aram_asm:
                asm = SAM8905Assembler(algorithm_size=32)
                words, errors = asm.assemble(self.aram_asm)
                if errors:
                    raise ValueError(f"A-RAM assembly errors: {errors}")
                self.aram_words = words
            else:
                self.aram_words = [0x7FFF] * 32

        result = b''
        for word in self.aram_words:
            result += bytes([word & 0xFF, (word >> 8) & 0xFF])
        return result

    def print_layout(self):
        """Print human-readable layout summary."""
        print(f"Program: {self.name}")
        print(f"  Flags: 0x{self.flags:02X} (slots={self.flags & 0x0F})")
        print(f"  Total size: {self._total_size} bytes")
        print(f"  A-RAM ptr: 0x{self.aram_ptr:04X}")
        print(f"  Modulators: {len(self.modulators)}")
        for i, ptr in enumerate(self._modulator_ptrs):
            vi = self.modulators[i]
            print(f"    [{i}] ptr=0x{ptr:04X}, env_ptr=0x{vi.env_ptr:04X}, "
                  f"depth={vi.depth}, rate={vi.rate}")
        print(f"  Envelopes: {len(self.envelopes)}")
        for i, ptr in enumerate(self._envelope_ptrs):
            env = self.envelopes[i]
            print(f"    [{i}] ptr=0x{ptr:04X}, {len(env.segments)} segments")
        print(f"  DRAM stream: {len(self._dram_stream)} bytes")

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dict for YAML export."""
        d: Dict[str, Any] = {'name': self.name}
        if self.flags != 0x01:
            d['flags'] = self.flags
        if self.aram_ptr != 0:
            d['aram_ptr'] = self.aram_ptr
        if self.aram_words:
            d['aram_words'] = [f'0x{w:04X}' for w in self.aram_words]
        if self.kbd_scaling.table_count != 0 or self.kbd_scaling.tables:
            d['kbd_scaling'] = self.kbd_scaling.to_dict()
        if self.modulators:
            d['modulators'] = [m.to_dict() for m in self.modulators]
        if self.envelopes:
            d['envelopes'] = [e.to_dict() for e in self.envelopes]
        if self.dram_handlers:
            d['dram_handlers'] = [handler_to_dict(h) for h in self.dram_handlers]
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'CompiledProgram':
        """Deserialize from dict."""
        kbd_scaling = KbdScaling.from_dict(d['kbd_scaling']) if 'kbd_scaling' in d else KbdScaling()
        modulators = [Modulator.from_dict(m) for m in d.get('modulators', [])]
        envelopes = [Envelope.from_dict(e) for e in d.get('envelopes', [])]
        dram_handlers = [handler_from_dict(h) for h in d.get('dram_handlers', [])]
        return cls(
            name=d['name'],
            flags=d.get('flags', 0x01),
            aram_ptr=d.get('aram_ptr', 0),
            aram_words=[int(w, 16) if isinstance(w, str) else w for w in d['aram_words']] if 'aram_words' in d else None,
            kbd_scaling=kbd_scaling,
            modulators=modulators,
            envelopes=envelopes,
            dram_handlers=dram_handlers,
        )

    def to_yaml(self) -> str:
        """Serialize to YAML string."""
        d = self.to_dict()
        # Wrap aram_words so PyYAML renders it as flow style (compact inline list)
        if 'aram_words' in d:
            d['aram_words'] = _FlowList(d['aram_words'])
        return yaml.dump(d, default_flow_style=False, sort_keys=False)

    @classmethod
    def from_yaml(cls, yaml_str: str) -> 'CompiledProgram':
        """Deserialize from YAML string."""
        d = yaml.safe_load(yaml_str)
        return cls.from_dict(d)


# =============================================================================
# Example / Test
# =============================================================================

if __name__ == '__main__':
    # Example: Simple sine oscillator program
    SINUS_ASM = """
    ; Sinus oscillator
    PHI=1       ; Phase accumulator at D[1]
    DPHI=0      ; Pitch delta at D[0]
    MIX=6       ; Mix bits at D[6]
    AMP=5       ; Amplitude at D[5]

    RM      PHI,    <WA,WPHI,WSP>    ; Load phase, enable internal sine
    RM      DPHI,   <WB>              ; Load pitch delta
    RM      MIX,    <WXY,WSP>         ; Set mix from D[6]
    RM      AMP,    <WXY>             ; Set amplitude from D[5]
    RADD    PHI,    <WM>              ; Update phase accumulator
    RSP                               ; Pipeline delay
    RSP             ,<WACC>           ; Accumulate to output
    FIN
    """

    prog = CompiledProgram(
        name="SINUS",
        flags=0x01,
        aram_asm=SINUS_ASM,
        modulators=[Modulator(lsign=True)],
        envelopes=[Envelope.organ()],
        dram_handlers=[
            PitchHandler(slot=0, note_offset=0xF4),
            SlotNopHandler(slot=1),
            SlotNopHandler(slot=2),
            SlotNopHandler(slot=3),
            SlotNopHandler(slot=4),
            AmplitudeHandler(slot=5, output_sel=True, copy_level=True,
                           amplitude=0x7F, mod_type=True),
            XferHandler(slot=6, mix_enable=True, mix_l=7, mix_r=7),
            OutputHandler(flags=0x80),
        ]
    )

    # Compile
    binary = prog.compile_to_binary(base_addr=0x8000)

    print("Compiled SINUS program:")
    prog.print_layout()
    print()
    print(f"Binary ({len(binary)} bytes):")
    print(f"  {binary.hex(' ')}")
    print()
    print(f"A-RAM ({len(prog.compile_aram_to_binary())} bytes):")
    print(f"  {prog.compile_aram_to_binary()[:32].hex(' ')}...")
