# SAM8905 Sound Program Structure

**Date**: 2026-01-31
**Status**: Reference documentation
**Purpose**: Detail the firmware program data format, D-RAM handler byte layouts, and cross-reference with samSOUND editor parameters.

---

## Overview

SAM8905-based synthesizers (MS4, XE9L, MAX1, Keyfox10) store sound programs in ROM. Each program consists of:

1. **Header** (17+ bytes): Name, flags, pointers
2. **A-RAM algorithm data** (64 bytes): 32×15-bit DSP instructions
3. **Modulator data** (12 bytes per entry): LFO/envelope/velocity configuration
4. **D-RAM stream** (variable): Per-word initialization commands

The firmware parses this data at note-on to configure the SAM8905 DSP for sound generation.

---

## Program Header Format

| Offset | Size | Field         | Description                                             |
|--------|------|---------------|---------------------------------------------------------|
| 0-7    | 8    | `name`        | ASCII name (space-padded)                               |
| 8      | 1    | `null`        | Null terminator (0x00)                                  |
| 9      | 1    | `flags`       | bit7=complex_init, bits3:0=slot_count                   |
| 10-11  | 2    | `aram_ptr`    | A-RAM algorithm data pointer (little-endian)            |
| 12-14  | 3    | `kbd_scaling` | Keyboard scaling table config                           |
| 15+    | var  | `mod_ptrs`    | List of 2-byte modulator pointers (LE), NULL-terminated |
| N+     | var  | `dram_stream` | D-RAM handler stream (after 0x0000 terminator)          |

### Flags Byte (offset 9)

| Bit | Name | Description |
|-----|------|-------------|
| 7 | `COMPLEX_INIT` | Complex voice initialization required |
| 3:0 | `SLOT_COUNT` | Number of SAM D-RAM slots used (1-16) |

### Keyboard Scaling (offset 12-14)

Per-note amplitude adjustment via velocity_curve_lookup_maybe (CODE:B3C5).

| Byte | Field | Description |
|------|-------|-------------|
| 12 | `table_count` | Number of 48-byte scaling tables (0-4) |
| 13 | `ptr_lo` | Tables pointer low byte |
| 14 | `ptr_hi` | Tables pointer high byte |

Each scaling table is 48 bytes covering 96 notes (2 semitones per entry).
- When slot_index < table_count: use tables_ptr + slot_index × 48
- When slot_index >= table_count: use fallback table at ROM 0x9431

---

## A-RAM Algorithm Data

Located at the pointer in offset 10-11. Contains 32 × 16-bit words (64 bytes total), stored little-endian.

Each 15-bit instruction encodes:

| Bits | Field | Description |
|------|-------|-------------|
| 14:11 | `MAD` | D-RAM address within slot (0-15) |
| 10:9 | `Emitter` | Bus source: 0=RM, 1=RADD, 2=RP, 3=RSP |
| 8 | `WSP` | Multiplier modifier (conditional write) |
| 7 | `WA` | Write to A register |
| 6 | `WB` | Write to B register |
| 5 | `WM` | Write to D-RAM memory |
| 4 | `WPHI` | Write to PHI (phase) register |
| 3 | `WXY` | Write to X,Y multiplier inputs |
| 2 | `ClearB` | Clear B register |
| 1 | `WWF` | Write waveform select |
| 0 | `WACC` | Accumulate to output |

**Note**: Receiver bits are active LOW. A bit value of 0 means that receiver is selected.

### Emitter Operations

| Code | Name | Operation |
|------|------|-----------|
| 0 | RM | Read D-RAM at MAD address |
| 1 | RADD | Add A+B, optionally write to D-RAM |
| 2 | RP | Read multiplier product (X×Y) |
| 3 | RSP | Read scaled product and mix to output |

---

## D-RAM Handler Stream

The D-RAM stream encodes initialization for up to 16 D-RAM words per slot. Each handler is identified by bits 5:3 of the dispatch byte.

### Handler Dispatch

```
Dispatch byte format:
  Bit 7:   Terminator flag (1 = stream end)
  Bits 6:3: D-RAM address nibble
  Bits 5:3: Handler select
  Bits 2:0: Control flags
```

### Handler Summary

| Bits 5:3 | Handler | Bytes | CODE Address | Description |
|----------|---------|-------|--------------|-------------|
| 0x00 | Short write | 3-4 | CODE:AD8F | Direct D-RAM value |
| 0x08 | Pitch | 10 | CODE:ADBD | Frequency object setup |
| 0x10 | Y-value | 9 | CODE:B030 | Multiplier Y input setup |
| 0x18 | D-RAM write | 4 | CODE:B222 | D-RAM value with velocity mod |
| 0x20 | Output | 4 | CODE:B278 | Output routing (**terminates**) |
| 0x28 | Const 0x28 | 1 | CODE:B2D2 | Write constant 0x28 |
| 0x30 | Skip remaining | 1 | CODE:B2CF | Skip to end (**terminates**) |
| 0x38 | Const 0x38 | 1 | (inline) | Write constant 0x38 |

