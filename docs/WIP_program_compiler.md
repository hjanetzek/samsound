# SAM8905 Program Compiler

## Goal

Create `program_compiler.py` that compiles human-readable sound program descriptions into binary data compatible with MS4/Keyfox10 firmware.

## Program Binary Structure (MS4)

From `parse_programs.py` and firmware analysis:

```
Offset  Size  Description
------  ----  -----------
0-7     8     ASCII name (space-padded)
8       1     Null terminator (0x00)
9       1     Flags: bit7=complex_init, bits3:0=SAM_slot_count
10-11   2     A-RAM data pointer (little-endian)
12      1     kbd_scaling_count (keyboard scaling tables, 0=none, 1-N=count)
13-14   2     kbd_scaling_ptr (keyboard scaling table pointer, LE)
15+     var   DRAM stream data
```

## DRAM Stream Handlers

### handler_08: Pitch (10 bytes)
```
Byte 0: dispatch (0x08 | flags)
Byte 1: pitch_detune (signed, scaled ~0.78x and added to pitch)
Byte 2: note_ofs (signed, added to MIDI note for pitch lookup)
Byte 3: ctrl
        bit7 (0x80): MOD - modulation enable
        bit6 (0x40): PORT - portamento enable  [VERIFIED: was documented as bit5]
        bit3 (0x08): RAW - raw mode, preserve slot[3] bits 2:0
        bits2:0: mix value (when RAW set)
Byte 4: modulation routing (stored & 0x7F to voice_slot[4])
        bits6:5: kbd_curve (keyboard scaling curve 0-3)
        bit4: eg_mode
        bit3: mod_type (0=EG only, 1=LFO+EG)
        bits2:0: mod_nb (modulator number 0-7)
Byte 5: eg_mod_depth (samSOUND "EG amount", → voice_slot[5])
Byte 6: lfo_mod_depth (samSOUND "LFO amount", → voice_slot[6])
Byte 7: (SKIPPED - firmware does double INC DPTR, never reads this byte)
Byte 8: port_rate (portamento rate → R5)
Byte 9: port_depth (portamento depth → R6)
```

### handler_10: Amplitude (9 bytes)
```
Byte 0: dispatch (0x10 | flags)
        bit0: output_sel (enables mix from dram_config_apply_mix_lr)
        bit1: copy_level
        bit2: phase_inv (dual-write path)
Byte 1: base_level
Byte 2: amplitude (0x7F = max)
Byte 3: env_ctrl
        bit7: envelope_enable
        bit6: no_velocity_scaling
        bit4: special_mode
        bit0: modulation_enable
Byte 4: attack
        bit7:5: kbd_curve
        bit4: eg_mode
        bit3: mod_type (0=EG only, 1=LFO+EG) - CRITICAL for voice_active!
        bit2:0: mod_nb (modulator number 0-7)
Byte 5: (unused)
Byte 6: sustain_level
Byte 7: velocity_sensitivity
Byte 8: modulation_amount
```

### handler_18: Mix/D-RAM Write (4 bytes)
```
Byte 0: dispatch (0x18 | flags)
        bit4:3: modulation type (01=LFO, 10=EG, 11=LFO+EG)
        bit0 (0x01): mix_enable - store mix L/R to voice slot for preservation across amp updates
                     Also applies channel pan (CC#10) via apply_mix_lr(). [RENAMED: was vel_attn]
Byte 1: mix_lr (bits 5:3 = mix_l, bits 2:0 = mix_r) - stored to voice slot if bit0 set
Byte 2: amp_lo - D-RAM value low byte (amplitude bits 14:7)
Byte 3: amp_hi - D-RAM value high byte (amplitude bits 18:15)
NOTE: Amplitude starts as 0, periodic_voice_update fills it via dram_slot_amplitude_update
```

