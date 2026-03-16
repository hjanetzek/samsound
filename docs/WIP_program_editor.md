# SAM8905 Program Editor - Planning Document

**Status**: Working (Phase 1 core complete)
**UI Framework**: DearPyGui
**Reference**: WIP_samsound_editor_ui.md (DREAM samSOUND V1.0)

---

## Overview

A graphical editor for SAM8905 sound programs, inspired by the original DREAM samSOUND editor. The editor allows creating, modifying, and testing programs for MS4/Keyfox10 synthesizers.

---

## Architecture

### Core Modules

| Module | Description |
|--------|-------------|
| `editor/program_editor.py` | Main application, DearPyGui setup, window management |
| `editor/soundbank_builder.py` | Creates self-contained soundbanks with pointer relocation |
| `editor/midi_sender.py` | MIDI communication - SysEx upload and test notes |
| `program_parser.py` | ROM parsing (shared) |
| `dram_stream_compiler.py` | Handler compilation (shared) |
| `editor/algo_editor.py` | Algorithm (A-RAM) visual editor (see WIP_algo_editor.md) |

### Widget Modules (Reusable)

| Module | Description |
|--------|-------------|
| `editor/widgets/__init__.py` | Widget exports |
| `editor/widgets/handlers.py` | Handler widget classes (PitchHandlerWidget, etc.) |
| `editor/widgets/modulators.py` | ModulatorTableWidget, EnvelopeTableWidget |
| `editor/widgets/dram_word.py` | DramWordWidget (shared by XFer handlers) |

Widget classes are self-contained and can be embedded in:
- List views (collapsing headers) - current usage
- Node-based editors (as node content)
- Standalone inspector panels

### Data Flow

```
ROM/File → program_parser → ProgramModel → UI Widgets
                                    ↓
                              User Edits
                                    ↓
                           ProgramModel → program_compiler → Binary Output
```

---

## UI Layout (Phase 1)

### Main Window Structure

```
┌─────────────────────────────────────────────────────────────────────┐
│ [File Menu]  [Edit Menu]  [View Menu]  [MIDI]  [Test]               │
├─────────────────────────────────────────────────────────────────────┤
│ Program: [dropdown] ▼  Name: [________]  Slots: [_]                 │
├───────────────────────────┬─────────────────────────────────────────┤
│                           │                                         │
│   DRAM HANDLERS           │   MODULATORS & ENVELOPES                │
│   ─────────────           │   ──────────────────────                │
│                           │                                         │
│   [+] Slot 0: Pitch       │   Mod 0: EG → [0]  LFO □                │
│       Detune: [___]       │     ┌─────────────────────┐             │
│       Offset: [___]       │     │ ▁▂▄▆█▆▄▃▂▁         │             │
│       Bend:   [___]       │     │ Env Graph           │             │
│       Mod □  Port □       │     └─────────────────────┘             │
│                           │     Seg 1: Amp[127] Rate[99]            │
│   [+] Slot 1: Skip        │     Seg 2: Amp[0] Rate[50] [S]          │
│                           │     Seg 3: Amp[0] Rate[72] [E]          │
│   [+] Slot 2: Mix         │                                         │
│       L: [_] R: [_]       │   Mod 1: EG → [1]  LFO □                │
│       Vel Atten □         │     ...                                 │
│                           │                                         │
│   [+] Slot 5: Amplitude   │                                         │
│       Level: [___]        │                                         │
│       Output □            │                                         │
│       EG Mod □  LFO □     │                                         │
│       Mod#: [_]           │                                         │
│                           │                                         │
│   [+] Slot 15: Output     │                                         │
│       Flags: [0x80]       │                                         │
│                           │                                         │
├───────────────────────────┴─────────────────────────────────────────┤
│ Algorithm: [dropdown] ▼   A-RAM: 0x023A                             │
│ ┌───────────────────────────────────────────────────────────────┐   │
│ │  (visual algorithm diagram placeholder)                       │   │
│ └───────────────────────────────────────────────────────────────┘   │
├─────────────────────────────────────────────────────────────────────┤
│ Status: Ready  │  ROM: ms4_05_r1_0.bin  │  Modified: No             │
└─────────────────────────────────────────────────────────────────────┘
```