### Which Handler to Inspect First?

**Recommendation: Start with handler 0x10** (CODE:B030)

Reasons:
1. **Most complex voice slot setup**: Writes 7+ bytes defining envelope/modulation state
2. **Y register is multi-purpose**: Understanding how the Y value flows through the algorithm is key
3. **Velocity scaling logic**: Shows how firmware transforms editor values to D-RAM words
4. **Conditional paths**: Many code paths based on env_ctrl bits - reveals modulation architecture

**Handler 0x08** is simpler: pitch calculation is mostly table lookup + fine tune.

**Handler 0x18** is also important: shows how fixed values (transfer objects, fixed frequency) bypass the pitch table.

---

## Handler 0x08: Pitch (10 bytes)

**Address**: CODE:ADBD (`dram_config_handler_08`)

Configures a frequency object. Maps to samSOUND editor "Frequency Object" parameters.

### Stream Byte Layout

| Offset | Field | Description | Editor Parameter |
|--------|-------|-------------|------------------|
| 0 | `dispatch` | 0x08 + control bits | — |
| 1 | `vel_sens` | Velocity sensitivity (0-127) | **Dyn amount** |
| 2 | `note_offset` | Unsigned, added to MIDI note (octave-wrapped) | **Detone** |
| 3 | `ctrl_flags` | Control bits (see below) | Various |
| 4 | `bend_range` | Pitch bend range (& 0x7F) | **Pitch Bend** |
| 5-6 | `fine_tune` | Fine tune (16-bit LE) | **Detune** |
| 7 | `skip` | SKIPPED (unused) | — |
| 8 | `port_rate` | Portamento/modulation rate | — |
| 9 | `port_depth` | Portamento/modulation depth | — |

### Control Flags (byte 3)

| Bit | Name | Description | Editor |
|-----|------|-------------|--------|
| 7 | `MOD_ENABLE` | Enable modulation | **Modul. Nb** assigned |
| 5 | `PORTAMENTO` | Portamento active | — |
| 3 | `MIX_OVERRIDE` | Override mix bits | — |
| 0 | `FINE_MODE` | Fine pitch mode (×16 scaling) | **Absol. Detune** |

### Editor Cross-Reference

| Editor Parameter | Handler Field | Range | Notes |
|------------------|---------------|-------|-------|
| Detune | `fine_tune` (bytes 5-6) | -127 to +127 | Half-tone divided into 256 steps |
| Detone | `note_offset` (byte 2) | -63 to +63 | Semitone transposition |
| Fix Freq | N/A | 0x00000-0x3FFFF | Uses handler 0x18 instead |
| Absol. Detune | `ctrl_flags` bit 0 | Y/N | 1=absolute, 0=relative chorusing |
| Pitch Bend | `bend_range` (byte 4) | 0-127 | Typically 2 (±2 semitones) |
| Dyn amount | `vel_sens` (byte 1) | 0-127 | Velocity effect on pitch |

### Voice Slot Layout (8 bytes at voice_slot_base)

Written by handler for periodic modulation processing:

| Offset | Field | Description |
|--------|-------|-------------|
| +0 | `dispatch` | Handler ID + control bits |
| +1 | `pitch_lo` | Calculated pitch low byte |
| +2 | `pitch_mid` | Calculated pitch mid byte |
| +3 | `ctrl_hi` | ctrl_flags (bits 7:3) | pitch_hi (bits 2:0) |
| +4 | `bend_range` | Pitch bend range (bit 7 = portamento flag) |
| +5 | `fine_lo` | Fine tune low byte |
| +6 | `fine_hi` | Fine tune high byte |
| +7 | `direction` | Change detection indicator |

Additional portamento state (when enabled):

| Offset | Field | Description |
|--------|-------|-------------|
| +9 | `current_lo` | Current pitch low (glide position) |
| +10 | `current_mid` | Current pitch mid |
| +11 | `current_hi` | Current pitch high |
| +12 | `port_rate` | Portamento rate |
| +13 | `port_dir` | Glide direction indicator |
| +14 | `last_mod_lo` | Last modulation value (change detect) |
| +15 | `last_mod_hi` | Last modulation value high |

### Slot Mapping

If `_0_3 != 1` (not in special mode), the handler writes:
```
dram_slot_map[dram_slot_index++] = dram_address_counter
```

