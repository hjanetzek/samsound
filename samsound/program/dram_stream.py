#!/usr/bin/env python3
"""
SAM8905 DRAM Stream Compiler

Compiles DRAM handler descriptions into binary streams compatible with
MS4/Keyfox10 firmware. Used to create sound program configurations.

Handler types:
- PitchHandler (0x08): Pitch/frequency configuration (10 bytes)
- AmplitudeHandler (0x10): Amplitude/envelope configuration (9 bytes)
- XferHandler (0x18): Mix routing (4 bytes)
- SlotNopHandler (0x38): Skip slot (1 byte)
- OutputHandler (0x20): Terminate stream (4 bytes)
"""

from dataclasses import dataclass, fields, MISSING
from typing import List, Dict, Any


# Fields to exclude from YAML serialization (internal/computed)
_YAML_EXCLUDE = {'rom_addr', 'raw_data'}


def _dc_to_dict(obj, exclude: set = frozenset()) -> Dict[str, Any]:
    """Serialize a dataclass to dict, omitting default values and excluded fields."""
    skip = _YAML_EXCLUDE | set(exclude)
    d = {}
    for f in fields(obj):
        if f.name in skip or f.name.startswith('_'):
            continue
        val = getattr(obj, f.name)
        # Determine default
        if f.default is not MISSING:
            default = f.default
        elif f.default_factory is not MISSING:
            default = f.default_factory()
        else:
            default = MISSING
        # Skip if value equals default
        if default is not MISSING and val == default:
            continue
        d[f.name] = val
    return d


def _dc_from_dict(cls, d: Dict[str, Any]):
    """Deserialize a dataclass from dict, using class defaults for missing fields."""
    valid = {f.name for f in fields(cls)}
    kwargs = {k: v for k, v in d.items() if k in valid}
    return cls(**kwargs)


class DramWord:
    """Interprets a 19-bit SAM8905 D-RAM word (from 3 data bytes).

    D-RAM is 19 bits wide. The 3 data bytes form a 24-bit value where
    the upper 5 bits (23:19) are spare (used by handler_00 as decision bits).

    Interpretation depends on context (determined by algorithm slot type):
    - As waveform: bit 17 selects internal vs external, remaining bits are params
    - As mix/amplitude: bits 18:7 form a 12-bit amplitude value
    """

    def __init__(self, b1: int = 0, b2: int = 0, b3: int = 0):
        """Initialize from 3 data bytes (bytes [1],[2],[3] of handler data)."""
        self.b1 = b1  # D-RAM 7:0
        self.b2 = b2  # D-RAM 15:8
        self.b3 = b3  # D-RAM 18:16 (bits 2:0) + spare 23:19 (bits 7:3)

    @classmethod
    def from_bytes(cls, data: bytes) -> 'DramWord':
        """Create from handler data bytes (expects 4 bytes: dispatch + 3 data)."""
        if len(data) >= 4:
            return cls(data[1], data[2], data[3])
        return cls()

    @property
    def word(self) -> int:
        """19-bit D-RAM word value."""
        return self.b1 | (self.b2 << 8) | ((self.b3 & 0x07) << 16)

    @property
    def spare_bits(self) -> int:
        """Upper 5 spare bits (byte[3] bits 7:3)."""
        return (self.b3 >> 3) & 0x1F

    # --- Waveform interpretation ---

    @property
    def is_internal_waveform(self) -> bool:
        """True if internal waveform (sinus/ramp). Bit 17."""
        return bool(self.word & 0x20000)

    @property
    def wf_ramp(self) -> bool:
        """Ramp mode (True) or sinus mode (False). Bit 16."""
        return bool(self.word & 0x10000)

    @property
    def wf_invert(self) -> bool:
        """Inversion flag. Bit 15."""
        return bool(self.word & 0x8000)

    @property
    def wf_sel(self) -> int:
        """Frequency select: 0=2*PHI, 1=const, 2=PHI, 3=PHI/2. Bits 14:13."""
        return (self.word >> 13) & 0x03

    @property
    def wf_zero(self) -> bool:
        """Zero output flag. Bit 12."""
        return bool(self.word & 0x1000)

    @property
    def ext_wave_num(self) -> int:
        """External waveform number. Bits 16:9."""
        return (self.word >> 9) & 0xFF

    def waveform_desc(self) -> str:
        """Human-readable waveform description."""
        if self.is_internal_waveform:
            wave = "Ramp" if self.wf_ramp else "Sinus"
            if self.wf_invert:
                wave = f"-{wave}"
            sel_names = ["2\u00d7PHI", "Const", "PHI", "PHI/2"]
            if self.wf_zero:
                return "Zero"
            return f"{wave} ({sel_names[self.wf_sel]})"
        else:
            return f"Ext#{self.ext_wave_num}"

    # --- Amplitude interpretation ---

    @property
    def amplitude(self) -> int:
        """12-bit amplitude value from D-RAM bits 18:7."""
        return (self.word >> 7) & 0xFFF


