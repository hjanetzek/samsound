# WIP: SAM Control Layer (Python)

Status: Stage 1 complete, Stage 2a done (comparison infrastructure), Stage 2b pending (fix mismatches) (2026-02-09)

## Overview

Python implementation of the SAM8905 control layer that interprets sound program data, manages voice state, handles envelope/modulation processing, and drives `sam_interpreter.py` to generate audio waveforms.

**Goal**: Verify understanding of MS4 program data by generating correct waveforms in Python, independent of the C firmware port.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                        sam_control.py                           │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐   │
│  │ ProgramLoader│  │ VoiceManager │  │ ModulationProcessor  │   │
│  │  - parse()   │  │  - alloc()   │  │  - lfo_update()      │   │
│  │  - dram_cfg()│  │  - free()    │  │  - envelope_update() │   │
│  └──────────────┘  │  - trigger() │  │  - pitch_mod()       │   │
│                    └──────────────┘  │  - amp_mod()         │   │
│                                      └──────────────────────┘   │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                     sam_interpreter.py                          │
│              (DSP execution, waveform generation)               │
└─────────────────────────────────────────────────────────────────┘
```

## Related Files

| File | Description |
|------|-------------|
| `sam8905_interpreter.py` | Core DSP interpreter (A-RAM execution, D-RAM access) |
| `program_parser.py` | ROM program parser → CompiledProgram with handler objects |
| `sam_firmware/` | C port reference for firmware behavior |
| `WIP_ms4_program_extraction.md` | D-RAM config stream format documentation |
| `WIP_sam_firmware_port.md` | C firmware port task list and memory maps |
| `WIP_jupyter_interpreter.md` | Python interpreter design |

## MS4 Firmware Reference (Ghidra port 8195)

Key functions to replicate behavior from:

| Function | Address | Purpose |
|----------|---------|---------|
| `voice_note_init_dram` | CODE:A89B | Main note-on D-RAM setup |
| `dram_param_processor` | CODE:AA9A | Parse program D-RAM stream |
| `dram_config_dispatch` | CODE:AB4C | Dispatch D-RAM config handlers |
| `dram_config_handler_08` | CODE:ADBD | Pitch/frequency setup (10 bytes) |
| `dram_config_handler_10` | CODE:B030 | Amplitude/envelope setup (9 bytes) |
| `periodic_voice_update` | CODE:9BA7 | Timer-driven envelope/modulation |
| `voice_envelope_process` | CODE:A589 | Envelope segment processing |
| `modulation_write_dram` | CODE:9FCD | Apply pitch modulation to D-RAM |
| `dram_slot_amplitude_update` | CODE:A18F | Apply amplitude modulation |
| `dram_slot_portamento_update` | CODE:A33E | Pitch glide processing |
| `global_mod_lfo_update` | CODE:A314 | Global vibrato LFO |

## Data Structures

### Voice State (per-voice, mirrors XRAM page layout)

```python
@dataclass
class VoiceState:
    """Per-voice state (256 bytes in firmware XRAM page)"""
    # LFO/Envelope blocks (0x00-0x6F, 7 blocks × 16 bytes)
    lfo_blocks: List[LFOBlock]  # 7 blocks

    # D-RAM slot mapping (0x70-0x7F)
    dram_slot_map: List[int]  # Up to 16 slot IDs

    # D-RAM modulation state (0x80-0xFF, 8 bytes per slot)
    mod_state: List[ModState]  # Up to 16 slots

    # Voice metadata
    status: int       # 0xFB: voice flags
    channel: int      # 0xFC: MIDI channel
    note: int         # 0xF8: MIDI note number
    velocity: int     # Trigger velocity

    # Linked list
    next_voice: int   # 0xFD: next voice page (0xFF = end)

@dataclass
class LFOBlock:
    """LFO/Envelope state block (16 bytes)"""
    env_ptr: int          # [0-1] Envelope segment table pointer
    ctrl: int             # [2] Control flags (bit7=enable, bits2:0=waveform)
    attack_param: int     # [4] Attack/sustain parameter
    depth_param: int      # [5] Depth/modulation parameter
    level: int            # [6] Current envelope level (0-127)
    output: int           # [7] LFO output value (signed)
    phase: int            # [8-9] Phase accumulator (16-bit)
    rate: int             # [10-11] Rate (16-bit)
    env_ctrl: int         # [12] Envelope control
    env_data: bytes       # [13-15] Current envelope segment

@dataclass
class ModState:
    """D-RAM slot modulation state (8 bytes)"""
    mod_type: int         # [0] 0x08=pitch, 0x10=amplitude, 0x38=skip, bit7=portamento
    dram_addr: int        # [1] D-RAM word address
    base_pitch: int       # [1-3] Base pitch value (19-bit)
    port_rate: int        # [4] Portamento rate
    port_depth: int       # [5] Portamento depth
    ctrl_flags: int       # [6] Control flags
    bend_range: int       # [7] Pitch bend range
    current_pitch: int    # [9-11] Current pitch (for portamento)
    last_mod: int         # [14-15] Last modulation value (change detection)
```

### Program Data (from ms4_programs.py)

```python
# Already defined in ms4_programs.py:
ALGORITHMS = {
    '027A': [0x08EF, ...],  # 32 instruction words
    ...
}

PROGRAMS_027A = [
    {
        'idx': 0,
        'name': 'dpiano27',
        'addr': 0x926A,
        'flags': 0x11,
        'slot_count': 1,
        'kbd_scaling': {...},
        'modulators': [...],
        'dram_stream': [...],
        'dram_init': [...],  # 16 D-RAM words initial values
        'pitch_params': {...},
        'amp_params': {...},
    },
    ...
]
```

## Implementation Strategy

### Phase 1: Program Loading

Port the D-RAM configuration stream decoder to Python:

```python
class ProgramLoader:
    """Load program data and configure D-RAM"""

    def __init__(self, interpreter: SAM8905Interpreter):
        self.sam = interpreter

    def load_program(self, program: dict, slot: int = 0):
        """Load program into SAM interpreter"""
        # 1. Load A-RAM algorithm
        alg_key = self._get_algorithm_key(program)
        aram = ALGORITHMS[alg_key]
        self.sam.load_aram(aram, offset=slot * 32)  # 32 instr per slot

        # 2. Initialize D-RAM from dram_init
        dram_words = program['dram_init']
        self.sam.load_dram(slot, dram_words)

        # 3. Set param15 (algorithm select, idle=0)
        param15 = (slot << 8) & 0x700  # ALG bits
        self.sam.state.dram[slot * 16 + 15] = param15

    def setup_note(self, program: dict, slot: int, note: int, velocity: int):
        """Configure D-RAM for specific note trigger"""
        # Apply pitch from pitch table
        pitch = self._note_to_pitch(note, program['pitch_params'])

        # Write pitch to D-RAM (handler_08 equivalent)
        base = slot * 16
        self.sam.state.dram[base + 0] = pitch  # Or whichever word

        # Apply amplitude with velocity scaling (handler_10 equivalent)
        amp = self._scale_amplitude(program['amp_params'], velocity)
        # Write to appropriate D-RAM word
```

### Phase 2: Voice Management

Simple voice allocation (single voice for initial testing):

```python
class VoiceManager:
    """Manage active voices"""

    def __init__(self, interpreter: SAM8905Interpreter, loader: ProgramLoader):
        self.sam = interpreter
        self.loader = loader
        self.voices: Dict[int, VoiceState] = {}  # slot -> state
        self.free_slots = list(range(16))

    def note_on(self, program: dict, note: int, velocity: int) -> int:
        """Trigger note, return slot ID"""
        if not self.free_slots:
            return -1
        slot = self.free_slots.pop(0)

        # Load program and configure D-RAM
        self.loader.load_program(program, slot)
        self.loader.setup_note(program, slot, note, velocity)

        # Create voice state
        voice = VoiceState(...)
        voice.note = note
        voice.velocity = velocity
        self.voices[slot] = voice

        return slot

    def note_off(self, slot: int):
        """Release voice (start envelope release)"""
        if slot in self.voices:
            self.voices[slot].status |= 0x20  # Release flag