This tells `periodic_voice_update()` which D-RAM addresses need modulation updates.

---

## Handler 0x10: Y-Value / Multiplier Input (9 bytes)

**Address**: CODE:B030 (`dram_config_handler_10`)

Configures a value that becomes the Y input to the SAM multiplier. While the editor calls this "Amplitude", the actual usage depends on the algorithm:

- **Output amplitude**: When the algorithm uses `RSP, WACC` to accumulate X×Y to output
- **FM modulation depth**: When the Y value modulates another operator via `RP`
- **General multiplier**: Any multiplicative factor in the DSP algorithm

Maps to samSOUND editor "Amplitude Object" parameters.

### Stream Byte Layout

| Offset | Field | Description | Editor Parameter |
|--------|-------|-------------|------------------|
| 0 | `dispatch` | bit0=output_sel, bit1=copy_level, bit2=phase_inv | — |
| 1 | `base_level` | Base output level (0-63) | Part of **Amplit.** |
| 2 | `amplitude` | Y value (0-127), **0 = skip/NOP** | **Amplit.** |
| 3 | `env_ctrl` | Envelope control bits | **Direct**, **EG Mod**, etc. |
| 4 | `attack_rate` | Attack rate (bit3 = portamento flag) | Envelope attack |
| 5 | `unused` | Not read by handler | — |
| 6 | `sustain` | Sustain level (0-127) | Envelope sustain |
| 7 | `vel_sens` | Velocity sensitivity (0-127) | **Dyn Am** |
| 8 | `mod_amt` | Modulation amount (0-127) | **LFO Am** |

### Envelope Control (byte 3)

| Bit | Name | Description | Editor |
|-----|------|-------------|--------|
| 7 | `ENV_ENABLE` | Enable envelope processing | **EG Mod**="Y" |
| 6 | `NO_VEL_SCALE` | Disable velocity scaling | — |
| 4 | `SPECIAL_MODE` | Special envelope behavior | — |
| 3 | `ENV_GATE` | Envelope gated by key | — |
| 0 | `MOD_ENABLE` | Enable LFO modulation | **LFO Mod**="Y" |

### Editor Cross-Reference

| Editor Parameter | Handler Field | Range | Notes |
|------------------|---------------|-------|-------|
| Mix L | D-RAM word bits 5:3 | 0-7 | 6 dB steps, written by handler 0x18 or 0x20 |
| Mix R | D-RAM word bits 2:0 | 0-7 | 6 dB steps |
| Direct | `env_ctrl` bit 3 | Y/N | Jump vs ramp to initial level |
| Ev. Int | Read-only | — | SAM micro-programmed envelope |
| EG Mod | `env_ctrl` bit 7 | Y/N | Enable envelope generator |
| LFO Mod | `env_ctrl` bit 0 | Y/N | Enable LFO tremolo |
| Amplit. | `amplitude` (byte 2) | 0x00-0x7F | Base amplitude |
| Dyn Am | `vel_sens` (byte 7) | 0-127 | Velocity sensitivity |
| LFO Am | `mod_amt` (byte 8) | 0-127 | LFO depth |

### Voice Slot Layout (8 bytes at voice_slot_base)

| Offset | Field | Description |
|--------|-------|-------------|
| +0 | `dispatch` | Handler ID + control bits |
| +1 | `base_level` | Base level (mix bits in low 6) |
| +2 | `amplitude` | Final amplitude after velocity scaling |
| +3 | `env_ctrl` | Envelope control flags |
| +4 | `attack_rate` | Attack rate (& 0x1F) |
| +6 | `sustain` | Sustain level |
| +7 | `pre_scale_amp` | Amplitude before velocity scaling (if bit1 or ENV) |

### D-RAM Word Format

When the handler writes to SAM D-RAM:

```
D-RAM word (19 bits):
  bits 18:7  = Y register value (12-bit Q0.11 amplitude)
  bits 6     = Reserved
  bits 5:3   = mix_l (left output, 0-7)
  bits 2:0   = mix_r (right output, 0-7)
```

**Mix Level Attenuation**:
| Value | Attenuation |
|-------|-------------|
| 0 | -∞ (muted) |
| 1 | -36 dB |
| 2 | -30 dB |
| 3 | -24 dB |
| 4 | -18 dB |
| 5 | -12 dB |
| 6 | -6 dB |
| 7 | 0 dB (full) |

---

## Handler 0x18: D-RAM Write with Velocity (4 bytes)

Writes a direct value to D-RAM with optional velocity modulation. Used for transfer objects and fixed frequency.

### Byte Layout