### handler_20: Output Routing / Terminate (4 bytes)
```
Byte 0: 0x20 | flags
Byte 1: output_route_1 → XRAM voice_page+0xF9
Byte 2: output_route_2 → XRAM voice_page+0xFA
Byte 3: bits 2:0 → XRAM voice_page+0xFB (merged with existing high bits)
TERMINATES the dispatch loop (does not call back to dram_config_dispatch)
```

### handler_38: Skip (1 byte)
```
Byte 0: 0x38
```
Advances D-RAM slot without writing (used for phase accumulator slots).

### handler_00: Short/Decision Handler (3-4 bytes)
```
Byte 0: dispatch (0x00-0x07)
Byte 1: data_lo
Byte 2: data_mid
Byte 3: (conditional - see below)
```

**Behavior based on byte[3]:**
- `(byte[3] & 0xE0) == 0`: 4-byte skip mode - advances 4 bytes, NO D-RAM write (24 cases in ROM)
- `byte[3] bit 7 set`: Falls through to handler_18 which writes D-RAM (124 cases in ROM)
- `(byte[3] & 0xE0) != 0, bit 7 clear`: 3-byte mode - **NEVER USED in ROM** (dead code path)

**ROM usage:** Always dispatch byte 0x00 (no modulation, no mix preservation)

**Interpretation (BEST GUESS):**
Both paths consume 4 bytes, but:
- **Skip mode (byte[3]=0x04)**: Internal sinus waveform - no D-RAM write needed
  because A-RAM algorithm uses WPHI+WSP which forces WF=0x100 (internal sinus)
- **Write mode (byte[3]=0x80)**: External ROM waveform - D-RAM write needed to store
  WF page number in the slot (used by WWF instruction)

Evidence: Programs using same algorithm (0x027A) differ only in byte[3]:
- dcoros7, dsaxs6, etc: byte[3]=0x04 → skip (likely internal waveform)
- dpiano27, dchorg1h: byte[3]=0x80 → write WF=64 or WF=0 (external waveform)

**Purpose of handler_00 vs handler_18:**
The distinction is at **init time only**, not runtime:
- handler_00 can **skip** D-RAM write (4-byte skip mode when byte[3] & 0xE0 == 0)
- handler_18 always writes D-RAM

Both store dispatch byte to `voice_slot_base`, but periodic_voice_update (CODE:9BA7) treats them identically:
```c
slot_type = *(byte *)(ushort)i3b_voice_slot_base & 0x38;
// 0x00 & 0x38 = 0x00 → pitch mod + amplitude update
// 0x18 & 0x38 = 0x18 → pitch mod + amplitude update (same path!)
```

The real purpose of handler_00 is the **skip capability** for internal sinus waveforms
that don't need a D-RAM entry (WPHI+WSP instruction handles waveform selection).

**Common pattern for waveform (Xfer) entries:**
Stream: `00 00 80 80` where last `80` is terminator
- handler_00 sees byte[3]=0x80 (bit 7 set), falls through to handler_18
- handler_18 writes D-RAM word 0x808000
- WF register (bits 17:9) = 64 = external waveform page 64

**D-RAM word format for waveform entries:**
```
| 19:18 | 17:9          | 8:0        |
| --    | WF            | FINAL_WAVE |

WF register (bits 17:9):
  Bit 8: 1=internal sinus/ramp, 0=external ROM waveform
  Bits 7:0: waveform page/parameters
```

### handler_18 dispatch byte behavior
```
Dispatch byte bits:
  bit 0: mix preservation - stores mix_lr to voice_slot, calls apply_mix_lr()
  bits 4:3: modulation type (01=LFO, 10=EG, 11=LFO+EG)
  bits 2:1: unused?

ROM usage:
  0x00: 148 times (via handler_00 fallthrough) - waveform entries, no modulation
  0x18: 885 times (direct) - amplitude/mix with LFO+EG modulation
  0x19:  81 times (direct) - amplitude/mix with modulation + mix preservation
```

## A-RAM Algorithm Format

32 instructions per algorithm (44.1kHz mode), 15-bit each, stored as 16-bit LE words.