```

### Phase 3: Envelope Processing

Port envelope logic from `voice_envelope_process` (CODE:A589):

```python
class EnvelopeProcessor:
    """Process envelope segments"""

    def __init__(self, rom_data: bytes):
        self.rom = rom_data

    def process_block(self, block: LFOBlock) -> int:
        """Advance envelope, return current level"""
        if not (block.ctrl & 0x80):  # Not enabled
            return block.level

        # Read envelope segment from env_ptr
        seg = self._read_segment(block.env_ptr)

        # Advance toward target
        target = seg[0]
        rate = (seg[1] & 0xF8) >> 3
        action = seg[1] & 0x07

        if block.level < target:
            step = rate if rate > 0 else 1
            block.level = min(target, block.level + step)
        elif block.level > target:
            step = rate if rate > 0 else 1
            block.level = max(target, block.level - step)
        else:
            # At target - check action
            if action == 0:  # Advance to next segment
                block.env_ptr += 3
            elif action == 2:  # Sustain
                pass
            elif action == 3:  # Stop
                block.ctrl &= 0xBF  # Clear enable

        return block.level
```

### Phase 4: LFO and Modulation

Port from `periodic_voice_update` (CODE:9BA7):

```python
class ModulationProcessor:
    """Process LFO waveforms and apply modulation"""

    SINE_TABLE = [...]  # 64-entry sine table from CODE:9833

    def __init__(self):
        self.lfsr = 0x43  # Noise LFSR state

    def process_lfo(self, block: LFOBlock) -> int:
        """Update LFO phase, compute output"""
        if not (block.ctrl & 0xC0):  # Not enabled
            return 0

        # Advance phase
        block.phase = (block.phase + block.rate) & 0xFFFF
        phase_hi = block.phase >> 8

        # Waveform selection
        wf_type = block.ctrl & 0x07
        if wf_type in (0, 5, 6, 7):  # Sine
            idx = (phase_hi >> 1) & 0x3F
            output = self.SINE_TABLE[idx]
        elif wf_type == 1:  # Ramp
            output = phase_hi - 0x80  # Center at 0
        elif wf_type == 2:  # Inverted ramp
            output = 0x80 - phase_hi
        elif wf_type == 3:  # Square
            output = 0x7F if phase_hi & 0x80 else 0x81
        elif wf_type == 4:  # Noise
            self.lfsr = (self.lfsr * 3 + 0x43) & 0xFF
            output = self.lfsr - 0x80

        # Scale by depth
        if block.depth_param:
            output = (output * block.depth_param) >> 7

        block.output = output
        return output

    def apply_pitch_mod(self, mod: ModState, lfo_out: int, pitch_bend: int) -> int:
        """Compute final pitch with modulation"""
        base = mod.base_pitch

        # Add LFO modulation
        if mod.mod_type & 0x18:  # LFO enabled
            mod_value = (lfo_out * mod.ctrl_flags) >> 7
            base += mod_value

        # Add pitch bend
        if pitch_bend != 0:
            bend_cents = (pitch_bend - 8192) * mod.bend_range // 8192
            # Convert cents to pitch offset (approximate)
            base += bend_cents

        return base & 0x7FFFF  # 19-bit clamp
```

### Phase 5: Integration

Main controller that ties everything together:

```python
class SAMControl:
    """High-level SAM control layer"""

    def __init__(self, rom_data: bytes = None):
        self.sam = SAM8905Interpreter()
        self.loader = ProgramLoader(self.sam)
        self.voices = VoiceManager(self.sam, self.loader)
        self.mod = ModulationProcessor()
        self.env = EnvelopeProcessor(rom_data)

        # Global state
        self.mod_wheel = 0
        self.pitch_bend = [8192] * 16  # Per-channel, centered

    def note_on(self, channel: int, note: int, velocity: int, program: dict):
        """Trigger a note"""
        slot = self.voices.note_on(program, note, velocity)
        if slot >= 0:
            # Initialize voice LFO/envelope state from program
            self._init_voice_state(slot, program)

    def note_off(self, channel: int, note: int):
        """Release a note"""
        for slot, voice in self.voices.voices.items():
            if voice.note == note:
                self.voices.note_off(slot)
                break

    def update(self):
        """Periodic update (call at ~90Hz like firmware Timer 1)"""
        for slot, voice in self.voices.voices.items():
            # Update LFO blocks
            for block in voice.lfo_blocks:
                self.mod.process_lfo(block)

            # Update envelope
            for block in voice.lfo_blocks:
                level = self.env.process_block(block)

            # Apply modulation to D-RAM
            for mod in voice.mod_state:
                if mod.mod_type == 0x10:  # Amplitude
                    self._update_amplitude(slot, mod, level)
                elif mod.mod_type & 0x80:  # Portamento
                    self._update_portamento(slot, mod)
                elif mod.mod_type != 0x38:  # Pitch
                    self._update_pitch(slot, mod, voice)

    def generate(self, num_samples: int) -> np.ndarray:
        """Generate audio samples"""
        samples = np.zeros((num_samples, 2), dtype=np.int32)

        update_interval = 44100 // 90  # ~490 samples between updates

        for i in range(num_samples):
            if i % update_interval == 0:
                self.update()

            # Run SAM interpreter for one sample
            l, r = self.sam.execute_frame()
            samples[i] = [l, r]

        return samples
```

## Verification Strategy

### Step 1: Static D-RAM Comparison

Compare D-RAM configuration output against ms4_programs.py `dram_init`:

```python
def test_dram_init():
    ctrl = SAMControl()
    program = PROGRAMS_027A[0]  # dpiano27

    ctrl.loader.load_program(program, slot=0)

    # Compare D-RAM words
    for i in range(16):
        expected = program['dram_init'][i]
        actual = ctrl.sam.state.dram[i]
        assert actual == expected, f"D-RAM[{i}]: expected 0x{expected:05X}, got 0x{actual:05X}"
```

### Step 2: Waveform Comparison

Generate waveforms and compare against known-good output:

```python
def test_simple_tone():
    ctrl = SAMControl()
    program = PROGRAMS_027A[0]  # dpiano27

    ctrl.note_on(0, 60, 100, program)  # Middle C
    samples = ctrl.generate(44100)  # 1 second

    # Basic sanity checks
    assert samples.max() > 0, "No output"
    assert samples.min() < 0, "No negative samples (DC offset?)"

    # FFT to verify fundamental frequency
    # Middle C = 261.63 Hz