| Offset | Field | Description |
|--------|-------|-------------|
| 0 | `dispatch` | 0x18 + flags |
| 1 | `value_lo` | D-RAM value low byte |
| 2 | `value_hi` | D-RAM value high byte |
| 3 | `vel_sens` | Velocity sensitivity (0-127) |

### Usage

- **Transfer Objects** (XFER): Constant values like filter coefficients, initial addresses
- **Fixed Frequency**: Bypass note-to-pitch, write hex value directly
- **Mix Override**: Write mix_l/mix_r bits with velocity scaling

### Editor Cross-Reference

| Editor Parameter | Description |
|------------------|-------------|
| Fix Freq | Write 19-bit pitch value directly (up to 0x3FFFF = 22.05 kHz) |
| XFER objects | Algorithm-specific constants shown on SCREEN 2 |

---

## Handler 0x20: Output Routing (4 bytes)

Configures output routing. **Terminates** the D-RAM dispatch loop.

### Byte Layout

| Offset | Field | Description |
|--------|-------|-------------|
| 0 | `dispatch` | 0x20 |
| 1 | `route1` | Voice page offset 0xF9 |
| 2 | `route2` | Voice page offset 0xFA |
| 3 | `route3` | Voice page offset 0xFB bits 2:0 |

### Route3 Status Bits

| Bit | Name | Description |
|-----|------|-------------|
| 5 | `VOICE_ACTIVE` | Voice is actively playing |
| 2:0 | `ROUTING` | Output routing configuration |

---

## Handler 0x00: Short D-RAM Write (3-4 bytes)

Writes a D-RAM value directly with minimal overhead.

### Byte Layout

| Offset | Field | Description |
|--------|-------|-------------|
| 0 | `dispatch` | 0x00-0x07 |
| 1 | `value_lo` | D-RAM value low byte |
| 2 | `value_hi` | D-RAM value high byte |
| 3 | `extra` | Optional 4th byte if (byte3 & 0xE0) == 0 |

---

## Modulation Data Flow

The handlers set up voice slot data that `periodic_voice_update()` uses for real-time modulation.

### Init → Update → D-RAM Flow

```
┌─────────────────────────────────────────────────────────────────────┐
│                     NOTE-ON (dram_config_handler_*)                  │
├─────────────────────────────────────────────────────────────────────┤
│  1. Parse stream bytes from ROM                                      │
│  2. Store base values in voice_slot[0:7]                            │
│  3. Write dram_slot_map[idx] = dram_address  (for periodic lookup)  │
│  4. Write initial value to SAM D-RAM                                │
└─────────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│               PERIODIC (~90Hz, periodic_voice_update CODE:9BA7)      │
├─────────────────────────────────────────────────────────────────────┤
│  For each mapped slot:                                               │
│    1. Read dram_address from slot_map[0x70+idx]                     │
│    2. Read base value from voice_slot[1:3]                          │
│    3. Get modulation from LFO/envelope block                        │
│    4. Check slot[14:15] - skip if modulation unchanged              │
│    5. Compute: final = base + (modulation × base >> scale)          │
│    6. Write final value to SAM D-RAM                                │
└─────────────────────────────────────────────────────────────────────┘
```

### Key Functions in Update Path

| Function | Address | Purpose |
|----------|---------|---------|
| `periodic_voice_update` | CODE:9BA7 | Main update loop, iterates mapped slots |
| `modulation_write_dram` | CODE:9FCD | Apply pitch modulation, write to D-RAM |
| `dram_slot_amplitude_update` | CODE:A18F | Apply Y-value modulation |
| `dram_slot_portamento_update` | CODE:A33E | Pitch glide processing |
| `envelope_tick_volume` | CODE:A403 | Advance envelope state |

### Voice Slot as Modulation State

The 8-byte voice slot stores:
- **Base value** (bytes 1-3): The target pitch/Y-value calculated at note-on
- **Control flags** (byte 3/4): Which modulations are enabled
- **Modulation cache** (bytes 14-15): Last modulation value for change detection

The slot is essentially a "shadow register" - the firmware updates D-RAM only when modulation changes, avoiding redundant SAM writes.

---

## Modulator Data (12 bytes per entry)

Located at pointers in offset 15-16, 17-18, etc. (NULL-terminated list).
Configures LFO and envelope for one D-RAM slot. Editor manual calls these "Modulators" (SCREEN 3).

**Note**: Verified via Ghidra analysis of `voice_init_copy_and_envelope` (CODE:AB73).
7 bytes are copied to XRAM slot, 5 additional bytes are read in-place for velocity modulation.

### Byte Layout