### Instruction Encoding
```
[14:11] = MAD (D-RAM address 0-15)
[10:9]  = Emitter: 00=RM, 01=RADD, 10=RP, 11=RSP
[8]     = WSP (write sample pointer / special modes)
[7:0]   = Receivers (active-low):
          bit7=WA, bit6=WB, bit5=WM, bit4=WPHI,
          bit3=WXY, bit2=clearB, bit1=WWF, bit0=WACC
```

### Example: Simple Sine Oscillator
```
PC00: 0x096F  RM D[1]+WSP, <WA,WPHI>  - Load phase, enable internal sine
PC01: 0x00BF  RM D[0], <WB>           - Load pitch delta
PC02: 0x31F7  RM D[6]+WSP, <WXY>      - Set mix from D[6]
PC03: 0x28F7  RM D[5], <WXY>          - Set X=sin(PHI), Y=amp (NO WSP!)
PC04: 0x0ADF  RADD D[1], <WM>         - Update phase accumulator
PC05: 0x06FF  RSP NOP                 - Pipeline delay
PC06: 0x06FE  RSP, <WACC>             - Accumulate result
PC07-31: 0x7FFF (RSP NOP fill)
```

## D-RAM Layout Convention

For the simple sine oscillator:
```
D[0]  = Pitch (DPHI) - from handler_08
D[1]  = Phase accumulator (skip in stream, updated by algorithm)
D[2]  = Pitch2 (optional second operator)
D[3-4]= Skip
D[5]  = Amplitude (from handler_10, updated by modulation system)
D[6-9]= Mix routing (from handler_18)
D[15] = param15: algorithm selection + idle bit
```

## param15 Format
```
Bits 18:12 = unused
Bit 11     = I (Idle): 0=active, 1=silent
Bits 10:8  = ALG (A-RAM slot 0-7 in 44.1kHz mode)
Bit 7      = M (master/slave)
Bits 6:0   = unused
```

## Compiler Input Format (Proposed YAML)

```yaml
name: "SINUS   "  # 8 chars, space-padded
algorithm: 15      # ROM algorithm slot (firmware maps to A-RAM)

dram_stream:
  - handler: pitch
    slot: 0
    note_offset: -12    # One octave down
    velocity_sens: 0

  - handler: skip
    slot: 1             # Phase accumulator

  - handler: amplitude
    slot: 5
    amplitude: 127
    attack_mod_type: 1  # LFO+EG (keeps voice active!)
    mix_enable: true

  - handler: mix
    slots: [6, 7, 8, 9]
    mix_l: 2
    mix_r: 2

  - handler: terminate

# Optional: custom algorithm (if not using ROM algorithm)
custom_algorithm:
  - "RM D[1]+WSP, <WA,WPHI>"
  - "RM D[0], <WB>"
  - "RM D[6]+WSP, <WXY>"
  - "RM D[5], <WXY>"
  - "RADD D[1], <WM>"
  - "RSP"
  - "RSP, <WACC>"
```

## Implementation Plan

### Phase 1: DRAM Stream Compiler (COMPLETE)
- [x] Define handler dataclasses (PitchHandler, AmplitudeHandler, MixHandler, etc.)
- [x] Implement encode() methods for each handler
- [x] Verify against dchurch2 reference stream - PASSED (52 bytes match)
- [x] Fixed bit positions: handler_08 ctrl PORT is bit6 (not bit5), handler_18 mix_enable is bit0 (not bit2)
- [ ] Add higher-level API (compile from dict/YAML)
- [ ] Test with more programs (organ, piano)

### Phase 2: A-RAM Assembler (DONE - exists as sam8905_assembler.py)
- [x] SAM8905Assembler class with text assembly
- [x] Supports RM, RADD, RP, RSP emitters
- [x] Supports all receivers (WA, WB, WM, WPHI, WXY, clearB, WWF, WACC, WSP)
- [x] FIN directive for NOP fill
- [x] Verified: sinus algorithm assembly matches expected (7 instructions)