@dataclass
class PitchHandler:
    """Handler 0x08: Pitch/frequency configuration (10 bytes)

    Verified byte layout from Ghidra (dram_config_handler_08_freq CODE:adbd):
      [0] dispatch: 0x08 | flags (bits 2:0)
      [1] pitch_detune: signed detune value (samSOUND "Detune", -127..+127 = -1/2..+1/2 tone).
          Applied as: offset = round(detune * (base_pitch >> 3) / 256).
          Uses signed_multiply_chain (CODE:aa52) two-stage multiply.
      [2] note_offset: samSOUND "Detone" - transposition in semitones (12=+1 oct, -24=-2 oct)
      [3] ctrl flags:
          bit7 = ctrl_bend: pitch bend enable. periodic_voice_update (CODE:9F88)
                adds pre-scaled pitch bend from XRAM[0x1194+chan*2] when set.
                pitch_bend_scale_apply (CODE:9AB0) writes there from MIDI pitch bend.
          bit6 = ctrl_wheel: mod wheel × global LFO → pitch enable.
                periodic_voice_update adds ROL(|mod_lfo_output|) × CC#1 sensitivity.
          bit5 = ctrl_port: allow MIDI portamento (CC#5/CC#65) for this voice
          bit3 = ctrl_raw: preserve slot[3] bits 2:0 from previous handler
      [4] modulation routing (stored & 0x7F to slot[4]):
          bits 6:5 = kbd_scaling_curve (0-3): selects keyboard scaling table
              for pitch detune. kbd_scaling_lookup (CODE:b3c5) reads 48-byte
              table (one value per 2 semitones, notes 12-107).
              ROM builtin tables at CODE:9431/9461/9491/94C1.
              Programs can provide custom tables (header offset 12=count, 13-14=ptr).
              INVESTIGATION: kbd_scaling_curve modulates the detune amount by note
              position. Called only when detune != 0 AND portamento disabled.
          bit 4 = lfo_enable: LFO modulation enable (independent flag)
          bit 3 = eg_enable: EG modulation enable (independent flag)
          bits 2:0 = mod_nb: modulator number 0-7 (allows sharing per samSOUND Fig 7)
          NOTE: For PITCH, bits 4:3 are INDEPENDENT enable flags:
            - bit4=0, bit3=0: No modulation (pitch bend/mod wheel still via ctrl byte)
            - bit4=0, bit3=1: EG only (uses eg_mod_depth from slot[5])
            - bit4=1, bit3=0: LFO only (uses lfo_mod_depth from slot[6])
            - bit4=1, bit3=1: EG + LFO (uses both depths)
          This differs from AmplitudeHandler where bit3 is a mode selector (mod_type).
          In samSOUND UI, there are no enable checkboxes for pitch modulation -
          the enables are implicit (set when corresponding Amount is non-zero).
      [5] eg_mod_depth: stored to voice_slot[5], used by periodic_voice_update
          as envelope-to-pitch modulation depth
      [6] lfo_mod_depth: stored to voice_slot[6], used by periodic_voice_update
          as LFO-to-pitch modulation depth
      [7] SKIPPED (double INC DPTR, byte is never read by firmware)
      [8] port_rate: portamento/modulation rate → R5
      [9] port_depth: portamento/modulation depth → R6

    FIXME: Bytes 5-6 were previously interpreted as a 16-bit LE "fine_tune" value.
    Ghidra analysis confirmed they are NOT added to the pitch D-RAM value.
    They are two separate single-byte modulation depth parameters stored in the
    voice slot for runtime use by periodic_voice_update. The field name 'fine_tune'
    is kept for backward compatibility but represents eg_mod_depth | (lfo_mod_depth << 8).

    The initial D-RAM pitch is computed from ROM base frequency tables at
    CODE:92B1/9331/93B1 (19-bit precision), NOT from fine_tune.
    """
    slot: int = 0
    dispatch_flags: int = 0   # Byte 0 bits2:0: TODO investigate sub-flags
    pitch_detune: int = 0     # Byte 1: signed detune (samSOUND "Detune"). ±127 = ±1/2 tone.
    note_offset: int = 0xF4   # Byte 2: samSOUND "Detone" - transposition in semitones. 12=+1 oct, -12=-1 oct.
    ctrl_bend: bool = False   # Byte 3 bit7: pitch bend enable. Firmware adds XRAM[0x1194+chan*2]
                              # (pre-scaled pitch bend from pitch_bend_scale_apply CODE:9AB0).
    ctrl_wheel: bool = False  # Byte 3 bit6: mod wheel → pitch enable (samSOUND "Modul. Wheel")
    ctrl_port: bool = False   # Byte 3 bit5: allow MIDI portamento (CC#5/CC#65) for this voice
    ctrl_raw: bool = False    # Byte 3 bit3: raw mode (preserves slot[3] bits 2:0)
    ctrl_extra: int = 0       # Byte 3 bits4,2:0: INVESTIGATION needed
    # Byte 4: modulation routing (independent of ctrl_bend/ctrl_wheel).
    # DEPRECATED: bend_range was a wrong interpretation — NOT pitch bend range.
    bend_range: int = 0       # Byte 4 bits6:0: DEPRECATED, use sub-fields below instead
    kbd_curve: int = 0        # Byte 4 bits6:5: keyboard scaling curve index (0-3)
    lfo_enable: bool = False  # Byte 4 bit4: LFO modulation enable (uses lfo_mod_depth)
    eg_enable: bool = False   # Byte 4 bit3: EG modulation enable (uses eg_mod_depth)
    mod_nb: int = 0           # Byte 4 bits2:0: modulator number 0-7
    eg_mod_depth: int = 0     # Byte 5: envelope-to-pitch modulation depth (voice_slot[5])
    lfo_mod_depth: int = 0    # Byte 6: LFO-to-pitch modulation depth (voice_slot[6])
    _skipped7: int = 0        # Byte 7: SKIPPED by firmware (double INC DPTR, never read)
    port_rate: int = 0        # Byte 8: portamento rate → R5
    port_depth: int = 0       # Byte 9: portamento depth → R6
    raw_data: bytes = b''     # Original bytes for dev mode display

    def encode(self) -> bytes:
        dispatch = 0x08 | (self.dispatch_flags & 0x07)

        ctrl = self.ctrl_extra & 0x17  # Preserve bits 4,2:0
        if self.ctrl_bend:
            ctrl |= 0x80  # bit7: pitch bend enable
        if self.ctrl_wheel:
            ctrl |= 0x40  # bit6: mod wheel → pitch
        if self.ctrl_port:
            ctrl |= 0x20  # bit5: portamento enable
        if self.ctrl_raw:
            ctrl |= 0x08  # bit3: raw mode

        # Byte 4: modulation routing (same structure always, stored & 0x7F to slot[4])
        # bits 6:5=kbd_curve, bit4=lfo_enable, bit3=eg_enable, bits2:0=mod_nb
        byte4 = ((self.kbd_curve & 0x3) << 5)
        if self.lfo_enable:
            byte4 |= 0x10
        if self.eg_enable:
            byte4 |= 0x08
        byte4 |= self.mod_nb & 0x07

        return bytes([
            dispatch,
            self.pitch_detune & 0xFF,
            self.note_offset & 0xFF,
            ctrl,
            byte4,
            self.eg_mod_depth & 0xFF,
            self.lfo_mod_depth & 0xFF,
            self._skipped7,
            self.port_rate,
            self.port_depth,
        ])

    def to_dict(self) -> Dict[str, Any]:
        return _dc_to_dict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'PitchHandler':
        return _dc_from_dict(cls, d)