| Offset | Field | Description |
|--------|-------|-------------|
| 0-1 | `env_ptr` | Envelope segment table pointer (LE) |
| 2 | `ctrl` | Control flags (bit7=ENV_ENABLE, bit6=LEVEL_SIGN, bits6,3=clear_condition) |
| 3 | `reserved` | Reserved (always 0x00 in MS4) |
| 4 | `attack` | Envelope sustain/attack parameter |
| 5 | `depth` | Envelope depth/modulation parameter |
| 6 | `rate` | Envelope rate → processed to slot[10:11] via shift (rate << 2) |
| 7 | `vel_level` | Velocity-to-level modifier (signed, multiplied with velocity curve) |
| 8 | `skipped` | Skipped by firmware |
| 9 | `vel_mod_depth` | Velocity mod amount for slot[5] |
| 10 | `vel_mod_attack` | Velocity mod amount for slot[4] |
| 11 | `vel_type` | Velocity mod type/rate (used as param to velocity_curve_lookup) |

**Note**: Bytes 7-11 are all zeros in MS4 ROM (velocity modulation of envelope not used).

### Control Flags (byte 2)

| Bit | Name | Description |
|-----|------|-------------|
| 7 | `ENV_ENABLE` | If set, triggers envelope rate/level processing |
| 6 | `LEVEL_SIGN` | ORs 0x80 into slot[0xC] |
| 6,3 | `CLEAR_COND` | If (byte & 0x48) != 0x40, clears slot[8:9] |

### Editor Cross-Reference (Modulators - SCREEN 3)

| Editor Parameter | Modulator Field | Notes |
|------------------|-----------------|-------|
| EG number | `env_ptr` (bytes 0-1) | Points to envelope table |
| LFO attack | `attack` (byte 4) | LFO onset time |
| LFO speed | `rate` (byte 6) | LFO rate |
| LFO depth | `depth` (byte 5) | Modulation amount |

---

## Voice Page Layout (XRAM)

Each voice occupies a 256-byte XRAM page:

| Offset | Size | Description |
|--------|------|-------------|
| 0x00-0x6F | 112 | LFO/Envelope blocks (7 × 16 bytes) |
| 0x70-0x7F | 16 | D-RAM slot mapping |
| 0x80-0xFF | 128 | D-RAM modulation state (8 bytes × 16 slots) |

### LFO/Envelope Block (16 bytes each)

| Offset | Size | Field |
|--------|------|-------|
| 0-1 | 2 | Envelope segment table pointer |
| 2 | 1 | Control flags |
| 3 | 1 | Reserved |
| 4 | 1 | Attack/sustain parameter |
| 5 | 1 | Depth/modulation parameter |
| 6 | 1 | Current envelope level (0-127) |
| 7 | 1 | LFO output value (signed) |
| 8-9 | 2 | Phase accumulator |
| 10-11 | 2 | Rate |
| 12 | 1 | Envelope control |
| 13-15 | 3 | Current envelope segment |

### D-RAM Modulation State (8 bytes per slot)

| Offset | Field | Description |
|--------|-------|-------------|
| 0 | `type` | Modulation type (0x08=pitch, 0x10=amp, etc.) |
| 1-3 | `base_value` | Base pitch/amplitude (19-bit) |
| 4 | `port_rate` | Portamento rate |
| 5 | `port_depth` | Portamento depth |
| 6 | `ctrl_flags` | Control flags |
| 7 | `param` | Parameter (bend range for pitch) |

---

## D[15] (param15) Control Word

D-RAM word 15 has special significance for voice control:

| Bits | Field | Description |
|------|-------|-------------|
| 17 | Reserved | (spare bit) |
| 11 | `IDLE` | Slot inactive when set |
| 10:8 | `ALG_SELECT` | Algorithm selection (0-7) |
| 7:0 | `WF_DATA` | Waveform data (readable by WWF) |

---

## Envelope Segment Format

Envelope tables contain 3-byte segments:

| Byte | Field | Description |
|------|-------|-------------|
| 0 | `target` | Target amplitude (0-127) |
| 1 bits 7:3 | `rate` | Rate to reach target (1-31) |
| 1 bits 2:0 | `action` | Action at target |

### Action Codes

| Code | Action |
|------|--------|
| 0 | Advance to next segment |
| 1 | Reserved |
| 2 | Sustain (hold until key-off) |
| 3 | Stop (envelope complete) |
| 4 | Loop start |
| 5-7 | Reserved |

### Editor Cross-Reference (Envelope Generators - SCREEN 3)

| Editor Parameter | Segment Field |
|------------------|---------------|
| Amplitude | `target` (byte 0) |
| Rate | `rate` (byte 1 bits 7:3) |
| S (sustain) | `action` = 2 |
| L (loop) | `action` = 4 |
| E (end) | `action` = 3 |