### Phase 3: Program Binary Compiler (COMPLETE)
- [x] ProgramDefinition dataclass combining DRAM stream + A-RAM
- [x] compile() method generates binary components
- [x] Modulator class (12 bytes) with env_ptr, LFO params, velocity mod
- [x] Envelope class with segment encoding
- [x] Envelope.adsr(), .organ(), .percussive(), .pad() factory methods
- [x] KbdScaling class for keyboard scaling tables
- [x] CompiledProgram class with full layout calculation
- [x] Header generation (17 bytes)
- [x] compile_to_binary() generates complete ROM-ready blob
- [x] Verified Modulator encoding against real program data

### Phase 4: Testing & Validation
- [ ] Compile sinus oscillator and test in MAME
- [ ] Compare binary output with original ROM programs
- [ ] Add disassembler mode (binary → YAML)

### Phase 5: Round-Trip Test (Parser ↔ Compiler)
Goal: Verify compiler correctness by parsing ROM programs into compiler dataclasses, compiling back, and comparing binaries.

**Target:** MS4_05 ROM only (ms4_05_r1_0.bin, 64KB)

**Program structure** (see `WIP_sound_program_structure.md` → Multisample Sub-Program Structure):

| Table | Address | Entries | Description |
|-------|---------|---------|-------------|
| Multi programs | 0x0040 | 66 | Entry-points with zone/split tables (MIDI 0-65) |
| Simple programs | 0x00C4 | 46 | Straightforward programs (MIDI 66+) |
| Sub-programs | 0x0140 | 119 | Zone sub-programs for multisampling |

- Total: 112 main programs + 119 sub-programs = 231 programs
- Multi programs (0-65) use linkage tables at 0xC8E3 (split points) and 0xCE33 (sub-program indices)
- Simple programs (66+) skip zone processing entirely (zone config = 0xFF)

**Implementation: `program_parser.py`**

New parser that directly populates compiler dataclasses (not dicts):

```python
# Core parsing functions
parse_dram_handler(stream, offset) -> Tuple[Handler, int]  # Returns handler + bytes consumed
parse_modulator(rom, ptr) -> Modulator                      # Full 12-byte modulator
parse_envelope(rom, ptr) -> Envelope                        # Follow segments until stop
parse_kbd_scaling_tables(rom, ptr, count) -> List[bytes]    # 48-byte tables
parse_program(rom, addr) -> CompiledProgram                 # Complete program
```

Key differences from `parse_programs.py`:
- Returns typed dataclasses, not dicts
- Parses full 12-byte modulators (not just 7 bytes)
- Decodes DRAM stream into handler objects (PitchHandler, AmplitudeHandler, etc.)
- Follows envelope pointers and parses segment tables
- Parses keyboard scaling tables (48 bytes each)

**Tasks:**
- [x] Create `program_parser.py` with dataclass-based parsing
- [x] `parse_dram_handler()` - decode stream bytes to handler dataclasses
- [x] `parse_modulator()` - full 12-byte modulator parsing
- [x] `parse_envelope()` - envelope segment table parsing
- [x] `parse_kbd_scaling_tables()` - keyboard scaling table extraction
- [x] `parse_program()` - complete program parsing
- [x] Add `rom_addr` field to dataclasses for tracking original ROM addresses
- [x] Add `unknown*` fields for undocumented bytes that need investigation
- [x] Round-trip test: parse → compile → compare bytes (DRAM, modulator, envelope)
- [x] Test with all 247 MS4_05 programs - **863 tests passed** (2026-02-07)
- [x] Fix handler_00 parsing: always consume 4 bytes, remove SimpleTerminator hack
- [x] Add YAML serialization (to_yaml/from_yaml) - PyYAML with to_dict/from_dict, 231/231 round-trip (2026-02-08)

**Round-trip test workflow:**
1. `program_parser.parse_program(rom, addr) → CompiledProgram`
2. `prog.to_yaml() → str` (for human inspection/editing)
3. `CompiledProgram.from_yaml(str) → CompiledProgram`
4. `prog.compile_to_binary(base_addr) → bytes`
5. Compare with original ROM bytes, report mismatches