@dataclass
class AmplitudeHandler:
    """Handler 0x10: Amplitude/envelope configuration (9 bytes)"""
    slot: int = 5
    output_sel: bool = True    # Dispatch bit0: enable mix output
    copy_level: bool = False   # Dispatch bit1: copy level mode
    phase_inv: bool = False    # Dispatch bit2: amp slope mode (<DA>/<DA_O> in samSOUND). Dual-write: D-RAM[addr]=0, D-RAM[addr-1]=negated_amp
    base_level: int = 0x00     # Byte 1: base level
    amplitude: int = 0x7F      # Byte 2: amplitude (0x7F = max)
    env_enable: bool = False   # Byte 3 bit7: envelope enable
    no_vel_scale: bool = False # Byte 3 bit6: no velocity scaling
    special_mode: bool = False # Byte 3 bit4: special mode
    mod_enable: bool = False   # Byte 3 bit0: modulation enable
    kbd_curve: int = 0         # Byte 4 bits7:5: keyboard curve
    eg_mode: bool = False      # Byte 4 bit4: EG mode
    mod_type: bool = True      # Byte 4 bit3: 0=EG only, 1=LFO+EG (CRITICAL!)
    mod_nb: int = 0            # Byte 4 bits2:0: modulator number 0-7
    sustain: int = 0x00        # Byte 6: sustain level
    velocity_sens: int = 0x00  # Byte 7: velocity sensitivity
    mod_amount: int = 0x7F     # Byte 8: modulation amount
    raw_data: bytes = b''     # Original bytes for dev mode display

    def encode(self) -> bytes:
        dispatch = 0x10
        if self.output_sel:
            dispatch |= 0x01
        if self.copy_level:
            dispatch |= 0x02
        if self.phase_inv:
            dispatch |= 0x04

        env_ctrl = 0
        if self.env_enable:
            env_ctrl |= 0x80
        if self.no_vel_scale:
            env_ctrl |= 0x40
        if self.special_mode:
            env_ctrl |= 0x10
        if self.mod_enable:
            env_ctrl |= 0x01

        attack = (self.kbd_curve & 0x7) << 5
        if self.eg_mode:
            attack |= 0x10
        if self.mod_type:
            attack |= 0x08
        attack |= self.mod_nb & 0x07

        return bytes([
            dispatch, self.base_level, self.amplitude, env_ctrl,
            attack, 0x00, self.sustain, self.velocity_sens, self.mod_amount
        ])

    def to_dict(self) -> Dict[str, Any]:
        return _dc_to_dict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'AmplitudeHandler':
        return _dc_from_dict(cls, d)