---

## Fixed-Point Formats

### Q0.11 (SAM8905 Native)

The SAM8905 uses signed Q0.11 fixed-point throughout:

- 12 bits total: 1 sign + 11 fractional
- Range: -1.0 to +0.99951171875
- Encoding:
  - `0x7FF` = +2047 = max positive (~+1.0)
  - `0x000` = 0
  - `0x800` = -2048 = most negative (-1.0)

### Pitch (19-bit)

D-RAM pitch words are 19-bit phase increments:

- Frequency = 0.084114 × pitch_value Hz
- Middle C (261.63 Hz) ≈ 0x00C22
- Max frequency (0x7FFFF) ≈ 43.9 kHz

### Amplitude with Mix (19-bit D-RAM word)

When read with WXY+WSP:

```
bits 18:7 = Y register (12-bit Q0.11)
bits 5:3  = mix_l (3-bit, 0-7)
bits 2:0  = mix_r (3-bit, 0-7)
```

---

## Algorithm Object Assignments

Each algorithm defines which D-RAM words serve which purposes. Determined by A-RAM instruction analysis.

### Example: Simple Sine (6 instructions)

| D-RAM | Purpose | Instructions |
|-------|---------|--------------|
| D[0] | Pitch increment | RM 0, WB |
| D[1] | Amplitude + mix | RM 1, WXY, WSP |
| D[2] | Phase accumulator | RM 2, WA; RADD 2, WM; RM 2, WPHI, WSP |

### Example: Algorithm 027A (dpiano27)

More complex FM algorithm with multiple operators:

| D-RAM | Purpose | Notes |
|-------|---------|-------|
| D[0] | Carrier phase accumulator | |
| D[1] | Carrier pitch increment | |
| D[4] | Carrier amplitude | WWF active |
| D[5] | Modulator amplitude | |
| D[10] | Modulation index | WWF active |
| D[15] | Control + waveform | IDLE, ALG_SELECT |

---

## Firmware Function Reference

### Program Loading

| Function | Address | Description |
|----------|---------|-------------|
| `dram_param_processor` | CODE:AA9A | Main D-RAM stream parser |
| `dram_config_dispatch` | CODE:AB4C | Handler dispatch loop |
| `dram_config_handler_08` | CODE:ADBD | Pitch handler (10 bytes) |
| `dram_config_handler_10` | CODE:B030 | Amplitude handler (9 bytes) |
| `dram_config_handler_18` | CODE:B222 | D-RAM write handler (4 bytes) |
| `dram_config_handler_20` | CODE:B278 | Output routing handler (4 bytes) |

### Voice Management

| Function | Address | Description |
|----------|---------|-------------|
| `voice_note_init_dram` | CODE:A89B | Initialize D-RAM for new note |
| `voice_init_copy_and_envelope` | CODE:AB73 | Copy params + init envelopes |
| `voice_trigger_note` | CODE:A834 | Handle MIDI note-on |
| `voice_deactivate` | CODE:A69C | Deactivate voice |

### Periodic Update

| Function | Address | Description |
|----------|---------|-------------|
| `periodic_voice_update` | CODE:9BA7 | Timer-driven modulation |
| `modulation_write_dram` | CODE:9FCD | Apply pitch modulation |
| `dram_slot_amplitude_update` | CODE:A18F | Apply amplitude modulation |
| `dram_slot_portamento_update` | CODE:A33E | Pitch glide processing |
| `envelope_tick_volume` | CODE:A403 | Advance envelope |

---

## Quick Reference: Editor → Handler Mapping

### SCREEN 2 - Objects Definition

| Object Type | Handler | Bytes | Key Parameters |
|-------------|---------|-------|----------------|
| Frequency (DPHI) | 0x08 | 10 | detune, detone, bend_range, vel_sens |
| Amplitude (DA) | 0x10 | 9 | amplitude, mix_l, mix_r, vel_sens |
| Transfer (XFER) | 0x18 | 4 | direct value, vel_sens |
| Special (WF, MIXL/R) | 0x20 | 4 | routing, voice active flag |
| Phase (PHI) | — | — | Initial phase via D-RAM word write |

### SCREEN 3 - Modulators and Envelopes

| Parameter | Modulator Byte | Notes |
|-----------|----------------|-------|
| EG number | bytes 0-1 (env_ptr) | Points to envelope table |
| LFO wave | byte 2 bits 2:0 | sine, saw up, saw down, square, S&H |
| LFO attack | byte 4 | Onset time |
| LFO speed | byte 6 | Rate |
| LFO delay | (computed) | Via attack ramp |