**Implementation notes:**
- Zone linkage tables (0xC8E3, 0xCE33) are separate from program data - not part of round-trip
- A-RAM algorithms are shared across programs - store as pointer or inline data
- Keyboard scaling tables may be shared - track by pointer for deduplication

### Phase 6: Full ROM Data Regeneration (COMPLETE - 2026-02-05)

Goal: Parse and regenerate ALL program-related data for complete ROM patching capability.

**Status: 900 round-trip tests passing**

#### 1. Keyboard Scaling Tables (48 bytes each)
- [x] Add `tables: List[bytes]` field to `KbdScaling` class
- [x] Update `parse_program()` to call `parse_kbd_scaling_tables()` and store data
- [x] Add `encode_tables()` method to generate table bytes
- [x] Add round-trip test for keyboard scaling tables
- [x] Track deduplication by rom_addr (many programs share tables)

#### 2. A-RAM Algorithms (64 bytes each)
- [x] Parse algorithm words in `parse_program()` with `aram_words` field
- [x] Add `test_aram_round_trip()` for round-trip testing
- [x] Track deduplication by aram_ptr (17 unique algorithms in MS4_05)
- [ ] Add `AramAlgorithm` dataclass (optional - currently using aram_words list)

#### 3. Multi-Zone Program Linkage
- [x] Create `ZoneConfig` dataclass with split_points and subprog_indices
- [x] Create `ZoneLinkageTables` dataclass for complete table management
- [x] `parse_zone_config()` - parse single zone config
- [x] `parse_zone_linkage_tables()` - parse all 66 configs
- [x] Add `encode_split_points()` and `encode_subprog_indices()` methods
- [x] Add `test_zone_linkage_round_trip()` - 66 configs, 2112 bytes

**MS4_05 ROM Memory Map (for patching):**

| Region | Address | End | Size | Description |
|--------|---------|-----|------|-------------|
| Program ptr table | 0x0040 | 0x00C3 | 132 | 66 multi program pointers (BE) |
| Simple ptr table | 0x00C4 | 0x013F | 92 | 46 simple program pointers (BE) |
| Sub-program ptr | 0x0140 | 0x0277 | 312 | 119 sub-program pointers (BE) |
| A-RAM algorithms | 0x027A | 0x067A | 1024 | 17 algorithms × 64 bytes |
| Envelope tables | 0x06BA | 0x0B7B | ~1200 | Shared envelope segment data |
| Modulators | 0x0B90 | 0x18C8 | ~3400 | 12-byte modulator entries |
| Kbd scaling tables | 0x18D4 | 0x45A4 | ~11500 | 48-byte tables |
| Program headers | 0x745C | 0xC8E2 | ~21000 | Program header + DRAM streams |
| Zone split points | 0xC8E3 | 0xCE32 | 1360 | 66 × 16 bytes split thresholds |
| Zone subprog idx | 0xCE33 | 0xD382 | 1360 | 66 × 16 bytes program indices |
| Fallback kbd scale | 0x9431 | 0x9460 | 48 | Linear fallback table |

**Patching workflow:**
1. Parse entire ROM into dataclasses (programs, algorithms, envelopes, modulators, kbd tables, zones)
2. Modify desired programs/components
3. Recalculate addresses with layout algorithm
4. Generate new binary blobs
5. Write to ROM at calculated offsets
6. Update pointer tables

**Deduplication tracking:**
- Envelopes: ~50 unique (shared by many modulators)
- Modulators: ~200 unique (some shared across programs)
- Kbd scaling: ~100 unique tables (many programs share)
- A-RAM: 17 unique algorithms

## Session Log (2026-02-08)

### YAML Serialization Complete

Added `to_dict()`/`from_dict()` to all dataclasses and `to_yaml()`/`from_yaml()` to `CompiledProgram`.