```

### Step 3: Ghidra Cross-Reference

Add documentation comments to Ghidra functions as understanding develops:

```python
# Use mcp__ghydra__functions_set_comment to document findings
# For each function analyzed, add:
# - Parameter descriptions
# - Return value meaning
# - D-RAM word effects
# - XRAM offset usage
```

## Key Findings

### Q0.11 Fixed Point Format
The SAM8905 uses signed Q0.11 fixed point throughout:
- 12 bits: 1 sign + 11 fractional
- Range: -2048 to +2047 represents -1.0 to ~+1.0
- 0x7FF = +2047 = max positive (~+1.0)
- 0x800 = -2048 = most negative (-1.0)

### D-RAM Word Format for WXY+WSP
When an instruction uses WXY with WSP modifier, the bus value is parsed:
- bits[18:7] → Y register (12-bit Q0.11 multiplier input)
- bits[5:3] → mix_l (3-bit left output attenuation)
- bits[2:0] → mix_r (3-bit right output attenuation)

### D[15] (param15) Format
- bit 17: (spare)
- bit 11: IDLE flag (1=slot inactive)
- bits 10:8: Algorithm select (0-7)
- bits 7:0: Available for waveform data (can be read with WWF)

### Algorithm 027A D-RAM Layout
From instruction analysis:
- D[0]: Base value for phase calculation
- D[1]: Read for WPHI (phase increment), written by RADD
- D[2]: Read for WPHI+WSP
- D[4], D[10]: Waveform select (amplitude/envelope words)
- D[5]: Multiplier input (WXY), written by RADD
- D[6]: WB input
- D[15]: Waveform + control

## Task List

### Phase 1: Foundation
- [x] Create `sam_control.py` with basic structure
- [x] Implement `ProgramLoader.load_program()` - load A-RAM and D-RAM
- [x] Implement `ProgramLoader.setup_note()` - apply note/velocity to D-RAM
- [x] Add simple sine test (bypasses complex envelope/algorithm issues)
- [x] Implement `ProgramLoader.load_simple_sine()` - minimal working example
- [x] Implement `ProgramLoader.setup_simple_sine_note()` - note trigger
- [ ] Test: load dpiano27 program, verify D-RAM matches `dram_init`
      (Blocked: complex FM algorithms need full dram_stream parsing)

### Phase 2: Voice Management
- [x] Implement `VoiceManager.note_on()` - allocate slot, trigger
- [x] Implement `VoiceManager.note_off()` - mark for release
- [x] Implement basic voice state initialization
- [x] Test: single note on/off cycle (working with simple sine)

### Phase 3: Modulation
- [x] Implement `ModulationProcessor.process_lfo()` - all waveform types
- [x] Implement `EnvelopeProcessor.process_block()` - firmware-accurate segment processing
- [x] Implement pitch modulation application
- [x] Implement amplitude modulation application
- [x] Implement portamento (pitch glide) processing
- [x] Implement modulation routing via ctrl_flags (LFO block selection)
- [x] Implement envelope action codes (advance, sustain, stop, loop)
- [x] Implement envelope init/release triggering
- [x] Test: LFO output matches firmware sine table (verified 2026-01-31: all 64 entries match ROM @ 0x9833)
- [x] Full envelope segment parsing from ROM (fixed 2026-01-31: voice_slots[].data bytes 0-1 now correctly extracted as env_ptr)

### Phase 4: Integration
- [x] Implement `SAMControl.update()` - periodic processing
- [x] Implement `SAMControl.generate()` - audio generation
- [x] Test: generate 1 second of simple sine at middle C

### Phase 5: Verification
- [ ] Compare output waveform against MAME trace
- [x] Add Ghidra comments to key functions (dram_param_processor, etc.)
- [x] Document Q0.11 format and mix bits encoding

### Blocked / Future Work
- [ ] Full dram_stream parsing for complex MS4 algorithms
- [ ] FM operator initialization for dpiano27 and similar (dpiano27 has minimal dram_stream with no amplitude handlers - complex FM init needed)
- [ ] Algorithm-specific D-RAM mapping: dram_stream parser writes pitch to D[0], but each algorithm has different layout - see "Algorithm D-RAM Position Requirements" section below
- [ ] Velocity curves from ROM
- [x] Full envelope table parsing from ROM (fixed 2026-01-31)
- [ ] Rate countdown in envelope mode (partial - needs testing)
- [ ] Global mod wheel LFO integration (implemented, needs testing)

## Understanding the Init Flow

### Handler → Voice Page → D-RAM Flow

The D-RAM stream handlers write to **voice_page slots** (XRAM), not directly to D-RAM:

```
dram_config_handler_08 (pitch, 10 bytes):
  → voice_page[slot_base+0..7] = pitch params
  → sam_write_reg() = initial pitch to SAM D-RAM

dram_config_handler_10 (amplitude, 9 bytes):
  → voice_page[slot_base+0..7] = amp/env params
  → sam_write_reg() = initial amplitude to SAM D-RAM (if no envelope)
```

The voice_page stores modulation parameters that `periodic_voice_update()` uses to update D-RAM dynamically.

### Parsed vs Runtime D-RAM

The `dram_init` in ms4_programs.py shows **static** initial values:
- Pitch word = 0 (actual pitch calculated from MIDI note + note_offset)
- Amplitude words set from handler if no envelope
- Waveform words = 0x20000 (internal sine, bit 17)

For a working algorithm, we need to:
1. Calculate pitch from note + note_offset using pitch table
2. Calculate amplitude from amp × velocity scaling
3. Write these to the correct D-RAM words (varies by algorithm)

### parse_programs.py Limitations

The current `decode_dram_init()` is incomplete:
- Sets pitch word to 0 instead of calculated value
- Amplitude format may not match Q0.11 + mix bits expected by WXY+WSP
- Doesn't track which D-RAM word is pitch vs amplitude for each algorithm

### Next Steps for Full Algorithm Support

1. **Ghidra analysis**: Trace `dram_config_handler_08` and `_10` to understand exact D-RAM word assignments
2. **Voice page layout**: Document the 8-byte per-word modulation state format
3. **Algorithm-specific mapping**: Each algorithm reads different D-RAM words for different purposes

## How to Run

```bash
cd sam8905
python3 -c "
from sam_control import SAMControl
from ms4_programs import PROGRAMS_027A

ctrl = SAMControl()
program = PROGRAMS_027A[0]  # dpiano27
ctrl.note_on(0, 60, 100, program)
samples = ctrl.generate(44100)

from sam8905_interpreter import plot_waveform, export_wav
plot_waveform(samples)
export_wav(samples, '/tmp/dpiano27_c4.wav')
"
```

Or in Jupyter:

```python
from sam_control import SAMControl
from ms4_programs import PROGRAMS_027A, ALGORITHMS

ctrl = SAMControl()
program = PROGRAMS_027A[0]  # dpiano27

# Trigger note
ctrl.note_on(channel=0, note=60, velocity=100, program=program)

# Generate 1 second
samples = ctrl.generate(44100)

# Visualize
from sam8905_interpreter import plot_waveform
plot_waveform(samples, title=f"MS4: {program['name']}")
```

## Notes

- Firmware uses ~90Hz timer for modulation updates (every ~11ms)
- Pitch table converts MIDI note to 19-bit phase increment
- Envelope segments are 3-byte entries in CODE space
- LFO sine table is 64 entries at CODE:9833
- Noise LFSR formula: `x = x * 3 + 0x43`
- D-RAM word 15 encodes algorithm (bits 10:8) and idle flag (bit 11)

---

## Envelope & Modulation System (from Ghidra analysis)

### LFO/Envelope Block Layout (16 bytes, 7 per voice)

Each voice has 7 LFO/envelope blocks at XRAM page offsets 0x00-0x6F:

| Offset | Field | Description |
|--------|-------|-------------|
| 0-1 | `env_ptr` | Envelope segment table pointer (LE) |
| 2 | `ctrl` | bit7=env_mode, bit6=sign, bits2:0=waveform |
| 3 | reserved | Always 0x00 |
| 4 | `attack` | Attack/sustain parameter |
| 5 | `depth` | Depth/modulation parameter (phase rate) |
| 6 | `level` | Current level (0-127) |
| 7 | `lfo_out` | LFO output (signed byte) |
| 8-9 | `env_accum` | Envelope accumulator (16-bit) |
| 10-11 | `phase` | Phase accumulator (16-bit), init = rate << 2 |
| 12 | `env_ctrl` | bit7=envelope active |
| 13-15 | `segment` | Current envelope segment (3 bytes) |

### LFO Waveforms (ctrl bits 2:0)

| Code | Waveform | Formula |
|------|----------|---------|
| 0,5,6,7 | Sine | `SINE_TABLE[phase_hi >> 1 & 0x3F]` |
| 1 | Ramp up | `phase_hi` (direct) |
| 2 | Ramp down | `~phase_hi + 1` |
| 3 | Square | `0x7F if phase_hi & 0x80 else 0x81` |
| 4 | Noise | `lfsr = lfsr * 3 + 0x43` |

### Sine Table (64 entries at CODE:9833)

```python
SINE_TABLE = [
    0x00, 0x0C, 0x19, 0x25, 0x31, 0x3C, 0x47, 0x51,
    0x5A, 0x62, 0x6A, 0x70, 0x75, 0x7A, 0x7D, 0x7E,
    0x7F, 0x7E, 0x7D, 0x7A, 0x75, 0x70, 0x6A, 0x62,
    0x5A, 0x51, 0x47, 0x3C, 0x31, 0x25, 0x19, 0x0C,
    0x00, 0xF4, 0xE7, 0xDB, 0xCF, 0xC4, 0xB9, 0xAF,
    0xA6, 0x9E, 0x96, 0x90, 0x8B, 0x86, 0x83, 0x82,
    0x81, 0x82, 0x83, 0x86, 0x8B, 0x90, 0x96, 0x9E,
    0xA6, 0xAF, 0xB9, 0xC4, 0xCF, 0xDB, 0xE7, 0xF4,
]
```

### Envelope Segment Format (3 bytes)

| Byte | Field | Description |
|------|-------|-------------|
| 0 | `target` | Target level (0-127) |
| 1 bits 7:3 | `rate` | Rate to reach target |
| 1 bits 2:0 | `action` | Action at target |

**Action codes**:
- 0 = Advance to next segment
- 2 = Sustain (hold until key-off)
- 3 = Stop (envelope complete)
- 4 = Loop

### Timing Note

`periodic_voice_update` is called from the mainloop (not from an ISR), but it uses timing derived from Timer 1. Timer 1 ISR sets a flag that the mainloop checks before calling periodic_voice_update. This gives approximately 90Hz update rate for envelopes and modulation.

### Processing Flow (periodic_voice_update CODE:9BA7)

**Part 1: LFO/Envelope blocks (page+0x00-0x6F)**

```python
for block_idx in range(7):
    block_base = block_idx * 16
    ctrl = page[block_base + 2]

    if (ctrl + 1) == 0 or (ctrl & 0xC0) == 0:
        continue  # Skip disabled

    if ctrl & 0x80:  # Envelope mode
        # Rate countdown at phase[10:11]
        rate = get_word(block_base + 10)
        if (rate & 3) == 0:
            rate -= 4
            if rate == 0:
                rate = 1
        set_word(block_base + 10, rate)

    # LFO phase advance
    phase = get_word(block_base + 10)
    depth = page[block_base + 5]
    phase += depth * 32  # depth << 5
    set_word(block_base + 10, phase)

    # Waveform generation
    phase_hi = (phase >> 8) & 0xFF
    wf_type = ctrl & 7

    if wf_type in (0, 5, 6, 7):
        lfo_out = SINE_TABLE[(phase_hi >> 1) & 0x3F]
    elif wf_type == 1:
        lfo_out = phase_hi
    elif wf_type == 2:
        lfo_out = (~phase_hi + 1) & 0xFF
    elif wf_type == 3:
        lfo_out = 0x7F if (phase_hi & 0x80) else 0x81
    elif wf_type == 4:
        lfsr = (lfsr * 3 + 0x43) & 0xFF
        lfo_out = lfsr

    # Scale by level (if not in attack phase)
    if not attack_phase:
        level = page[block_base + 6]
        lfo_out = signed_scale(lfo_out, level)

    page[block_base + 7] = lfo_out  # Store output

    # Envelope segment processing
    if page[block_base + 0xC] & 0x80:
        process_envelope(block_base)