@dataclass
class XferHandler:
    """Handler 0x18: XFer - always writes D-RAM (4 bytes)

    Used for amplitude/mix/waveform entries. Always writes to D-RAM.
    D-RAM word is 19 bits; upper 5 bits of 24-bit data are spare.
    """
    slot: int = 6
    mix_enable: bool = True    # Dispatch bit0: byte[1] has mix L/R, store to voice slot for preservation across amp updates
    mix_l: int = 2             # Bits 5:3 of byte[1] (as mix interpretation)
    mix_r: int = 2             # Bits 2:0 of byte[1] (as mix interpretation)
    mix_val_high: int = 0      # Bits 7:6 of byte[1]
    unknown2: int = 0          # Byte 2: D-RAM bits 15:8
    unknown3: int = 0          # Byte 3: D-RAM bits 18:16 + spare 23:19
    raw_data: bytes = b''      # Original bytes for dev mode display

    @property
    def dram(self) -> DramWord:
        """D-RAM word interpretation."""
        if self.raw_data and len(self.raw_data) >= 4:
            return DramWord.from_bytes(self.raw_data)
        return DramWord(
            ((self.mix_val_high & 0x3) << 6) | ((self.mix_l & 0x7) << 3) | (self.mix_r & 0x07),
            self.unknown2, self.unknown3
        )

    def encode(self) -> bytes:
        dispatch = 0x18
        if self.mix_enable:
            dispatch |= 0x01
        mix_val = ((self.mix_val_high & 0x3) << 6) | ((self.mix_l & 0x7) << 3) | (self.mix_r & 0x07)
        return bytes([dispatch, mix_val, self.unknown2, self.unknown3])

    def to_dict(self) -> Dict[str, Any]:
        return _dc_to_dict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'XferHandler':
        return _dc_from_dict(cls, d)