**Approach:** 1:1 field mapping using PyYAML 6.0.3 with default-value omission.
- Generic `_dc_to_dict()` helper uses `dataclasses.fields()` to skip defaults
- Polymorphic handler list uses `type` discriminator key
- Binary data (kbd scaling tables, XferWrapHandler data) stored as hex strings
- Internal fields excluded: `raw_data`, `rom_addr`, `_private` fields

**Handler type mapping:**
- `PitchHandler` ↔ `"pitch"`, `AmplitudeHandler` ↔ `"amplitude"`, `XferHandler` ↔ `"xfer"`
- `SlotNopHandler` ↔ `"skip"`, `OutputHandler` ↔ `"output"`, `XferWrapHandler` ↔ `"xfer_wrap"`

**Design decisions:**
- `env_ptr` (modulator envelope pointer) IS serialized because modulators may share envelopes
  (more modulators than envelopes → compile() only sets env_ptr for the first N)
- `aram_ptr` and `tables_ptr` ARE serialized for round-trip fidelity with ROM programs
- Default values omitted from YAML to keep it minimal

**Test results: 231/231 programs pass** YAML round-trip (parse → to_yaml → from_yaml → compile_to_binary → compare bytes)

---

## Session Log (2026-02-07)

### handler_00 Analysis and Parser Fix

Analyzed handler_00 vs handler_18 behavior in firmware:

**Key finding:** handler_00's purpose is the **skip capability** for internal sinus waveforms
at init time, not runtime differentiation. Both handler_00 and handler_18 always consume
4 bytes.

**Behavior based on byte[3]:**
- `(byte[3] & 0xE0) == 0`: 4-byte SKIP mode - no D-RAM write (internal sinus via WPHI+WSP)
- `byte[3] bit 7 set`: Falls through to handler_18 for D-RAM write (external waveform)
- 3-byte mode: NEVER used in ROM (dead code path)

**periodic_voice_update verification:**
Confirmed that dispatch byte stored in voice_slot_base is used for runtime:
```c
slot_type = *(byte *)(ushort)i3b_voice_slot_base & 0x38;
// 0x00 and 0x18 both get same treatment (pitch mod + amplitude update)
```
The distinction is at INIT time only.

**Parser fix:**
- Removed `SimpleTerminator` class (was a hack for incorrect parsing)
- `parse_short_write_handler()` now always consumes 4 bytes
- `scan_dram_stream_end()` updated to match
- Updated docstrings to reflect correct firmware behavior

**Test results: 863 passed, 0 failed** (all 247 programs)

---

## Session Log (2026-02-05)

### Phase 6 Complete - Full ROM Data Parsing

Implemented complete parsing and round-trip testing for all MS4_05 program data:

**New capabilities:**
- `KbdScaling.tables` - stores actual 48-byte keyboard scaling table data
- `KbdScaling.encode_tables()` - generates table bytes for ROM patching
- `ZoneConfig` - stores split points and sub-program indices for multi-zone programs
- `ZoneLinkageTables` - manages all 66 zone configs
- `parse_zone_linkage_tables()` - parses zone tables from ROM
- `test_kbd_scaling_round_trip()` - verifies kbd scaling parsing
- `test_aram_round_trip()` - verifies A-RAM algorithm parsing
- `test_zone_linkage_round_trip()` - verifies zone linkage parsing

**Test results: 900 passed, 0 failed**
- 261 multi program tests
- 234 simple program tests
- 404 sub-program tests
- 1 zone linkage test (66 configs, 2112 bytes)

All program-related data can now be parsed from ROM into dataclasses and
re-encoded to identical bytes. Ready for ROM patching workflow.

---

### Modulator Fields Documented

Analyzed `periodic_voice_update` (CODE:9BA7) and `voice_init_copy_and_envelope` (CODE:AB73) to document all modulator byte fields.