---

## Handler Types & Parameters

### PitchHandler (0x08) - 10 bytes

| Parameter      | Type   | Range     | Description                                    |
|----------------|--------|-----------|------------------------------------------------|
| dispatch_flags | bits   | 0-7       | Sub-flags (bits 2:0)                           |
| pitch_detune   | signed | -128..127 | samSOUND "Detune" (-1/2 to +1/2 tone)          |
| note_offset    | signed | -128..127 | samSOUND "Detone" (semitone transposition)     |
| ctrl_bend      | bool   |           | Pitch bend enable (bit7, samSOUND "Pitch Bend...") |
| ctrl_wheel     | bool   |           | Mod wheel → pitch enable (bit6, samSOUND "Modul. Wheel") |
| ctrl_port      | bool   |           | Portamento enable (bit5, MIDI CC#5/CC#65)      |
| ctrl_raw       | bool   |           | Raw mode (bit3, preserve slot[3] bits)         |
| kbd_curve      | int    | 0-3       | Keyboard scaling curve (samSOUND "Kbd curve")  |
| lfo_enable     | bool   |           | LFO modulation enable (bit 4)                  |
| eg_enable      | bool   |           | EG modulation enable (bit 3)                   |
| mod_nb         | int    | 0-7       | Modulator number (samSOUND "Modul. Nb")        |
| eg_mod_depth   | int    | 0-255     | samSOUND "EG amount" (envelope→pitch depth)    |
| lfo_mod_depth  | int    | 0-255     | samSOUND "LFO amount" (LFO→pitch depth)        |
| port_rate      | int    | 0-255     | Portamento rate (TODO: investigate)            |
| port_depth     | int    | 0-255     | Portamento depth (TODO: investigate)           |

**samSOUND parameters NOT YET MAPPED:**
- Fix Freq: fixed frequency mode (bypasses note lookup)
- Absol. Detune: Y = absolute detune vs relative (chorusing)
- Pitch Bend: sensitivity to pitch bend controller
- Modul Wheel: sensitivity to mod wheel
- Kbd Amount: keyboard curve depth on frequency
- Dyn amount: velocity sensitivity on pitch
- Touch amount: after touch depth on frequency

### AmplitudeHandler (0x10) - 9 bytes

| Parameter     | Type | Range | Description              |
|---------------|------|-------|--------------------------|
| output_sel    | bool |       | Route to mix output      |
| copy_level    | bool |       | Copy level mode          |
| phase_inv     | bool |       | Phase invert             |
| base_level    | int  | 0-255 | Base level               |
| amplitude     | int  | 0-127 | Amplitude (0x7F max)     |
| env_enable    | bool |       | Envelope enable          |
| no_vel_scale  | bool |       | Disable velocity scaling |
| special_mode  | bool |       | Special mode             |
| mod_enable    | bool |       | Modulation enable        |
| kbd_curve     | int  | 0-7   | Keyboard curve           |
| eg_mode       | bool |       | EG mode                  |
| mod_type      | bool |       | 0=EG only, 1=LFO+EG      |
| mod_nb        | int  | 0-7   | Modulator number         |
| sustain       | int  | 0-255 | Sustain level            |
| velocity_sens | int  | 0-255 | Velocity sensitivity     |
| mod_amount    | int  | 0-255 | Modulation amount        |

### XferHandler (0x18) - 4 bytes

| Parameter | Type | Range | Description |
|-----------|------|-------|-------------|
| mix_enable | bool | | Store mix L/R to voice slot (preserve across amp updates) |
| mix_l | int | 0-7 | Left mix level |
| mix_r | int | 0-7 | Right mix level |

### SlotNopHandler (0x38) - 1 byte

No parameters - placeholder for unused slots.

### OutputHandler (0x20) - 4 bytes

| Parameter | Type | Range | Description |
|-----------|------|-------|-------------|
| flags | int | 0-255 | Output flags |

### XferWrapHandler (0x00) - Decision Handler (XFer, 4 bytes)

Decision handler for waveform/XFer entries. Purpose is the **skip capability**
for internal sinus waveforms at INIT time (not runtime).

**Behavior based on byte[3]:**
- `(byte[3] & 0xE0) == 0`: **SKIP mode** - no D-RAM write needed
  (internal sinus via WPHI+WSP instruction)
- `byte[3] bit 7 set`: **WRITE mode** - falls through to handler_18 for D-RAM write
  (external ROM waveform needs WF page in D-RAM)

| Parameter | Type | Range | Description |
|-----------|------|-------|-------------|
| dram_addr | int | 0-15 | D-RAM word address within slot |
| dram_word | int | 0-7FFFF | 19-bit D-RAM value |
| is_skip_mode | bool | | True if no D-RAM write (internal sinus) |
| is_write_mode | bool | | True if D-RAM write via handler_18 |

### XferHandler (0x18) - XFer Handler (4 bytes)

Always writes D-RAM. Used for mix routing and amplitude/waveform entries.

| Parameter | Type | Range | Description |
|-----------|------|-------|-------------|
| mix_enable | bool | | Store mix L/R to voice slot (preserve across amp updates, apply pan) |
| mix_l | int | 0-7 | Left mix level (bits 5:3 of byte 1) |
| mix_r | int | 0-7 | Right mix level (bits 2:0 of byte 1) |

**Dispatch byte bits:**
- bit 0: mix_enable - stores mix_lr to voice_slot[1] for preservation when amplitude updates
  rewrite D-RAM word. Also applies channel pan (CC#10) via apply_mix_lr()
- bits 4:3: modulation type (01=LFO, 10=EG, 11=LFO+EG)

**D-RAM word (bytes 1-3):**
- Byte 1: mix_lr (stored to voice slot if bit0 set)
- Byte 2-3: amp_lo/amp_hi (D-RAM value, amplitude bits)

**Waveform Word Format (for both handlers):**

```
| 18 | 17:9      | 8:0        |
| E  | WAVE      | FINAL_WAVE |
```

When bit 17=1 (internal waveform):
```
| 17  | 16 | 15 | 14:13 | 12 | 11:9 |
| 1   | R  | I  | SEL   | Z  | X    |
```

| Field | Description |
|-------|-------------|
| R | Ramp mode (0=sinus, 1=ramp) |
| I | Inversion (0=normal, 1=inverted) |
| SEL | 00=2×PHI, 01=constant, 10=PHI, 11=PHI/2 |
| Z | Zero output |

When bit 17=0 (external waveform):
- Bits 16:9 = 8-bit external waveform page number

---

## Modulator/Envelope Screen Layout (from samSOUND)

The original samSOUND editor uses a grid layout with modulators as columns:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ Modulator #   │   0    │    1   │    2   │   3    │  4     5     6     7    │
│ EG number     │     0  │      1 │     2  │     3  │                         │
│ No sustain    │     ·  │      · │     ·  │     ·  │                         │
│ Free run      │     ·  │      · │     ·  │     ·  │                         │
│ Reset         │     ·  │      · │     ·  │     ·  │                         │
│ LFO wave      │ Sin    │ Sin    │ Sin    │ Sin    │                         │
│ LFO attack    │     0  │     0  │     0  │     0  │                         │
│     speed     │     0  │    32  │     0  │    32  │                         │
│     delay     │     0  │     0  │     0  │     0  │                         │
│Kbd to EG rate │     ·  │     ·  │     ·  │     ·  │                         │
│Kbd to LFO spd │     ·  │     ·  │     ·  │     ·  │                         │
│    LFO attack │     ·  │     ·  │     ·  │     ·  │                         │
│LFO Kbd curve  │     0  │     0  │     0  │     0  │                         │
│ EG Kbd curve  │     0  │     0  │     0  │     0  │                         │
├─────────────────────────────────────────────────────────────────────────────┤
│         ┌Amp Rat┬Amp Rat┬Amp Rat┬Amp Rat┬Amp Rat┬Amp Rat┬Amp Rat┬Amp Rat    │
│ EG0     │127 99 │  0 50S│  0 72E│       │       │       │       │           │
│   1     │127 99 │  0 99S│  0 99E│       │       │       │       │           │
│   2     │127 99 │  0 50S│  0 74E│       │       │       │       │           │
│   3     │127 99 │  0 40E│       │       │       │       │       │           │
└─────────────────────────────────────────────────────────────────────────────┘
```

## Modulator Structure

**From samSOUND manual Section 4-3-1 vs our Modulator class:**

| Manual Parameter | Our Field | Status |
|------------------|-----------|--------|
| EG number | env_ptr (→ envelope index) | ✓ Mapped (pointer to envelope) |
| No sustain | nosustain | ✓ Mapped (ctrl bit4) |
| Free run | freerun | ✓ Mapped (ctrl bit5) |
| Reset | reset | ✓ Mapped (ctrl bit3) |
| LFO wave | lfo_wave | ✓ Mapped (ctrl bits2:0) |
| LFO attack | attack | ✓ Mapped (byte[4]) |
| LFO speed | rate | ✓ Mapped (byte[6]) |
| LFO delay | ? | ❌ Not found - may be in unknown8 (byte[8]) |
| Kbd to EG rate | ? | ❌ Not found - may be in flags2 bits5:0 |
| Kbd to LFO speed | ? | ❌ Not found |
| Kbd to LFO attack | ? | ❌ Not found |
| LFO Kbd curve | lfo_kbd_curve | ✓ Mapped (byte[11] bits7:4) |
| EG Kbd curve | eg_kbd_curve | ✓ Mapped (byte[11] bits2:0) |
| (depth) | depth | ✓ Mapped (byte[5]) |
| env_enable | env_enable | ✓ Mapped (ctrl bit7) |
| lsign | lsign | ✓ Mapped (ctrl bit6) |
| vel_output | vel_output | ✓ Mapped (flags2 bit7) |
| glfo_output | glfo_output | ✓ Mapped (flags2 bit6) |
| vel_level | vel_level | ✓ Mapped (byte[7]) |
| vel_mod_depth | vel_mod_depth | ✓ Mapped (byte[9]) |
| vel_mod_attack | vel_mod_attack | ✓ Mapped (byte[10]) |

**Missing fields (not in MS4 ROM data, may be in samSOUND .SND files):**
- LFO delay: unknown location (byte[8] is skipped by firmware, but may be used)
- Kbd to EG rate, Kbd to LFO speed, Kbd to LFO attack: flags not identified
- Candidates: flags2 bits5:0, byte[8], byte[11] bit3

---

## Envelope Structure

Variable-length, 3 bytes per segment (max 8 segments per EG):

| Field | Type | Description |
|-------|------|-------------|
| target_amp | int | Target amplitude (0-127) |
| rate | int | Transition rate (0-99 display, 0-31 internal) |
| action | int | 0=next, 2=sustain(S), 3=end(E), 4=loop(L) |

---

## Implementation Phases

### Phase 1: Core Editor (MVP)
- [x] Load program from ROM
- [x] Display DRAM handlers in collapsible list
- [x] Edit handler parameters with input fields (callbacks wired to dataclasses, modified state tracking)
- [x] Display modulator list with envelope references
- [x] Simple envelope segment editor (list view)
- [x] Save to minimal soundbank format (soundbank_builder.py)
- [x] Test functionality (Send to Device, Play Note via Test menu)
- [x] MIDI port selection (Test → MIDI Port submenu)
- [x] Keyboard shortcut F1 = send + play note

### TODO: Missing/Uncertain Parameter Mappings

**Frequency Object (PitchHandler) - from samSOUND manual Section 4-2-2:**

| Manual Parameter | Our Field | Status |
|------------------|-----------|--------|
| Detune (-127..+127) | pitch_detune | ✓ VERIFIED (Ghidra: byte 1, signed_multiply_chain for scaling) |
| Detone (semitones) | note_offset | ✓ VERIFIED (Ghidra: byte 2, signed offset to MIDI note) |
| Fix Freq (hex value) | ? | ❌ Not implemented - bypasses note-to-pitch lookup |
| Absol. Detune | ? | ❌ Not implemented - absolute vs relative flag |
| Pitch Bend | ? | ❌ Not in handler - per-channel bend at XRAM 0x1194 |
| Modul Wheel | ctrl_wheel | ✓ VERIFIED (Ghidra: byte 3 bit 6, mod wheel → pitch) |
| Portamento | ctrl_port | ✓ VERIFIED (Ghidra: byte 3 bit 5, MIDI CC#5/CC#65) |
| Raw mode | ctrl_raw | ⚠️ TODO: preserves slot[3] bits 2:0, purpose unclear |
| EG amount | eg_mod_depth | ✓ VERIFIED (Ghidra: byte 5 → voice_slot[5]) |
| LFO amount | lfo_mod_depth | ✓ VERIFIED (Ghidra: byte 6 → voice_slot[6]) |
| Kbd Amount | ? | ❌ TODO: may be in kbd_curve interaction |
| Dyn amount | ? | ❌ Velocity to pitch not implemented |
| Touch amount | ? | ❌ Aftertouch not implemented |
| Kbd curve | kbd_curve | ✓ VERIFIED (Ghidra: byte4 bits 6:5, selects 48-byte table) |
| Modul. Nb | mod_nb | ✓ VERIFIED (Ghidra: byte4 bits 2:0) |
| LFO Amount | lfo_enable + lfo_mod_depth | ✓ VERIFIED (bit4=enable, slot[6]=depth) |
| EG Amount | eg_enable + eg_mod_depth | ✓ VERIFIED (bit3=enable, slot[5]=depth) |
| ? | port_rate | ⚠️ TODO: byte 8 → R5 portamento rate, verify manual mapping |
| ? | port_depth | ⚠️ TODO: byte 9 → R6 portamento depth, verify manual mapping |

**Ghidra-verified byte layout (dram_config_handler_08_freq CODE:adbd):**
- Byte 0: dispatch (0x08 | flags)
- Byte 1: pitch_detune (signed, scaled via signed_multiply_chain)
- Byte 2: note_offset (signed semitone offset)
- Byte 3: ctrl flags (bit7=mod_enable, bit6=portamento, bit3=raw)
- Byte 4: modulation routing (bits 6:5=kbd_curve, bit4=lfo_enable, bit3=eg_enable, bits 2:0=mod_nb)
- Byte 5: eg_mod_depth (→ voice_slot[5] for periodic_voice_update)
- Byte 6: lfo_mod_depth (→ voice_slot[6] for periodic_voice_update)
- Byte 7: SKIPPED (double INC DPTR, firmware never reads this byte)
- Byte 8: port_rate (→ R5)
- Byte 9: port_depth (→ R6)

**Amplitude Object (AmplitudeHandler) - from samSOUND manual Section 4-2-4:**

| Manual Parameter | Our Field | Status |
|------------------|-----------|--------|
| Mix L (0-7) | XferHandler.mix_l or OutputHandler | ✓ Can be per-amp (XferHandler) or global (OutputHandler uses slot 15 spare bits) |
| Mix R (0-7) | XferHandler.mix_r or OutputHandler | ✓ Same - some algos define global mix in slot 15 |
| Direct | copy_level? | ? Uncertain - direct EG application |
| Ev. Int (internal) | ? | ❌ Read-only, SAM internal envelope |
| EG Mod | env_enable | ✓ Mapped |
| LFO Mod | mod_enable | ✓ Mapped |
| Wheel | ? | ❌ Mod wheel to amplitude not in handler |
| Amplit. | amplitude | ✓ Mapped (0-127) |
| LFO Am (depth) | ? | ❌ Separate from enable? |
| Kbd Am | ? | ❌ Keyboard curve depth to amplitude |
| Dyn Am | velocity_sens | ✓ Mapped |
| Tch Am | ? | ❌ Aftertouch (marked "under development" in manual) |
| K. Curve | kbd_curve | ✓ Mapped (0-7) |
| Mod. Nb | mod_nb | ✓ Mapped (0-7) |
| output_sel | ? | ? Our field - route to mix output |
| phase_inv | ? | ? Our field - not in manual |
| base_level | ? | ? Our field - separate from amplitude? |
| no_vel_scale | inverse of Dyn Am? | ? Uncertain |
| sustain | ? | ? Our field - not in manual |
| special_mode | ? | ? Unknown purpose |
| eg_mode | ? | ? Unknown purpose |
| mod_type | ? | ? 0=EG only, 1=LFO+EG per handler comments |

**Notes:**
- Manual describes freq/amp "objects" at high level; our handlers are lower-level D-RAM commands
- Some editor parameters (EG amount, LFO amount, Kbd Amount) may be computed at compile time and baked into handler bytes
- Touch (aftertouch) was "under development" in 1989 manual - may not be fully implemented
- Fix Freq mode would need special handling (bypass pitch table)
- Several flags in our handlers (special_mode, eg_mode, phase_inv) not documented in editor manual - may be firmware-internal

### Phase 1.5: Editable UI (Wire Widgets to Dataclasses)

**Goal**: Enable UI widgets to modify the underlying dataclass fields, then recompile to binary for testing.

#### Architecture

```
UI Widget (dpg.input_int, dpg.checkbox, etc.)
     │
     ↓ callback
Handler Update Function
     │
     ├── Get handler object from current program
     ├── Update the specific field (e.g., handler.pitch_detune = value)
     ├── Mark program as modified
     └── (Optional) Live preview: recompile and show hex
```

#### Widget Tagging Strategy

Each widget needs to identify which handler and field it controls:
```python
# During widget creation
dpg.add_input_int(
    label="Detune",
    default_value=handler.pitch_detune,
    callback=on_field_change,
    user_data={"handler_idx": idx, "field": "pitch_detune", "handler_type": "PitchHandler"}
)
```

#### Callback Implementation

```python
def on_field_change(sender, app_data, user_data):
    """Generic callback for all editable fields."""
    handler_idx = user_data["handler_idx"]
    field_name = user_data["field"]

    # Get handler from current program
    handlers = self.current_program.dram_handlers
    if handler_idx < len(handlers):
        handler = handlers[handler_idx]

        # Update field via setattr
        if hasattr(handler, field_name):
            setattr(handler, field_name, app_data)
            self.mark_modified()
```

#### Modified State Tracking

```python
class ProgramEditorState:
    def __init__(self):
        self.modified = False
        self.original_binary = None  # For comparison

    def mark_modified(self):
        self.modified = True
        self.update_title()  # Add * to window title

    def update_title(self):
        title = f"SAM8905 Program Editor - {self.current_program.name}"
        if self.modified:
            title += " *"
        dpg.set_viewport_title(title)
```

#### Compile Workflow

Before sending to device or saving:
```python
def compile_current_program(self) -> bytes:
    """Recompile all handlers to binary stream."""
    from dram_stream_compiler import compile_dram_stream

    # Collect all handlers in order
    handlers = self.current_program.dram_handlers

    # Compile to binary
    return compile_dram_stream(handlers)
```

#### Implementation Tasks

- [x] Add `user_data` tagging to all input widgets in `_create_*_handler_ui()` methods
- [x] Implement `on_field_change()` generic callback
- [x] Add modified state tracking to editor state
- [x] Update window title with `*` when modified
- [x] Add "Save" confirmation dialog when switching programs with unsaved changes
- [x] Wire "Send to Device" to use `compile_current_program()` instead of original binary
- [ ] Add hex preview panel showing compiled bytes (optional, for dev mode)

#### Field Type Mapping

| Widget Type | Handler Field Types |
|-------------|---------------------|
| `input_int` | int fields (detune, offset, amplitude, etc.) |
| `checkbox` | bool fields (ctrl_bend, env_enable, output_sel, etc.) |
| `combo` | enum-like ints (kbd_curve 0-7, mod_nb 0-7, etc.) |
| `slider_int` | clamped ranges (mix_l/mix_r 0-7, amplitude 0-127) |

#### Handler Classes to Update

| Handler | Editable Fields |
|---------|-----------------|
| PitchHandler | pitch_detune, note_offset, ctrl_bend, ctrl_wheel, ctrl_port, kbd_curve, lfo_enable, eg_enable, mod_nb, eg_mod_depth, lfo_mod_depth, port_rate, port_depth |
| AmplitudeHandler | base_level, amplitude, env_enable, no_vel_scale, mod_enable, kbd_curve, mod_nb, sustain, velocity_sens, mod_amount |
| XferHandler | mix_enable, mix_l, mix_r |
| XferWrapHandler | (read-only for now - complex D-RAM word semantics) |
| OutputHandler | flags |
| SlotNopHandler | (no editable fields) |

| Modulator | Editable Fields |
|-----------|-----------------|
| Modulator | nosustain, freerun, reset, lfo_wave, attack, rate, depth, lfo_kbd_curve, eg_kbd_curve |
| (EG# is read-only - requires pointer update) |

| Envelope | Editable Fields |
|----------|-----------------|
| EnvelopeSegment | target, rate, action (Next/Sustain/End/Loop) |

---

### Phase 1.6: Per-Device ROM Config

**Goal**: Replace hardcoded MS4 table offsets with a per-device ROM config, so program_editor and algo_editor can load any supported device ROM.

#### Current hardcoded values (MS4 v5 only)

`program_editor.py` line 99:
```python
tables = [
    (0x00C4, 46, "Simple"),
    # (0x0040, 66, "Multi"),
    # (0x0140, 119, "Sub"),
]
```

`algo_editor.py` line 90: same pattern.

#### Known ROM configs (from parse_programs_*.py)

| Device | ROM file | Ptr table | N programs | Undefined addr | Extra |
|--------|----------|-----------|-----------|----------------|-------|
| MS4 v5 | ms4_05_r1_0.bin | 0x0040 (all 247), 0x00C4 (simple 46) | 247 | 0x022E | Multi 0x0040/66, Sub 0x0140/119, zone tables 0xC8E3/0xCE33 |
| MS4 v6 | ms4_06_r1_1.bin | 0x0040 | 186 | 0x01B4 | Drum kit at 0x9F00 |
| XE9L | xe9l_v141.bin | 0x33AD | 171 | 0x001E | 8 algo slots via load_algo_table_1 |
| KF31 | kf31_ic7_630792l_v1_0.bin | 0x0040 | 253 | 0x0240 | Algo base 0x024C, 8 algos × 64 bytes |
| MAX1 | ic6_00.bin | 0x72D9 | 100 | 0x0000 | 27 algos at 0x2BC3, 3 drumsets |

Note: Keyfox10 uses ROM banking — needs special handling, not a target for now.

#### Tasks

- [ ] Create `RomConfig` dataclass with program table entries, undefined addr, zone table addrs, algo table info
- [ ] Create config instances for each device (populate from parse_programs_*.py constants)
- [ ] Add `--device` CLI arg (or auto-detect from ROM size/signature)
- [ ] Update `_scan_programs()` in both editors to use `RomConfig`
- [ ] Support multi/sub program tables (currently only Simple scanned)

### Phase 2: Visual Enhancements
- [ ] Envelope graph visualization
- [ ] Drag-and-drop handler reordering
- [ ] Modulator assignment UI (dropdown linking)
- [ ] Algorithm selection dropdown
- [ ] Keyboard/piano roll for testing

### Phase 3: Algorithm Editor
- [x] Visual A-RAM instruction viewer using DearPyGui node editor (see WIP_algo_editor.md) (2026-02-08)
- [ ] A-RAM instruction editing (hex input)
- [ ] Algorithm compiler from .ALG source format

### Phase 4: Integration
- [ ] MIDI input for live testing
- [ ] Real-time parameter tweaking via SAM emulator
- [ ] Export to ROM patch format
- [ ] Batch processing (modify multiple programs)

---

## DearPyGui Components

### Required Widgets
- `window` - Main window and panels
- `collapsing_header` - Handler sections
- `input_int`, `input_float` - Parameter editing
- `checkbox` - Boolean flags
- `combo` - Dropdowns (algorithm, modulator selection)
- `slider_int` - Range parameters
- `listbox` - Program/handler selection
- `plot` - Envelope visualization
- `table` - Structured data display

### Custom Widgets Needed
- Envelope graph editor (interactive plot with draggable points)
- Handler card (collapsible panel with handler-specific controls)
- Modulator-envelope link visualization

---

## File Formats

### Input
- MS4 ROM (`ms4_05_r1_0.bin`) - Read programs via program_parser
- Soundbank binary - Load packed programs

### Output
- Minimal soundbank (`.bin`) - For testing via RAM load
- JSON (`.json`) - Human-readable program definition
- ROM patch - For burning to EPROM

---

## Testing Strategy

1. **Round-trip test**: Load program → Edit → Save → Load → Compare
2. **Soundbank test**: Generate minimal soundbank, load in MAME
3. **Audio test**: MIDI note-on, verify SAM DRAM writes in log

---

## Dependencies

### Python Packages
- `dearpygui` - UI framework
- `python-rtmidi` - MIDI I/O (optional, for device testing)
- `mido` - MIDI message handling (optional, for device testing)

### Internal Modules
- `program_parser.py` - ROM parsing
- `dram_stream_compiler.py` - Handler compilation
- `editor/soundbank_builder.py` - Soundbank generation with pointer relocation
- `editor/midi_sender.py` - MIDI SysEx and note playback

---

## Notes

- The original samSOUND used 4 screens; we use a single-window layout with panels
- Algorithm visualization implemented in Phase 3 using DearPyGui node editor (2026-02-08)
- DearPyGui chosen for simpler setup and modern API
- UI scaling via `--scale` affects both font size and widget dimensions
- Status bar shows: status message, ROM filename, current MIDI port

---

## Running the Editor

```bash
cd sam8905/editor
python3 program_editor.py
```

With options:
```bash
python3 program_editor.py --rom /path/to/ms4_05_r1_0.bin --scale 1.5
```

Options:
- `--rom PATH` - ROM file to load (default: MS4 ROM)
- `--scale N` - UI scale factor (default: 2.0 for HiDPI)
- `--dev` - Enable dev mode (shows raw binary data for debugging)

---

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| F1 | Send current program to device + play test note (C4) |
| Shift+Up | Previous program in list |
| Shift+Down | Next program in list |

---

## MIDI/Test Functionality

### Test Menu

| Menu Item | Description |
|-----------|-------------|
| Send to Device | Build soundbank, send via SysEx, select program 112 |
| Play Note | Play C4 for 1 second on current MIDI port |
| MIDI Port → | Submenu to select output port |

### SysEx Protocol

Soundbanks are sent using:
- Manufacturer ID: 0x7D (non-commercial)
- Command: 0x01 (upload)
- Data: nibble-encoded binary (each byte → low nibble, high nibble)

The firmware receives the SysEx and writes the soundbank to RAM at 0x2000.

### Requirements

MIDI support requires:
```bash
pip install python-rtmidi mido
```

Without these, MIDI menu items show "(MIDI not installed)"