```

**Part 2: D-RAM slot modulation (page+0x70-0xFF)**

```python
for slot_idx in range(16):
    dram_addr = page[0x70 + slot_idx]
    if dram_addr == 0xFF or dram_addr == 0x0F:
        continue

    slot_base = (dram_addr << 4) >> 1 | 0x80
    handler_type = page[slot_base] & 0x38

    if handler_type == 0x38:
        continue
    elif handler_type == 0x10:
        # Y-value/amplitude update
        dram_slot_amplitude_update(slot_base)
    else:
        # Pitch modulation
        ctrl4 = page[slot_base + 4]

        if ctrl4 & 0x80:
            dram_slot_portamento_update(slot_base)
        else:
            # Get LFO block from bits 2:0
            lfo_block = (ctrl4 & 7) * 16

            # Compute modulation
            mod = 0
            if ctrl4 & 0x18:  # LFO enabled
                lfo_out = page[lfo_block + 7]
                depth = page[slot_base + 5]
                mod = signed_multiply(lfo_out, depth)

            # Add pitch bend if enabled
            if page[slot_base + 3] & 0x80:
                mod += pitch_bend_value

            # Add global mod wheel LFO
            if page[slot_base + 3] & 0x40:
                mod += global_mod_lfo

            modulation_write_dram(slot_base, mod)