**Byte[2] ctrl** - fully documented:
- bit7 (0x80): ENV - envelope processing enable
- bit6 (0x40): LSIGN - level sign (ORs 0x80 into slot[0xC])
- bit5 (0x20): FREERUN - free run mode (skips sustain)
- bit4 (0x10): NOSUS - no sustain flag
- bit3 (0x08): RESET - affects slot[8:9] clearing
- bits2:0: LFO_WAVE - waveform select:
  - 0,5,6,7 = Sine (table lookup at CODE:9833)
  - 1 = Ramp up
  - 2 = Ramp down (inverted)
  - 3 = Square
  - 4 = S&H (LFSR noise)

**Byte[3] flags2** - fully documented:
- bit7 (0x80): VEL - velocity to output scaling
- bit6 (0x40): GLFO - global LFO to output modulation
- bits5:0: unused (always 0x00 in MS4 ROM)

**Byte[8]** - confirmed skipped by firmware (never read).

Updated `program_compiler.py` Modulator class with proper field names.
All 650 round-trip tests still pass.

See WIP_samsound_editor_ui.md Screen 3 for UI reference (Sin/Saw/Sqr/S&H waveforms match).

---

## Session Log (2026-02-04)

### Modulator & Envelope Encoding
Added support for complete modulator configuration:

**Modulator** (12 bytes, renamed from VoiceInit):
- Bytes 0-6: Copied to XRAM (env_ptr, ctrl, attack, depth, rate)
- Bytes 7-11: Velocity modulation params (usually zeros in MS4)
- Verified encoding matches real program data (dstringh)

**Envelope segments** (3 bytes each):
- target (0-127), rate (1-31), action (0=next, 2=sustain, 3=stop, 4=loop)

**KbdScaling** (3 bytes at header offset 12-14):
- table_count, tables_ptr (keyboard scaling tables)

**CompiledProgram** calculates address layout for:
- Header (17 bytes) → Modulator ptrs → DRAM stream → Modulator data → Envelopes

### Verified Handler Encodings
1. **PitchHandler (0x08)**: 10 bytes
   - ctrl byte: bit7=MOD (0x80), bit6=PORT (0x40), bit3=RAW (0x08)
   - Verified: 0xC0 = MOD+PORT correctly encoded

2. **AmplitudeHandler (0x10)**: 9 bytes
   - dispatch: bit0=output_sel, bit1=copy_level, bit2=phase_inv
   - attack byte: bit3=mod_type (CRITICAL for voice_active!)
   - Verified: 0x13 = output_sel+copy_level

3. **MixHandler (0x18)**: 4 bytes
   - dispatch: bit0=mix_enable (FIXED: was bit2, RENAMED: was vel_attn)
   - Verified: 0x19 = 0x18 | bit0

4. **SkipHandler (0x38)**: 1 byte
5. **TerminateHandler (0x20)**: 4 bytes

### Test Results
- dchurch2 DRAM stream: 52 bytes, PASSED
- Sinus A-RAM assembly: 7 instructions, PASSED

## Development

Development notebook: `notebooks/program_compiler.ipynb`

Using existing tools:
- `sam8905_assembler.py` - A-RAM instruction assembler
- `sam8905_algo_analysis.py` - dataflow analysis, topology printing
- `parse_programs.py` - reference for binary structure

## Files

- `sam8905/dram_stream_compiler.py` - DRAM stream handler encoding (COMPLETE)
- `sam8905/sam8905_assembler.py` - A-RAM instruction assembler (existing)
- `sam8905/program_compiler.py` - main compiler (COMPLETE)
- `sam8905/programs/*.yaml` - program descriptions (TODO)
- `sam8905/sam8905_aram_decoder.py` - existing A-RAM decoder (reference)
- `sam8905/notebooks/program_compiler.ipynb` - development notebook

## References

- `sam8905/WIP_ms4_sinus_injection.md` - working sine oscillator details
- `sam8905/parse_programs.py` - program structure parser
- `sam8905/scripts/dram_test_capture.lua` - DRAM stream examples
- `src/devices/sound/sam8905.cpp` - emulator implementation