@dataclass
class SlotNopHandler:
    """Handler 0x38: Slot no-op, writes 0x38 as DRAM placeholder (1 byte)"""
    slot: int = 1

    def encode(self) -> bytes:
        return bytes([0x38])

    def to_dict(self) -> Dict[str, Any]:
        return _dc_to_dict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'SlotNopHandler':
        return _dc_from_dict(cls, d)


@dataclass
class OutputHandler:
    """Handler 0x20: Output config, terminates dispatch loop (4 bytes)"""
    flags: int = 0x80
    unknown2: int = 0          # Byte 2: TODO investigate
    unknown3: int = 0          # Byte 3: TODO investigate

    def encode(self) -> bytes:
        return bytes([0x20, self.flags, self.unknown2, self.unknown3])

    def to_dict(self) -> Dict[str, Any]:
        return _dc_to_dict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'OutputHandler':
        return _dc_from_dict(cls, d)


# =============================================================================
# Handler Polymorphic Serialization
# =============================================================================

# Type name ↔ class mapping for YAML serialization
HANDLER_TYPE_MAP = {
    'pitch': PitchHandler,
    'amplitude': AmplitudeHandler,
    'xfer': XferHandler,
    'skip': SlotNopHandler,
    'output': OutputHandler,
}

HANDLER_CLASS_TO_TYPE = {v: k for k, v in HANDLER_TYPE_MAP.items()}


def handler_to_dict(h) -> Dict[str, Any]:
    """Serialize any handler to dict with type discriminator."""
    type_name = HANDLER_CLASS_TO_TYPE.get(type(h))
    if type_name is None:
        raise ValueError(f"Unknown handler type: {type(h).__name__}")
    d = h.to_dict()
    d['type'] = type_name
    return d


def handler_from_dict(d: Dict[str, Any]):
    """Deserialize handler from dict using type discriminator."""
    d = dict(d)  # copy to avoid mutating caller's dict
    type_name = d.pop('type')
    cls = HANDLER_TYPE_MAP.get(type_name)
    if cls is None:
        raise ValueError(f"Unknown handler type: {type_name}")
    return cls.from_dict(d)


def compile_dram_stream(handlers: List) -> bytes:
    """Compile a list of handlers into a DRAM stream."""
    result = b''
    for h in handlers:
        result += h.encode()
    return result


if __name__ == '__main__':
    # Test: recreate dchurch2 stream
    handlers = [
        PitchHandler(slot=0, pitch_detune=0xFC, note_offset=0xF4, ctrl_bend=True, ctrl_port=True),
        SlotNopHandler(slot=1),
        PitchHandler(slot=2, pitch_detune=0x04, note_offset=0xF4, ctrl_bend=True, ctrl_port=True),
        SlotNopHandler(slot=3),
        SlotNopHandler(slot=4),
        AmplitudeHandler(slot=5, output_sel=True, copy_level=True, amplitude=0x7F, mod_type=True),
        XferHandler(slot=6, mix_enable=True, mix_l=2, mix_r=2),
        XferHandler(slot=7, mix_enable=True, mix_l=2, mix_r=2),
        XferHandler(slot=8, mix_enable=True, mix_l=2, mix_r=2),
        XferHandler(slot=9, mix_enable=True, mix_l=2, mix_r=2),
        OutputHandler(flags=0x80),
    ]

    stream = compile_dram_stream(handlers)
    print(f"DRAM stream ({len(stream)} bytes):")
    print(f"  {stream.hex(' ')}")