### SCREEN 4 - Keyboard Curves

Keyboard curves are stored separately and looked up via `velocity_curve_lookup` (CODE:B3C5).
The curve number is stored in handler 0x08 or 0x10 control bytes.

---

## Parsing Tools

| Script | Device | Output |
|--------|--------|--------|
| `parse_programs.py` | Common module | — |
| `ms4_parse_programs.py` | MS4 | `ms4_programs.py` |
| `parse_programs_xe9l.py` | XE9L | `xe9l_programs.py` |
| `parse_programs_max1.py` | MAX1 | `max1_programs.py` |
| `parse_programs_kf10.py` | Keyfox10 | `kf10_programs.py` |

Usage:
```bash
cd sam8905
python3 ms4_parse_programs.py  # Outputs to ms4_programs.py
```

---

## Related Documentation

- `WIP_samsound_editor_manual.md` - DREAM S.A. editor manual transcription
- `WIP_sam_control.md` - Python control layer implementation notes
- `WIP_sam_firmware_port.md` - C firmware port documentation
- `sam8905_programmers_guide.md` - SAM8905 hardware reference
- `parse_programs.py` - Program extraction common module

---

## Research Notes: Keyboard Scaling Tables (CORRECTED)

**Date**: 2026-02-05
**Status**: Verified via Ghidra analysis of `velocity_curve_lookup_maybe` (CODE:B3C5)

### Previous Interpretation Was Wrong

The earlier interpretation of bytes 12-14 as "layer program index" and "zone table pointer" was **completely incorrect**. These bytes have nothing to do with program layering or multisampling.

### Correct Interpretation: Keyboard Scaling

The `velocity_curve_lookup_maybe` function (CODE:B3C5) reveals the true purpose:

| Offset | Field | INTMEM | Description |
|--------|-------|--------|-------------|
| 12 | `kbd_scaling_count` | 0x4B | Number of 48-byte keyboard scaling tables |
| 13-14 | `kbd_scaling_ptr` | 0x43:0x44 | Pointer to first scaling table (LE) |

### How Keyboard Scaling Works

Each scaling table is exactly **48 bytes**, providing amplitude adjustment values for the entire keyboard:
- 48 entries cover 96 notes (MIDI notes 12-107)
- Each entry covers 2 semitones: `index = (midi_note - 12) >> 1`
- Values are subtracted from amplitude (0 = no change, higher = quieter)

The `velocity_curve_lookup_maybe(slot_index)` function:
```c
if (slot_index < kbd_scaling_count) {
    // Use custom table at kbd_scaling_ptr + (slot_index * 48)
    table_addr = kbd_scaling_ptr + slot_index * 48;
} else {
    // Use fallback table at ROM 0x9431
    table_addr = 0x9431 + slot_index * 48;
}
note_index = clamp((midi_note - 12) >> 1, 0, 47);
return table_addr[note_index];
```

### MS4 ROM Data Layout (Corrected)

| Region | Address Range | Size | Description |
|--------|---------------|------|-------------|
| A-RAM algorithms | 0x027A - 0x067A | 1KB | 17 algorithms × 64 bytes |
| Envelope tables | 0x06BA - 0x0B7B | 1.2KB | Shared envelope segment data |
| Modulators | 0x0B90 - 0x18C8 | 3.4KB | 12-byte modulator entries (7 copied + 5 velocity) |
| **Kbd scaling tables** | 0x18D4 - 0x45A4 | 11.5KB | 48-byte tables for per-note amplitude |
| Fallback scaling | 0x9431 | 48 | Linear fallback table (0-47) |

### Distribution in MS4_05 ROM

| Count | Programs | Description |
|-------|----------|-------------|
| 0 | 31 | No custom scaling (uses fallback) |
| 1 | 159 | 1 scaling table (48 bytes) |
| 2 | 35 | 2 scaling tables (96 bytes) |
| 3 | 3 | 3 scaling tables (144 bytes) |
| 4 | 1 | 4 scaling tables (192 bytes) |

### Example: dpiano27

```
kbd_scaling_count = 1
kbd_scaling_ptr = 0x45A4

Table at 0x45A4 (48 bytes):
  Notes 12-35:  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0  (no attenuation)
  Notes 36-59:  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
  Notes 60-83:  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
  Notes 84-107: 254, 246, 238, 232, 224, 216, 208, 200, 190, 182, 172, 162
                (progressively quieter in high register)
```

### Multisampling is Separate (flags bit 7)

Multisampling (different samples per note range) is handled by `voice_note_zone_process` when **flags bit 7** is set. In MS4_05 ROM, **no programs** use this feature (all have flags bit 7 = 0).