```

### Modulation Routing (slot[4] byte)

| Bits | Field | Description |
|------|-------|-------------|
| 7 | `PORTAMENTO` | Portamento active |
| 4:3 | `MOD_SOURCE` | 00=none, 01=LFO only, 10=EG only, 11=LFO+EG |
| 2:0 | `LFO_BLOCK` | Which LFO block (0-6) to read |

### Key Functions

| Function | Address | Purpose |
|----------|---------|---------|
| `voice_init_copy_and_envelope` | CODE:AB73 | Init 7-byte block, scan envelope table |
| `periodic_voice_update` | CODE:9BA7 | Main ~90Hz update loop |
| `modulation_write_dram` | CODE:9FCD | Apply pitch mod to D-RAM |
| `dram_slot_amplitude_update` | CODE:A18F | Apply envelope to Y-value |
| `dram_slot_portamento_update` | CODE:A33E | Pitch glide processing |
| `global_mod_lfo_update` | CODE:A314 | Global vibrato LFO |

### Implementation Status (2026-01-31)

Implemented:
1. **LFO block state** - 16-byte structure with phase, level, output, env_accum ✓
2. **Waveform generation** - All 5 types (sine, ramp up/down, square, noise) ✓
3. **Envelope processing** - Segment-based with action codes (advance/sustain/stop/loop) ✓
4. **Modulation routing** - LFO block selection via ctrl_flags bits 2:0 ✓
5. **Integration** - Full SAMControl.update() with Part 1 (LFO) and Part 2 (D-RAM) ✓
6. **Portamento** - Pitch glide processing ✓
7. **Note lifecycle** - init_envelope on note-on, trigger_release on note-off ✓
8. **Handler_18 amplitude modulation** - Creates ModState when dispatch bits 4:3 != 0 ✓

### Handler 0x18 Amplitude Modulation Fix (2026-01-31)

**Problem**: D[8-11] in organ algorithm (05BA) only had mix bits (0x12), no amplitude in bits 18:7. This caused Y=0 in WXY operations and silent output.

**Root cause**: Handler_18 initializes D-RAM with raw bytes from dram_stream, which only contains mix bits. The firmware expects `periodic_voice_update` -> `dram_slot_amplitude_update` to fill in the amplitude portion at runtime.

**Solution**: Updated `_handle_18()` in `sam_control.py` to create a `ModState` when modulation is enabled (dispatch byte bits 4:3 != 0). The ModState has:
- `mod_type = MOD_TYPE_AMPLITUDE` (0x10)
- `base_value = 0x20000 | (word & 0x3F)` - Unity amplitude (0x400 in Y bits) + original mix bits
- `ctrl_flags = dispatch` - Stores modulation source info

This allows `apply_amplitude_modulation()` to write amplitude to D-RAM while preserving the mix bits in the low byte, matching the firmware's `dram_slot_amplitude_update` behavior.

**Verification**: After 30 update cycles, D[8-11] correctly contain:
- D[8] = 0x1FC1B: Y=1016 (near unity), mix=0x1B (mixL=3, mixR=3)

Still needed:
- Velocity curves from ROM (complex: 2D table - 48 bytes per curve, indexed by (midi_note-12)>>1, used via velocity_curve_ptr)

### Amplitude Slope Mode (2026-02-09)

**Discovery**: AmplitudeHandler dispatch bit2 is NOT "phase inversion" — it's **amp_slope_mode**, mapping to samSOUND manual's `<DA>`/`<DA_O>` (amplitude slope) objects. 62% of MS4 ROM amplitude handlers (10/30 in the program table) use this mode.

#### D-RAM Layout for Slope Mode

Two consecutive D-RAM words form a convergence pair:
```
D-RAM[addr]   = RATE  (slope/velocity, added per sample by ARAM RADD instruction)
D-RAM[addr-1] = CLEV  (current level, converges toward -target then 0)
```

The ARAM algorithm executes `CLEV += RATE` each sample at 44.1kHz via the `RADD AMP,<WM,WSP>` instruction. This is NOT fixed hardware — it's part of the specific algorithm's instruction sequence.

#### Init (from `compute_dram_from_handlers` / firmware `dram_config_handler_10_amp`)
```
D-RAM[addr]   = 0        (RATE = 0, no accumulation initially)
D-RAM[addr-1] = -target  (CLEV = negated amplitude, 19-bit two's complement)
```
Where target = `(amplitude << 4) * velocity / 127 << 7 | mix_bits`

#### 90Hz Convergence Algorithm (`dram_slot_amplitude_update` CODE:A18F)

At each periodic_voice_update tick (~490 samples):
```
target   = base_value * env_level >> 7
distance = CLEV_signed + target         (0 when converged: CLEV = -target)
RATE     = -(distance >> 9)             (halving of upper-byte distance)
```

**Convergence rate**: Per tick, delta = 490 * |distance|/512 ≈ 95.7% of distance. Near-full convergence each tick, with a small residual corrected on the next tick. This smooths discrete 90Hz envelope steps into continuous 44.1kHz ramps.

samSOUND manual: "To minimize envelope noise, it is always preferable to work with DA or DA_O objects."

#### Firmware Paths in `dram_slot_amplitude_update`

Two main branches based on amplitude scale (env_level * CC#7):

**Zero-amplitude path** (0xa09e): When amplitude_scale = 0
- Converge CLEV toward 0 (silence)
- Read CLEV mid:high from D-RAM[addr-1]
- If CLEV positive: already converged, return
- If CLEV = -1: zero both RATE and CLEV (fully converged)
- Otherwise: RATE = |CLEV_upper| / 2 (positive, moves toward 0)

**Non-zero amplitude path** (0xa20d): When amplitude_scale > 0
- Multiply mod_depth × amplitude_scale → scaled target
- Read CLEV from D-RAM[addr-1]
- Add target to CLEV → distance
- **Sign-change check** (0xa23d): XOR(amp_scale_sign, distance_sign)
  - Same signs → compute convergence RATE (0xa24d)
  - Different signs → overshot, set RATE=0
- **Convergence** (0xa24d): negate distance, shift right 1 → RATE
  - Negative distance → positive RATE (converge toward 0)
  - Positive distance → negative RATE (track increasing target)
- **Snap reset** (0xa2ad): If |RATE| rounds to 0 or param_3=true:
  - D-RAM[addr] = 0 (RATE=0, stop accumulation)
  - D-RAM[addr-1] = -target (CLEV snap to new target)

#### Envelope Segment Transitions (`envelope_write_dram` CODE:A471)

Called at envelope segment boundaries (attack→decay→sustain→release). Calls `dram_slot_amplitude_update` with param_3=TRUE, triggering the snap-reset path. This ensures clean transitions between segments.

#### Python Implementation (`sam_control.py`)

```python
# ModState now has is_slope_mode flag (from handler.phase_inv)
mod.is_slope_mode = handler.phase_inv

# apply_amplitude_modulation dispatches:
if mod.is_slope_mode:
    _apply_amplitude_slope(sam, slot, mod, env_level)
else:
    _apply_amplitude_direct(sam, slot, mod, env_level)
```

Verified: RATE values match firmware computation for MS4 ROM programs (prog 23, slot 8).

**Resolved** (2026-01-31):
1. Frequency/pitch calculation verified correct - FFT analysis shows 261.7 Hz fundamental for middle C. Earlier zero-crossing measurement (881.8 Hz) was misleading due to FM synthesis harmonics.
2. ROM-based envelope segment tables - Fixed voice_slots[].data parsing: bytes 0-1 are env_ptr (little-endian), not ctrl/depth. Now correctly reads envelope tables from MS4 ROM (e.g., dorgan5 → env_ptr=0x0ABE → target=127, rate=31, action=SUSTAIN).
3. Note offset wrapping - Fixed infinite loop when note_offset caused result in 0xC0-0xFF range. Now matches firmware: treats sum as signed byte, wraps by ±12, applies octave_shift for pitch halving.

---

## Phase 6: Refactor to Use program_parser Handlers (2026-02-09)

### Motivation

`sam_control.py` currently has TWO D-RAM initialization paths that duplicate logic:

1. **`DramStreamParser`** — parses raw `dram_stream` bytes manually (reimplements handler_08, handler_10, handler_18 from scratch)
2. **`_init_mod_state()`** — uses `pitch_params`/`amp_params` dicts from `ms4_programs.py` (hardcoded D-RAM positions for algorithm 027A)

Meanwhile, `program_parser.py` already provides a clean handler list via `parse_dram_stream()`:
- `PitchHandler`, `AmplitudeHandler`, `XferHandler`, `XferWrapHandler`, `OutputHandler`, `SlotNopHandler`
- These are the same handler classes used by `algo_debug.py` (AlgoDebugRunner._compute_dram)
- `parse_program()` returns `CompiledProgram` with `.dram_handlers` already populated

`algo_debug.py`'s `AlgoDebugRunner._compute_dram()` computes **static initial** DRAM from these handler objects — enough for visualizing the algorithm with test hacks (forced max mix). But that's only half the picture. The firmware's `periodic_voice_update` dynamically modulates DRAM values via envelope/LFO processing at ~90Hz. Getting *that* right in `sam_control.py` is the hard part and requires tracing all code paths in the firmware.

We should unify `sam_control.py` to use the same handler objects for the initial DRAM setup. Then, the real work is investigating what `periodic_voice_update` does to each handler type's DRAM slot over time.

### Problem Statement

`sam_control.py` cannot produce sound for most MS4 ROM programs because:

**Initial DRAM setup (solvable now):**
1. `DramStreamParser` re-parses raw bytes — duplicates what `program_parser.py` already does
2. `_init_mod_state()` hardcodes D[0]=pitch, D[1]=amplitude — wrong for most algorithms
3. Missing: XferWrapHandler, ConstHandler, SkipAllHandler handling
4. Missing: OutputHandler → D[15] proper initialization
5. The `ms4_programs.py` dependency is outdated — `program_parser.py` is the canonical parser

**Dynamic modulation (requires firmware investigation):**
6. `periodic_voice_update` has many code paths we haven't fully traced
7. Handler fields (env_enable, mod_type, mod_nb, kbd_curve, etc.) drive different modulation behaviors — mapping these to ModState correctly requires matching firmware logic
8. Amplitude modulation for handler_18 slots: unity amplitude assumption may be wrong
9. Interaction between multiple LFO blocks and per-slot routing is partially understood
10. Velocity curves from ROM are complex (2D table, 48 bytes/curve) and not yet extracted

### Architecture After Refactor

```
program_parser.parse_program(rom, addr) → CompiledProgram
  .aram_words: List[int]       ← A-RAM instructions
  .dram_handlers: List[Handler] ← PitchHandler, AmplitudeHandler, XferHandler, etc.
  .modulators: List[Modulator]  ← LFO/envelope init data
  .envelopes: List[Envelope]    ← envelope segment tables
                │
                ▼
    sam_control.ProgramLoader.load_from_program(prog: CompiledProgram, ...)
        │
        ├─ _compute_dram_from_handlers(handlers, note, velocity) → dram_words[16]
        │    (same logic as AlgoDebugRunner._compute_dram, shared or mirrored)
        │
        ├─ _build_mod_states(handlers, modulators) → List[ModState]
        │    New: extract ModState from handler fields (env_enable, mod_type, etc.)
        │
        ├─ _init_lfo_from_modulators(modulators, envelopes) → LFOBlocks
        │    Existing: already works from voice_slots data; adapt to Modulator objects
        │
        └─ load_aram + load_dram + init envelopes
```

### Approach

**Stage 1: Replace D-RAM init with handler-based computation**

Straightforward: reuse `algo_debug.py`'s `_compute_dram` pattern for initial DRAM setup. This replaces `DramStreamParser` (raw byte re-parsing) with handler objects from `program_parser`.

Changes to `sam_control.py`:
- [ ] Add `load_from_program(prog: CompiledProgram, slot, note, velocity)` to `ProgramLoader`
  - Calls `_compute_dram_from_handlers()` for initial D-RAM
  - Calls `_build_mod_states()` for modulation routing
  - Calls `_init_lfo_from_modulators()` for envelope/LFO blocks
- [ ] `_compute_dram_from_handlers(handlers, note, vel)` → `List[int]`
  - PitchHandler → `midi_note_to_dphi(note + offset) << 7`
  - AmplitudeHandler → `(amplitude << 4) * velocity / 127 << 7`
  - XferHandler → `handler.dram.word`
  - XferWrapHandler → `handler.dram.word` if write mode
  - OutputHandler → `flags | (unknown2 << 8) | ((unknown3 & 0x07) << 16)`
  - SlotNopHandler → 0
- [ ] `_build_mod_states(handlers, modulators)` → `List[ModState]`
  - PitchHandler → `ModState(mod_type=PITCH, dram_addr=handler.slot, ...)`
    - Map handler fields: ctrl_bend, ctrl_wheel, ctrl_port → ModState fields
  - AmplitudeHandler with env_enable → `ModState(mod_type=AMPLITUDE, ...)`
    - Map handler fields: mod_type, mod_nb → LFO routing
  - XferHandler → skipped (firmware allocates slot but periodic_voice_update no-ops: slot[4]=0)
  - OutputHandler → skipped (no modulation state)
  - SlotNopHandler → `ModState(mod_type=SKIP)`
- [ ] `_init_lfo_from_modulators(modulators, envelopes)` → init LFOBlocks
  - Modulator → LFOBlock: env_ptr, ctrl, attack, depth
  - Phase init = `depth << 2`
  - Load first envelope segment if env_ptr valid
- [ ] `SAMControl.note_on_program(prog: CompiledProgram, note, vel)` — new entry point

**Stage 2: Investigate periodic_voice_update firmware paths**

This is the hard part. The dynamic modulation code in `periodic_voice_update` (CODE:9BA7) has many branches we haven't fully understood. The goal is to use MAME D-RAM traces as ground truth and iteratively fix `sam_control.py` until it matches.

Investigation needed (via Ghidra at port 8193):

Completed findings:
- [x] Mix byte preservation in dram_slot_amplitude_update (CODE:A18F)
  - Firmware reads `slot_base[1] & 0x3F` for mix bits, not from D-RAM
  - AmplitudeHandler.base_level IS the mix byte (bits 5:3=mixL, 2:0=mixR)
  - `dram_config_apply_mix_lr` (CODE:B1EC) applies MIDI CC#10 pan to slot_base[1]
  - sam_control.py: ModState.mix_byte stores base_level, apply_amplitude_modulation uses it
- [x] XferHandler (0x18) periodic behavior
  - Firmware allocates slot_base but periodic_voice_update enters pitch path,
    exits immediately because slot_base[4]=0 (no mod source)
  - Its slot_base[1] mix byte is dead data (written never read)
  - Correctly skipped in _build_mod_states()
- [x] OutputHandler (0x20): no modulation state, writes param15 to D[15]
- [x] AmplitudeHandler init (CODE:B030): stores base_level to slot[1], amplitude to slot[2],
  ctrl to slot[3], `byte[4] & 0x1F` to slot[4], sustain to slot[6]
  - When output_sel (bit0) set: calls dram_config_apply_mix_lr for MIDI pan
  - D-RAM init includes base_level in low byte

Remaining investigation:
- [x] Trace `dram_slot_amplitude_update` (CODE:A18F) full compute path
  - See "Amplitude Slope Mode" section below for complete findings
  - Two paths: direct write (bit2=0) and slope convergence (bit2=1)
  - Slope mode uses halving convergence: RATE = -(distance >> 9)
  - 62% of MS4 ROM programs use slope mode
- [ ] Trace `modulation_write_dram` (CODE:9FCD) for pitch modulation
  - How is the 16×24 multiply done exactly? (carry propagation matters)
  - Global LFO addition — when does it apply, what scaling?
  - Pitch bend — what's the exact conversion from bend value to pitch offset?
- [ ] Trace `dram_slot_portamento_update` (CODE:A33E)
  - What's the exact exponential approach formula?
  - Does it operate on 19-bit or 24-bit internally?
- [x] Understand handler_10 dual-write mode fully
  - Dispatch bit2 = amp_slope_mode (samSOUND: <DA>/<DA_O> objects)
  - Init: D-RAM[addr]=0 (RATE), D-RAM[addr-1]=-target (CLEV)
  - env_ctrl bit6 (no_vel_scale) within slope path: skip vel scaling
  - See "Amplitude Slope Mode" section below
- [ ] Map which LFO block serves which ModState for each program
  - Modulators list order → LFO block index (0-6)
  - Handler mod_nb field → which LFO block to read
  - Are there programs where mod_nb doesn't match the modulator index?
- [ ] Extract velocity curve tables from ROM
  - Tables at CODE:velocity_curve_ptr (INTMEM:4B)
  - 48 bytes per curve, indexed by (midi_note-12)>>1
  - Which handlers use which curve?

Method: capture MAME D-RAM writes for specific programs, compare per-slot against `sam_control.py` output at same frame. The divergence points tell us exactly which code paths need fixing.

**Stage 3: Integrate into algo_editor for comparison**

Once Stage 2 has made progress, integrate SAMControl into the editor:
- [ ] Add SAMControl instance to algo_editor.py
- [ ] "Run Controller" button: runs SAMControl.generate() on current program
- [ ] Plot SAMControl D-RAM evolution vs static AlgoDebugRunner values
  - Shows where modulation kicks in and how D-RAM changes over time
- [ ] Side-by-side with MAME reference trace if available
- [ ] This becomes the main debugging UI for iterating on Stage 2 fixes

### Key Design Decisions

1. **Don't duplicate _compute_dram**: Extract shared utility from `algo_debug.py` (or import it directly). Both `AlgoDebugRunner` and `ProgramLoader` need the same handler→DRAM computation.

2. **Remove DramStreamParser and programs_ms4_5 dependency entirely**: The old `DramStreamParser` (raw byte re-parsing) and the `programs_ms4_5.py` dict format (generated by old `ms4_parse_programs.py`) are obsolete. `program_parser.parse_program()` is the canonical parser. All dict-based `load_program(program: dict)`, `setup_note(program: dict)`, and `PROGRAMS_*` / `ALGORITHMS` imports will be removed — no backward compatibility.

3. **CompiledProgram as the universal interface**: Both ROM programs (via `parse_program()`) and hand-coded programs (via `CompiledProgram(...)`) produce the same object. SAMControl should accept `CompiledProgram` directly.

4. **ModState construction from handler fields**: The handler dataclasses already have all the fields needed (env_enable, mod_type, mod_nb, kbd_curve, bend_range, etc.) — we just need to map them to ModState.

### Files to Modify

| File | Changes |
|------|---------|
| `sam_control.py` | Add `load_from_program()`, `_compute_dram_from_handlers()`, `_build_mod_states()`, `_init_lfo_from_modulators()` |
| `editor/algo_editor.py` | Add SAMControl integration (Stage 2) |
| `editor/algo_debug.py` | Extract `_compute_dram` to shared utility (or keep in-place and import) |

### Task List

**Stage 1: Handler-based init (straightforward)** — COMPLETED 2026-02-09
- [x] Stage 1a: Remove `DramStreamParser` class and all `programs_ms4_5` imports
- [x] Stage 1b: Remove dict-based `load_program(program: dict)`, `setup_note(program: dict)`, `_get_algorithm_key()`, `_init_mod_state()`, `_init_lfo_blocks()`
- [x] Stage 1c: Rewrite `ProgramLoader.load_program(prog: CompiledProgram, slot, note, vel)` using handler objects
- [x] Stage 1d: Implement `compute_dram_from_handlers()` as standalone function
- [x] Stage 1e: Implement `_build_mod_states()` from PitchHandler/AmplitudeHandler fields
- [x] Stage 1f: Implement `_init_lfo_from_modulators()` from Modulator objects
- [x] Stage 1g: Update `SAMControl.note_on()` and `VoiceManager.note_on()` to accept CompiledProgram
- [x] Stage 1h: Rewrite test functions using `parse_program()` from ROM: `test_basic()`, `test_organ()`, `test_rom_program()`
- [x] Stage 1i: Test with ROM dorgan5 (0x844C) — D-RAM values correct, pitch scales with note. Output silence expected (needs Stage 2 for dynamic modulation).

**Stage 2: Firmware investigation (hard, iterative)**
- [ ] Stage 2a: Capture MAME D-RAM reference traces for 3+ programs
- [x] Stage 2b: Trace dram_slot_amplitude_update (CODE:A18F) in Ghidra
  - Fully traced: direct (bit2=0) and slope (bit2=1) paths
  - Slope convergence algorithm implemented in sam_control.py
  - Ghidra comments added at all key addresses
- [ ] Stage 2c: Trace modulation_write_dram (CODE:9FCD) in Ghidra
- [ ] Stage 2d: Trace dram_slot_portamento_update (CODE:A33E) in Ghidra
- [ ] Stage 2e: Extract velocity curve tables from ROM
- [ ] Stage 2f: Fix sam_control.py modulation to match MAME traces — iterate
- [ ] Stage 2g: Map LFO block ↔ ModState routing for each program type

**Stage 3: Editor integration (after Stage 2 has progress)**
- [ ] Stage 3a: Add SAMControl instance to algo_editor.py
- [ ] Stage 3b: "Run Controller" button with D-RAM evolution plots
- [ ] Stage 3c: Side-by-side MAME reference comparison UI
- [ ] Stage 3d: VCD export for control runner (see below)

---

## MAME D-RAM Tracing (Stage 2a)

### Goal

Capture ground-truth D-RAM evolution from the real MS4 firmware running in MAME, then compare against `sam_control.py` output to find divergence points. This is essential for Stage 2f — we can't fix the modulation code without knowing exactly where it's wrong.

What we need:
1. **Initial D-RAM**: The 16 words written during `dram_config_handler_*` (voice init)
2. **D-RAM over time**: Per-tick (90Hz) snapshots of all 16 D-RAM words for a given slot, covering the full note lifecycle (attack → sustain → release)
3. **Firmware caller attribution**: Which function (`dram_slot_amplitude_update`, `modulation_write_dram`, `dram_slot_portamento_update`) wrote each word, to map firmware paths to sam_control.py methods

### Existing Scripts (`sam8905/scripts/`)

| Script | Purpose | Status |
|--------|---------|--------|
| `trace_ms4_inject.lua` | Simple MIDI injection (no capture) | Working |
| `trace_ms4.lua` | Interactive MIDI + SAM reg 0 tap + breakpoints | Working |
| `trace_ms4_auto.lua` | Auto MIDI injection + breakpoints at key firmware addrs | Working |
| `trace_ms4_dram.lua` | Stream byte tracing (ROM reads during init) | Working |
| `trace_dram_callers.lua` | D-RAM writes with caller PC (breakpoint at `sam_write_dram`) | Working |
| `compare_dram_capture.lua` | Reconstructs D-RAM words from SAM register writes + JSON output | Working |
| `dram_test_capture.lua` | Capture with ROM algorithm/stream patching (dchurch2 test) | Working |
| `test_program_inject.lua` | Synthetic test programs (5 predefined handler combos) | Working |

All scripts share a common MIDI injection pattern: write to the firmware's RX buffer at EXTMEM:

```lua
local MIDI = {
    RX_BUFFER    = 0x13D4,
    RX_READ_POS  = 0x12CD,
    RX_COUNT     = 0x12CE,
    RX_WRITE_POS = 0x12CF,
}
```

### Architecture

```
CPU (I80C32) @ EXTMEM 0x8000-0x8007 → SAM8905 registers
  reg 0: D-RAM address (0-255)
  reg 1: data low  (bits 7:0)
  reg 2: data mid  (bits 15:8)
  reg 3: data high (bits 18:16, 3 bits)
  reg 4: control   (bit0=WR, bit1=SEL A-RAM/D-RAM, bit2=IDL, ...)

D-RAM address encoding: addr = (slot << 4) | word
  slot 0-15, word 0-15 → 256 addresses total
```

### Capture Method

**SAM write tap** (preferred — no breakpoints needed, no speed penalty):

```lua
data_space:install_write_tap(0x8000, 0x8007, "sam_capture",
    function(offset, val, mask)
        local reg = offset & 7
        -- Reconstruct 19-bit D-RAM word from register sequence:
        --   reg 0 → address
        --   reg 1 → low byte
        --   reg 2 → mid byte
        --   reg 3 → high byte (3 bits)
        --   reg 4 → control (bit0=WR triggers write)
        return nil
    end)
```

**Breakpoint method** (for caller attribution):
- Breakpoint at `sam_write_dram` (CODE:A4BC): R2=low, R3=mid, R4=high, R5=addr
- Return address on stack gives caller function
- Slow (~10x due to debugger stops)

### What's Missing: Continuous D-RAM Timeline

The existing scripts capture **init writes only** (during `dram_config_handler_*`, first ~2 frames). For Stage 2a we need continuous capture over the note lifecycle:

**Phase 1: Initial D-RAM** (existing — `compare_dram_capture.lua`)
- Captures the SAM writes during voice init
- Output: JSON `{program, note, velocity, dram_words: [{addr, val, pc}]}`
- Already works, just needs to be run for all target programs

**Phase 2: 90Hz modulation timeline** (NEW — needs `trace_dram_timeline.lua`)
- After note-on, capture D-RAM state at each `periodic_voice_update` tick
- Method: SAM write tap, reconstruct D-RAM words, timestamp with emu.time()
- Output: JSON array of snapshots, each with all 16 D-RAM words + timestamp
- Duration: 2-3 seconds (covers attack + sustain + release after note-off)
- Format:

```json
{
  "program": 23,
  "note": 60,
  "velocity": 100,
  "slot": 0,
  "snapshots": [
    {"tick": 0, "time_ms": 0.0,  "dram": [0x00C26, 0x325BF, ...]},
    {"tick": 1, "time_ms": 11.1, "dram": [0x00C26, 0x325BF, ...]},
    ...
  ]
}
```

**Phase 3: Python comparison** (NEW — `compare_dram_timeline.py`)
- Load MAME JSON trace
- Run sam_control.py with same program/note/velocity
- Align by tick index
- Report per-word divergence: first tick where values differ, magnitude
- Focus on slots that change (skip constant D-RAM words)

### Firmware Timing Reference

The firmware's `periodic_voice_update` runs at ~90Hz (every 490 audio samples at 44.1kHz). In MAME emulation time that's ~11.1ms between ticks. The timer IRQ fires at `SAM_FRAME_RATE = CLOCK / (2048 * 10)` ≈ 2205 Hz, but `periodic_voice_update` runs once per control period (set by firmware counter).

Key firmware addresses for breakpoints:
```
0x9BA7  periodic_voice_update         (entry)
0x9FCD  modulation_write_dram         (pitch D-RAM update)
0xA18F  dram_slot_amplitude_update    (amplitude D-RAM update)
0xA33E  dram_slot_portamento_update   (portamento processing)
0xA471  envelope_write_dram           (envelope segment transition)
0xA4BC  sam_write_dram                (low-level SAM register write)
0xA523  sam_dram_write_word15         (param15 write)
0xB030  dram_config_handler_10_amp    (init: amplitude handler)
0xADBD  dram_config_handler_08        (init: pitch handler)
0xB222  dram_config_handler_18        (init: transfer handler)
0xB278  dram_config_handler_20        (init: output handler)
```

### Target Programs for Tracing

Priority programs for initial comparison (mix of direct and slope amp modes):

| Prog | ROM addr | Name | Amp mode | Notes |
|------|----------|------|----------|-------|
| 0 | 0x462B | (default) | direct | Simple, baseline |
| 9 | 0x0009 | | slope | First slope program |
| 14 | (table) | dsteelg | slope | Has layer=2, tests multi-layer |
| 23 | 0x4D4E | | slope | Verified RATE math matches firmware |
| 67 | (table) | Tenor Sax | ? | MS4 co-processor responds to this |

### Running Traces

```bash
# Basic initial D-RAM capture (existing):
DRAM_TEST_PROGRAM=23 DRAM_TEST_NOTE=60 DRAM_TEST_VELOCITY=100 \
  ./mamemuse ms4 -rompath /home/jeff/bastel/roms/hohner -debug \
  -debugscript sam8905/debug_go.txt \
  -autoboot_script sam8905/scripts/compare_dram_capture.lua \
  -seconds_to_run 3

# D-RAM caller trace (existing, slower — uses breakpoints):
DRAM_TEST_PROGRAM=23 \
  ./mamemuse ms4 -rompath /home/jeff/bastel/roms/hohner -debug \
  -debugscript sam8905/debug_go.txt \
  -autoboot_script sam8905/scripts/trace_dram_callers.lua \
  -seconds_to_run 5

# Timeline capture (TODO: trace_dram_timeline.lua):
DRAM_TEST_PROGRAM=23 DRAM_TEST_NOTE=60 DRAM_TEST_VELOCITY=100 \
  ./mamemuse ms4 -rompath /home/jeff/bastel/roms/hohner \
  -autoboot_script sam8905/scripts/trace_dram_timeline.lua \
  -seconds_to_run 5
```

### Task List

- [x] Stage 2a.1: `trace_dram_timeline.lua` — hybrid BP+tap capture with caller attribution, IRAM stack read
- [x] Stage 2a.2: `compare_dram.py` rewritten — `parse_program()` + `compute_dram_from_handlers()` vs MAME trace
- [x] Stage 2a.3: MAME trace cache (`cache/dram_traces/prog{N}_n{note}_v{vel}.json`)
- [x] Stage 2a.5: First batch comparison (programs 67-80): systematic mismatch patterns identified

### Batch Comparison Results (2026-02-09, programs 67-80)

All 14 programs show mismatches. Common patterns:

| D-RAM word(s) | Handler | Pattern | Root Cause |
|---|---|---|---|
| D[0,2,4,6] | PitchHandler (handler_08) | Low 7 bits = 0 in Python, nonzero in MAME | `fine_tune` not included in dphi calculation |
| D[8,10] | AmplitudeHandler slope (handler_10) | CLEV magnitude differs | Amplitude scaling/rounding mismatch |
| D[12,14] | XferHandler (handler_10+0x17A) | Value differs | Xfer computation mismatch |
| D[15] | OutputHandler | Bit 8 always differs | Unknown flag not set |

**Run**: `python3 sam8905/compare_dram.py --batch --batch-range 67-80`

### Next Steps

- [ ] Stage 2b.1: Fix PitchHandler — add fine_tune to low 7 bits of D-RAM word
- [ ] Stage 2b.2: Fix AmplitudeHandler — investigate firmware scaling (use Ghidra)
- [ ] Stage 2b.3: Fix OutputHandler bit 8
- [ ] Stage 2b.4: Re-run batch, target 16/16 match for simple programs
- [ ] Stage 2c: Timeline comparison (ongoing D-RAM evolution during note lifecycle)

---

## Envelope Processing C Test Harness (2026-02-10)

### Overview

Built a test harness for `periodic_voice_update_envelope.c` following the same pattern as
the amplitude test harness. Captures firmware state at each envelope processing call from
MAME and compares C output. Validated **100% match** across 7 programs (67-70, 72, 75, 80).

### Files

| File | Purpose |
|------|---------|
| `scripts/trace_envelope_inputs.lua` | MAME Lua capture script |
| `firmware/envelope_update_lib.c` | ctypes wrapper for C extract |
| `firmware/libenvelope_update.so` | shared library (built by `make -C firmware lib`) |
| `test_envelope_c.py` | Python test driver |

### Usage

```bash
# Build
make -C sam8905/firmware lib

# Capture + test (cached)
python3 sam8905/test_envelope_c.py --capture -p 67
python3 sam8905/test_envelope_c.py --capture -p 68 --verbose

# Test from existing JSON
python3 sam8905/test_envelope_c.py cache/envelope_inputs/prog67_n60_v100.json
```

### Bugs Fixed in `periodic_voice_update_envelope.c`

**Bug 1: abs_dist_hi==0 fixed delta (CODE:9d53-9d57)**

When `abs_dist_hi == 0` with large fractional distance (`target == 0` and `accum_lo & 0xF0 != 0`),
firmware sets R4=0xF0, R5=0xFF (delta = -16) and LJMP 0x9D7C, bypassing the rate multiply entirely.
The C code incorrectly set `abs_dist_hi = 0xFF` and fell through to the rate multiply, producing
a much larger delta.

- Triggered during release phase when envelope level = 0 with fractional remainder decaying
- Firmware: -16 per tick (clears in ~16 ticks)
- Old C: rate16 * 0xFF / 256 (much larger delta)

**Bug 2: Two's complement negation carry (CODE:9d45)**

When negating the 16-bit distance to get absolute value, the carry from the low byte
negation affects the high byte. When `accum_lo == 0`:
- Low byte negate: ~0 + 1 = 0x100 → carry = 1
- High byte: `~distance_hi + 1` (carry adds 1)

The C code had `~distance_hi - 1` instead of `+1`. Off by 2 in abs_dist_hi, causing the
rate multiply to use wrong distance magnitude.

### Corrections Applied to `sam_control.py` `EnvelopeProcessor.process_block`

Based on the validated C extract, four corrections were applied to the Python envelope
processing:

**Fix 1: abs_dist computation (systematic, every tick with fractional part)**

Old code: `abs_dist = (-distance_hi_signed) & 0xFF`

This doesn't account for the carry from 16-bit two's complement negation.
When `accum_lo != 0`, the firmware's `abs_dist_hi = ~distance_hi` (no carry from
nonzero lo byte), which is 1 less than Python's `-distance_hi_signed`.

Fixed: proper two's complement negation matching firmware's CPL A / ADDC chain:
```python
if accum_lo == 0:
    abs_dist = (~distance_hi + 1) & 0xFF  # carry from negating zero lo
else:
    abs_dist = (~distance_hi) & 0xFF      # no carry from nonzero lo
```

Impact: rate multiply delta was consistently ~0.4-0.8% too large per tick (rate16/256),
causing slightly faster convergence than firmware.

**Fix 2: Missing fixed delta -16 path (edge case in release tail)**

Old code went directly to segment advance when `abs_dist == 0`.

Firmware checks fractional distance: if `target == 0` and `accum_lo & 0xF0 != 0`,
applies fixed delta of -16 per tick (0xFFF0) instead of segment advance.

Added the threshold check and fixed delta application matching CODE:9d4a-9d57.

**Fix 3: Velocity scaling sign handling (`_apply_velocity_scaling`)**

Old code did unsigned multiply, ignoring that `vel_scale << 1` can be ≥ 128 (negative
in signed interpretation for vel_scale ≥ 64).

Fixed to match `signed_multiply_sat` (CODE:aa6f):
- Track sign of param_1, take absolute value
- Multiply abs values, restore sign
- Saturating add with param_2 (clamped to [-127, +127])

Impact: For vel_scale ≥ 64, the old code computed wrong (saturated) rate_hi values
during segment loading. This would cause envelope segments to run at wrong speeds.

**Fix 4: Accumulator update wrapping (8-bit ADD/ADDC chain)**

Old code used Python integer arithmetic with clamping:
```python
new_accum = ((accum_hi_7bit << 8) | accum_lo) + _sign_extend_16(delta16)
new_accum = max(0, min(new_accum, 0x7FFF))
```

Fixed to match firmware's 8-bit ADD/ADDC chain:
```python
new_lo_full = accum_lo + (delta16 & 0xFF)
new_lo = new_lo_full & 0xFF
carry = 1 if new_lo_full > 0xFF else 0
new_hi = (accum_hi_7bit + ((delta16 >> 8) & 0xFF) + carry) & 0xFF
```

Removed `_sign_extend_16` helper (no longer used).

### Validation Results

| Program | Blocks | Changed Bytes | Match |
|---------|--------|---------------|-------|
| 67 | 79 | 134 | 100% |
| 68 | 193 | 359 | 100% |
| 69 | 95 | - | 100% |
| 70 | 158 | - | 100% |
| 72 | 58 | - | 100% |
| 75 | 67 | - | 100% |
| 80 | 77 | - | 100% |

---

## VCD Export for Control Runner (Stage 3d plan)

### Context

The debug runner (`algo_debug.py`) already has `export_vcd()` which captures per-instruction
register snapshots at 44.1kHz. For the control runner, VCD export would capture D-RAM
evolution at 90Hz tick rate — showing envelope/LFO/modulation effects over time. This is
the most useful format for debugging modulation paths against MAME traces.

### Design

The control runner (`algo_control_runner.py`) already captures per-tick D-RAM snapshots in
its `run()` method. VCD export would add a second time domain:

| Signal | Domain | Rate | Source |
|--------|--------|------|--------|
| `D[0..15]` (19-bit) | Per tick | 90Hz | D-RAM snapshot after modulation |
| `Env[K]` (8-bit) | Per tick | 90Hz | `voice.lfo_blocks[K].level` |
| `LFO[K]` (8-bit signed) | Per tick | 90Hz | `voice.lfo_blocks[K].output` |
| `Output_L/R` (15-bit) | Per frame | 44.1kHz | DSP frame output |

Time model: `time = tick_index` (each tick ≈ 11ms). The DSP-rate signals would be
subsampled to tick rate since 44.1kHz VCD files are too large for multi-second runs.

### Implementation Steps

- [ ] Add `export_vcd(path)` method to `AlgoControlRunner`
- [ ] VCD header with D-RAM + envelope + LFO + output signals
- [ ] Capture tick-rate state in `run()` (already partially done for plot series)
- [ ] "VCD" button in control mode exports to `/tmp/sam8905_control.vcd`
- [ ] Optional: dual-trace VCD overlaying Python and MAME D-RAM values for Stage 2f debugging