The zone process reads note_lo/note_hi from program+0x0C and uses per-note entries at offset 0x26, but this is independent of keyboard scaling.

### Parser Field Naming

The current 'layer' wrapper is misleading. Should be renamed:

```python
# Current (wrong)
'layer': {'zone_table_ptr': 1, 'param_ptr': 0x45A4}

# Correct
'kbd_scaling': {'table_count': 1, 'tables_ptr': 0x45A4}
```

---

## Multisample Sub-Program Structure (2026-02-05)

### Discovery: Sub-Program Pointer Table

Investigation of dpiano programs revealed a **sub-program pointer table** at ROM address **0x0140** (MS4_05), separate from the main program table at 0x0040.

### Table Structure

| Table           | Address | Entries | Purpose                                            |
|-----------------|---------|---------|----------------------------------------------------|
| Multi programs  | 0x0040  | 66      | 'multi' entry-point programs (MIDI Program 0-65)   |
| Simple programs | 0x00C4  | ~46     | 'simple' programs (MIDI 66+)                       |
| Sub-programs    | 0x0140  | 100+    | Zone sub-programs for multisampling/keyboard zones |

### dpiano Sub-Programs

The dpiano family consists of:

**Entry-point programs** (in main table, accessible via MIDI):
- dpiano27 at index 0 (0x926A) - default piano sound
- dpiano7 at index 64 (0x745C)
- dpiano37 at index 65 (0x9006)

**Sub-programs** (in sub-table at 0x0140):
- dpiano1-6 at indices 0-5 → for dpiano7
- dpiano21-26 at indices 106-111 → for dpiano27
- dpiano31-36 at indices 113-118 → for dpiano37

### Sub-Program Structure

Each dpiano sub-program has:
- Same basic header format as entry-point programs
- Different A-RAM algorithm (0x02BA for most, 0x027A for dpiano6/7/36/37)
- Different pitch handler note_offset values (for transposition)
- Different modulator data pointers

Pitch offsets for dpiano1-7:
```
dpiano1: -15, dpiano2: +29, dpiano3: +41, dpiano4: -13,
dpiano5: -44, dpiano6: +16, dpiano7: 0 (no transposition)
```

### Linkage Mechanism - FOUND! (2026-02-05)

The zone/split processing is in `handle_note_on_off` (CODE:B75F), NOT `voice_note_zone_process`.

**Key Data Structures:**

| Address | Size | Purpose |
|---------|------|---------|
| INTMEM 0x57-0x5A | 4 bytes | Per-channel zone config index (0xFF = disabled) |
| 0xC8E3 | 16×N | Split point table (note thresholds per zone config) |
| 0xCE33 | 16×N | Sub-program index table (global indices into 0x0040) |

**Algorithm in handle_note_on_off:**
1. Get zone config index from `INTMEM[0x57 + channel]`
2. If 0xFF, skip zone processing (programs 66+)
3. Loop through split points at `0xC8E3 + (config × 16)`
4. Find zone where `note < split_point[zone]`
5. Look up sub-program global index from `0xCE33 + (config × 16) + zone`
6. Use that index with `DATA_program_ptr_table` (0x0040) to get program address

**Example: Piano (Zone Config 0)**

| Zone | Split Point | Sub-Prog Index | Program |
|------|-------------|----------------|---------|
| 0 | <44 | 234 (0xEA) | dpiano21 |
| 1 | <49 | 235 (0xEB) | dpiano22 |
| 2 | <55 | 236 (0xEC) | dpiano23 |
| 3 | <65 | 237 (0xED) | dpiano24 |
| 4 | <80 | 238 (0xEE) | dpiano25 |
| 5 | <93 | 239 (0xEF) | dpiano26 |
| 6 | ≥93 | 0 (0x00) | dpiano27 |

**Global Index Calculation:**
- Index 0-65: Main programs at `0x0040 + (idx × 2)`
- Index 66-127: Extended programs
- Index 128+: Sub-programs at `0x0140 + ((idx-128) × 2)`

Example: Index 234 → `0x0040 + (234 × 2)` = `0x0040 + 0x1D4` = `0x0214` → dpiano21

---

### Parser TODO

- [x] ~~Decode zone table format~~ - These are keyboard scaling tables, not zone tables
- [x] Rename field from zone_table_ptr to kbd_scaling (2026-02-05)
- [x] Update parse_programs.py to use correct field names (2026-02-05)
- [x] Add multisample parsing to parse_programs.py (2026-02-05)
- [x] Create multisample_analysis.ipynb notebook (2026-02-05)
- [ ] Regenerate all program exports with corrected naming
