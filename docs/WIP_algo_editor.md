# SAM8905 Algorithm Visual Editor

**Status**: Phase 6b complete (snapshot trace + VCD export), Phase 7 planned (sam_control integration)
**Files**: `editor/algo_editor.py`, `editor/algo_node_graph.py`, `editor/algo_node_themes.py`, `editor/algo_debug.py`
**Dependencies**: DearPyGui, `sam8905_algo_analysis.py` (`trace_instruction_flow`, `analyze_persistence`, `classify_algorithm`), `program_parser.py`, `dram_stream_compiler.py`, `sam_control.py`
**Reference**: `sam8905_interpreter.py` (execution model)

---

## Overview

Visual editor for SAM8905 A-RAM microcode algorithms. Displays the signal flow of an algorithm as a node graph with three columns:

- **Left**: D-RAM source nodes (initialized by program handlers)
- **Center**: Instruction nodes ordered by program counter (top-to-bottom)
- **Right**: Destination nodes (audio output, routing, D-RAM writeback)

The editor loads programs from ROM, extracts their A-RAM algorithm (32 × 15-bit instructions), and builds a node graph showing dataflow between instructions.

---

## Running

```bash
cd sam8905 && python3 editor/algo_editor.py
```

Options:
- `--rom PATH` - ROM file (default: MS4 ROM)
- `--scale N` - UI scale factor (default: 2.0 for HiDPI)

Keyboard shortcuts:
| Key | Action |
|-----|--------|
| Shift+Up | Previous program |
| Shift+Down | Next program |

---

## Architecture

### Classes

| Class | File | Purpose |
|-------|------|---------|
| `NodeThemes` | `editor/algo_node_themes.py` | Pre-creates DearPyGui themes per node category (emitter type, source role, destination type) |
| `AlgoNodeGraph` | `editor/algo_node_graph.py` | Builds and manages node editor content. Key method: `rebuild(aram_words, dram_handlers)` |
| `AlgoEditor` | `editor/algo_editor.py` | Main app class. ROM loading, program scanning, program navigation, UI creation |

### Build Pipeline (AlgoNodeGraph.rebuild)

1. Run `trace_instruction_flow(aram_words)` → per-instruction flow records with register pipeline provenance
2. Run `analyze_persistence(aram_words)` → iteration feedback detection
3. Build handler lookup `{slot: handler}` from program's `dram_handlers`
4. Compute 3-column positions with vertical overlap resolution
5. Create source nodes, instruction nodes, destination nodes
6. Create links from trace flow provenance data (emitter, WXY pipeline, WACC pipeline, WM writeback)

### Node Types

**D-RAM Source (left)**:
- Title: `D[N]: HandlerType` (e.g., "D[0]: Pitch", "D[5]: Amplitude")
- Shows handler params summary and role badges (Oscillator, Waveform, Feedback)
- Output pin: "value" (square shape)
- Optional: "waveform" pin for wf_reads addresses (triangle shape)

**Instruction (center)**:
- Title: `PC{nn}: {emitter}` with D-RAM address for RM/RADD+WM
- Color-coded by emitter: blue=RM, green=RADD, orange=RP, gray=RSP
- Input pins depend on emitter type (RM→D-RAM, RADD→A+B, RP→X*Y)
- Output pins: "result" (register forward), "WACC", "WSP", "WM D[N]"
- Static text: active receiver flags

**Destination (right)**:
- "Audio Output (WACC)" - red, shows contribution count
- "Routing (WSP)" - amber, shows write count
- "WM D[N]: Oscillator/State" - purple-blue, per written-back address

### Link Resolution

Links are created by resolving analysis source tuples to node attribute IDs:
- `('DRAM', addr)` → link from source node `src_{addr}_out`
- `('RADD', pc)` → link from instruction node `inst_{pc}_out`
- `('WF', addr)` → link from source waveform pin `src_{addr}_wf_out`
- `('PHI', None)` → not linked (phase register, implicit)

### Color Scheme

All colors designed for Breeze Dark background `(30, 34, 41)`:

| Category | Title Bar RGB | Purpose |
|----------|---------------|---------|
| `emitter_rm` | (40, 80, 160) | Blue - D-RAM reads |
| `emitter_radd` | (45, 130, 80) | Green - adder computation |
| `emitter_rp` | (180, 100, 40) | Orange - multiplier |
| `emitter_rsp` | (70, 70, 80) | Gray - special/NOP |
| `source_oscillator` | (120, 60, 160) | Purple - oscillator D-RAM slot |
| `source_waveform` | (60, 140, 160) | Teal - waveform lookup slot |
| `source_parameter` | (80, 80, 100) | Neutral - other parameter slot |
| `dest_wacc` | (160, 50, 50) | Red - audio accumulator output |
| `dest_wsp` | (160, 120, 40) | Amber - routing/special |
| `dest_writeback` | (90, 70, 130) | Purple-blue - D-RAM writeback |

### Positioning

- Left column X=50, Center X=350, Right X=650 (×SCALE)
- Instructions at 70px vertical intervals (×SCALE), ordered by PC
- Source nodes aligned to Y of first instruction that reads them
- Destination nodes aligned to Y of the instruction that writes them
- `_resolve_y()` pushes overlapping nodes down

---

## Key Analysis Functions (from sam8905_algo_analysis.py)

| Function | Returns | Used For |
|----------|---------|----------|
| `backtrack_dataflow(words)` | `{dependencies, outputs, dram_writes, oscillators, wf_reads}` | Register source tracking, output detection, oscillator identification |
| `analyze_persistence(words)` | `{last_wm, final_regs, iteration_feedback, all_wm, all_reads}` | Read/write ordering, feedback detection |
| `classify_algorithm(words)` | `(category, n_osc, n_wf, topology, analysis)` | Header info (ORGAN/FM4/FM3/FM2/FB/etc.) |

---

## Task Tracking

### Phase 1: Read-Only Visualization (2026-02-08)

- [x] Create `editor/algo_editor.py` with imports, constants, font/theme setup
- [x] Implement `NodeThemes` with per-category title bar colors
- [x] Implement `AlgoNodeGraph.rebuild()` pipeline
- [x] Implement `_compute_positions()` with vertical overlap resolution
- [x] Implement `_create_source_nodes()` with handler summary and role badges
- [x] Implement `_create_instruction_nodes()` with emitter-specific input/output pins
- [x] Implement `_create_destination_nodes()` (WACC, WSP, WM writeback)
- [x] Implement `_create_links()` with `_resolve_source_attr()`
- [x] Implement `AlgoEditor` class (ROM loading, program scan, program navigation)
- [x] Implement `create_ui()` with Breeze Dark theme and minimap
- [x] Algorithm classification in header (category, oscillator count, topology)
- [x] Keyboard navigation (Shift+Up/Down)

### Phase 2: Visual Refinements

- [x] Draggable pane dividers: left (disasm) and top/bottom split use `resizable_x/y`; debug pane and plot panes use per-frame `enforce_layout()` for proportional sizing
- [x] Per-link color themes (blue=DRAM, green=reg A/B, purple=PHI, teal=WF, orange=MUL, amber=MIX, red=WACC, purple-blue=WM)
- [x] Node grid theme colors: darker background (25,28,34), subtle grid lines (45,48,56 @80 alpha), 24px spacing
- [x] Feedback visualization: pink links from WM dest nodes (output pin right) back to source nodes (input pin left), distinguishes `uses_previous` vs `intra_iteration`
- [ ] Tooltip on hover showing full instruction decode and handler details
- [ ] Auto-fit/center graph on load (zoom to fit all nodes)

Note: RP link improvement, WSP annotation, and WACC pipeline visibility are addressed by Phase 1b.

### Phase 3: Interactive Features

- [ ] Click on instruction node to highlight all connected nodes and links
- [ ] Click on D-RAM source to highlight all instructions that read from it
- [ ] Side panel showing decoded instruction detail for selected node
- [ ] Algorithm selection dropdown (different programs can share algorithms via aram_ptr)
- [ ] Group programs by algorithm (show which programs use the same A-RAM code)
- [ ] Compare two algorithms side by side

### Phase 4: Editing

- [ ] Edit A-RAM instruction words directly (hex input)
- [ ] Drag-and-drop instruction reordering
- [ ] Add/remove instructions
- [ ] Algorithm assembly from .ALG source format (Section 6 of samSOUND manual)
- [ ] Compile edited algorithm back to binary
- [ ] Save modified algorithm to program YAML

### Phase 5: Integration with Program Editor

- [ ] Embed algo node graph as panel in `program_editor.py`
- [ ] Bidirectional highlight: selecting handler in program editor highlights corresponding D-RAM source node
- [ ] Handler editing from within algo view (click source node to edit handler)
- [ ] Live update: editing handler params updates node labels in real-time

---

## Phase 1 Known Limitations

1. **RM WACC not in analysis['outputs']**: `backtrack_dataflow()` only tracks WACC from RADD emitter. RM instructions with WACC directly accumulate D-RAM value. Worked around by scanning instruction flags directly for destination node creation.

2. **RP X/Y source tracking incomplete**: The analysis tracks X_from but only sets it for WWF (waveform read) instructions. RP multiplies X*Y where Y comes from WXY. For algorithms without WWF, X_from is None and no link is created for the RP input.

3. **WSP dual meaning**: WSP on RM instructions is a modifier (WPHI+WSP = set internal sinus, WXY+WSP = set mix attenuators), not a data output. These are excluded from WSP destination links but the modifier semantics are not yet annotated on nodes.

4. **OutputHandler has no slot attribute**: Handled by skipping in `_build_handler_map()` since OutputHandler terminates the handler stream.

5. **Multi/Sub program tables not scanned**: Currently only scans the Simple program table (0x00C4, 46 programs). Multi-instrument and sub-program tables could be added.

---

## Phase 1b: Trace-Based Graph Redesign

### Problem: backtrack_dataflow misses the register pipeline

The Phase 1 graph uses `backtrack_dataflow()` from `sam8905_algo_analysis.py` to resolve links. That function tracks A/B/X register sources and identifies oscillators, waveform reads, and RADD outputs. But it was designed for *topology classification* (e.g., "this is an FM3 algorithm with 3 oscillators"), not for visualizing the full signal flow.

Key data flows that are invisible in the Phase 1 graph:

1. **PHI pipeline**: WPHI sets the phase register from the bus. A later WXY uses PHI for waveform lookup. There is no link between the WPHI instruction and the WXY instruction.

2. **WF pipeline**: WWF sets the waveform selector from the bus (or WPHI+WSP forces it to 0x100 for internal sine). A later WXY uses WF for waveform address. There is no link between the WWF instruction and the WXY instruction.

3. **MUL pipeline**: WXY computes X×Y and stores the result in `mul_result`. A later RP reads `mul_result` onto the bus, and a later WACC accumulates `mul_result × mix_attenuation`. The current graph shows RP's dependency on X_from (only) and doesn't link WACC to its mul source at all.

4. **MIX pipeline**: WXY+WSP sets the mix attenuation from the bus low bits. A later WACC uses these mix values. There is no link showing where mix settings come from.

5. **WACC operation**: Currently just an output pin on instruction nodes going to a single "Audio Output" destination. In reality, WACC is a compound operation: `l_acc += mul_result × MIX_ATTEN[mix_l]`. It has two distinct inputs (mul_result from the last WXY, mix from the last WXY+WSP) that are not shown.

### The interpreter execution model

The reference implementation is `sam8905_interpreter.py` (`SAM8905Interpreter.execute_instruction`). It processes an instruction in two phases:

**Phase 1 - Emitter** (what goes on the bus):

| Emitter | Bus value | Source |
|---------|-----------|--------|
| RM | `DRAM[slot×16 + MAD]` | D-RAM read |
| RADD | `(A + B) & 0x7FFFF` | Adder output |
| RP | `mul_result` | Previous multiply result |
| RSP | `0` | Zero (special/NOP) |

**Phase 2 - Receivers** (what happens with the bus value, processed in bit order):

| Order | Receiver | Bit | Active | Operation |
|-------|----------|-----|--------|-----------|
| 1 | WA | 7 | LOW | `A = bus` (or WSP envelope logic) |
| 2 | WB | 6 | LOW | `B = bus` |
| 3 | WM | 5 | LOW | `DRAM[addr] = bus` (WSP: conditional write) |
| 4 | WPHI | 4 | LOW | `PHI = bus[18:7]` (WSP: also `WF = 0x100`) |
| 5 | WXY | 3 | LOW | `Y = bus[18:7]`, `X = waveform(WF, PHI, MAD)`, `mul = X×Y` (WSP: also set mix L/R) |
| 6 | clearB | 2 | LOW | `B = 0` (RSP+WSP: WWE waveform memory write) |
| 7 | WWF | 1 | LOW | `WF = bus[18:9]` |
| 8 | WACC | 0 | LOW | `l_acc += mul_result × MIX_ATTEN[mix_l]`, same for r_acc |

The processing order matters for same-instruction interactions:
- **WPHI before WXY**: If both are on the same instruction, WXY uses the PHI value that WPHI just set.
- **WXY before WWF**: If both are on the same instruction, WXY uses the *old* WF, then WWF updates it. This means **WWF always sets up WF for the *next* WXY instruction**, not the current one. Same-instruction WWF+WXY is rare but would use the WF from a prior instruction.
- **WXY before WACC**: If both are on the same instruction, WACC uses the mul_result that WXY just computed.

Consequence: WXY is the sole consumer of the PHI/WF pipeline for multiplication. Every WPHI and WWF instruction is *preparation* for a subsequent WXY. The graph links should always flow from WPHI/WWF instructions forward to the WXY that consumes them, never backward.

### Trace walkthrough: Algorithm 027A

From the instruction trace in `notebooks/ms4_alg_027a.ipynb` (2-oscillator FM algorithm, 30 active instructions), showing register pipeline state:

```
PC00: RM 1, <WPHI>           PHI ← D[1]                          phi_writer=PC00
PC01: RSP, <clearB>          B ← 0                               b_writer=PC01
PC02: RM 10, <WB, WWF>       B ← D[10], WF ← D[10]              b_writer=PC02, wf_writer=PC02
PC03: RM 5, <WXY>            Y ← D[5], X ← wf(WF,PHI)           mul_writer=PC03
                              consumes: PHI←PC00, WF←PC02
PC04: RM 15, <WWF>           WF ← D[15]                          wf_writer=PC04
PC05: RP 9, <WM, WPHI>       bus=mul[PC03], D[9]=bus, PHI←bus     phi_writer=PC05
                              consumes: MUL←PC03
PC06: RM 11, <WXY, WSP>      Y ← D[11], X ← wf(WF,PHI)          mul_writer=PC06, mix_writer=PC06
                              consumes: PHI←PC05, WF←PC04
                              WSP: mix_l/mix_r ← D[11][5:0]
PC07: RM 2, <WPHI, WSP>      PHI ← D[2], WF ← 0x100 (forced)    phi_writer=PC07, wf_writer=PC07
PC08: RM 4, <WWF>            WF ← D[4]                           wf_writer=PC08
PC09: RM 1, <WA, WPHI>       A ← D[1], PHI ← D[1]               a_writer=PC09, phi_writer=PC09
PC10: RADD 7, <WM>           D[7] = A[PC09] + B[PC02]
PC11: RM 2, <WA, WB, WSP>    A ← WSP_logic(D[2]), B ← D[2]      a_writer=PC11, b_writer=PC11
PC12: RADD 8, <WM>           D[8] = A[PC11] + B[PC11]
PC13: RM 3, <WB>             B ← D[3]                            b_writer=PC13
PC14: RP, <WXY>              bus=mul[PC06], Y←bus, X←wf(WF,PHI)  mul_writer=PC14
                              consumes: MUL←PC06, PHI←PC09, WF←PC08
PC15: RADD 8, <WM, WSP>      D[8] = A[PC11] + B[PC13]
PC16: RM 6, <WB>             B ← D[6]                            b_writer=PC16
PC17: RM 5, <WA, WXY, WACC>  A←D[5], Y←D[5], X←wf(WF,PHI)      a_writer=PC17, mul_writer=PC17
                              consumes: PHI←PC09, WF←PC08
                              WACC: mul[PC17] × mix[PC06] → acc
PC18: RM 8, <WPHI, WSP>      PHI ← D[8], WF ← 0x100             phi_writer=PC18, wf_writer=PC18
PC19: RM 4, <WWF>            WF ← D[4]                           wf_writer=PC19
PC20: RM 7, <WPHI, WACC>     PHI ← D[7]                          phi_writer=PC20
                              WACC: mul[PC17] × mix[PC06] → acc
PC21: RADD 5, <WM, WSP>      D[5] = A[PC17] + B[PC16]
PC22: RM 1, <WA>             A ← D[1]                            a_writer=PC22
PC23: RM 0, <WB>             B ← D[0]                            b_writer=PC23
PC24: RADD 1, <WM>           D[1] = A[PC22] + B[PC23]            (phase accumulation!)
PC25: RM 9, <WXY>            Y←D[9], X←wf(WF,PHI)               mul_writer=PC25
                              consumes: PHI←PC20, WF←PC19
PC26: RM 2, <WA, WB, WSP>    A ← WSP_logic(D[2]), B ← D[2]      a_writer=PC26, b_writer=PC26
PC27: RADD 2, <WM>           D[2] = A[PC26] + B[PC26]
PC28: RM 3, <WB>             B ← D[3]                            b_writer=PC28
PC29: RADD 2, <WM, WACC, WSP> D[2] = A[PC26] + B[PC28]
                              WACC: mul[PC25] × mix[PC06] → acc
```

This reveals the actual signal pipelines:

**Oscillator 1 multiply path**: D[1]→WPHI@PC09, D[4]→WWF@PC08 → WXY@PC17 reads waveform, D[5]→Y → mul = X×Y

**Oscillator 2 multiply path**: D[7]→WPHI@PC20, D[4]→WWF@PC19 → WXY@PC25 reads waveform, D[9]→Y → mul = X×Y

**FM modulation path**: D[1]→WPHI@PC00, D[10]→WWF@PC02 → WXY@PC03 → RP@PC05 → WM D[9] (modulates oscillator 2's Y value)

**WACC contributions** (3 total, all using mix from PC06):
- PC17: mul from WXY@PC17 (osc 1 direct)
- PC20: mul from WXY@PC17 (osc 1 through filter state D[7])
- PC29: mul from WXY@PC25 (osc 2)

### Proposed: trace_instruction_flow()

New analysis function in `sam8905_algo_analysis.py` that mirrors the interpreter's execution model, tracking register provenance instead of values.

**Register provenance state** (updated as we walk instructions in order):

| State variable | Set by | Consumed by |
|---------------|--------|-------------|
| `phi_writer` | WPHI (or WPHI+WSP) | WXY (waveform lookup) |
| `wf_writer` | WWF, or WPHI+WSP (forces 0x100) | WXY (waveform lookup) |
| `mul_writer` | WXY (computes X×Y) | RP (puts on bus), WACC (accumulates) |
| `mix_writer` | WXY+WSP (sets attenuation) | WACC (attenuates mul_result) |
| `a_writer` | WA (loads A from bus) | RADD (A+B) |
| `b_writer` | WB or clearB | RADD (A+B) |

**Processing order within one instruction** (matching interpreter):
1. WA, WB, WM first (bits 7,6,5)
2. WPHI (bit 4) — updates phi_writer BEFORE WXY
3. WXY (bit 3) — reads current PHI/WF, produces new mul/mix
4. clearB (bit 2)
5. WWF (bit 1) — updates wf_writer AFTER WXY
6. WACC (bit 0) — reads current mul/mix (including from WXY on same instruction)

**Return value**: Dict mapping PC → flow record:

```python
{
    pc: {
        'inst': DecodedInstruction,
        'raw': int,

        # Emitter: what goes on the bus
        'bus': ('DRAM', mad) | ('RADD', a_pc, b_pc) | ('RP', mul_pc) | ('RSP', None),

        # Active receiver operations with their provenance:
        'phi_from': pc | None,       # if WPHI: which PC set PHI before (None = this is first)
        'wf_from': pc | None,        # if WWF: which PC set WF before
        'wf_forced': bool,           # if WPHI+WSP: WF forced to 0x100

        # WXY operation (if active):
        'wxy': {
            'phi_source': pc,        # PC that set PHI consumed by this WXY
            'wf_source': pc,         # PC that set WF consumed by this WXY
            'y_from_bus': True,      # Y always comes from bus[18:7]
            'sets_mix': bool,        # WSP flag → also sets mix
        } | None,

        # WACC operation (if active):
        'wacc': {
            'mul_source': pc,        # PC of WXY that produced mul_result
            'mix_source': pc,        # PC of WXY+WSP that set mix
        } | None,

        # Outputs produced by this instruction:
        'produces': set(),           # subset of {'PHI', 'WF', 'MUL', 'MIX', 'A', 'B'}
        'wm_addr': int | None,      # D-RAM address written (if WM active)
        'wacc_active': bool,         # contributes to accumulator
    }
}
```

### Proposed graph node redesign

The 3-column layout stays the same. D-RAM source nodes (left) are unchanged. What changes is how instruction nodes (center) show their inputs/outputs, and what links are drawn.

**Instruction node input pins** — based on what the instruction *consumes*:

| Condition | Input pin(s) | Linked from |
|-----------|-------------|-------------|
| Emitter = RM | "D[MAD]" | D-RAM source node |
| Emitter = RADD | "A", "B" | a_writer instruction, b_writer instruction |
| Emitter = RP | "MUL" | mul_writer instruction |
| WXY active | "PHI" | phi_source instruction |
| WXY active | "WF" | wf_source instruction |
| WACC active, mul_source ≠ self | "MUL→ACC" | mul_source instruction |
| WACC active | "MIX→ACC" | mix_source instruction |

When WXY and WACC are on the same instruction (e.g., PC17: RM 5 WXY WACC), the MUL→ACC input is omitted since the multiply result is produced and consumed internally. The MIX→ACC input still links to the external mix_source.

**Instruction node output pins** — based on what the instruction *produces*:

| Condition | Output pin | Linked to |
|-----------|-----------|-----------|
| Produces PHI | "PHI" | Next instruction(s) consuming PHI via WXY |
| Produces WF | "WF" | Next instruction(s) consuming WF via WXY |
| Produces MUL (WXY) | "MUL" | Next RP instruction, or next WACC instruction |
| Produces MIX (WXY+WSP) | "MIX" | Next WACC instruction(s) |
| Produces A (WA) | "A" | Next RADD instruction |
| Produces B (WB/clearB) | "B" | Next RADD instruction |
| WM active | "WM D[N]" | D-RAM writeback dest node |
| WACC active | "→ACC" | Audio Output dest node |

**Destination nodes (right column)**:
- **Audio Output**: One node, one input pin per WACC contribution (labeled with source PC). Shows total contribution count.
- **D-RAM Writeback**: Per WM address, same as Phase 1 but links now come from the correct instruction output pins.
- **WSP/Routing**: Kept for non-RM WSP, shows modifier semantics.

### Link types (for future per-link coloring)

| Link type | Color | Meaning |
|-----------|-------|---------|
| D-RAM read | blue | RM reads D-RAM value onto bus |
| Register A/B | green | Register forwarding between instructions |
| PHI flow | purple | Phase register pipeline |
| WF flow | teal | Waveform selector pipeline |
| MUL flow | orange | Multiplier result pipeline |
| MIX flow | amber | Mix attenuation pipeline |
| WACC → output | red | Contribution to audio accumulator |
| WM writeback | purple-blue | D-RAM writeback |

### What stays the same

- `AlgoEditor` class (ROM loading, program scan, navigation)
- `NodeThemes` class (add new themes for new link/node categories)
- `create_ui()` and callbacks
- `classify_algorithm()` for header display
- D-RAM source nodes (left column) and their handler summary
- 3-column positioning with overlap resolution
- `analyze_persistence()` for iteration feedback badges on source nodes

### Implementation plan

- [x] Write `trace_instruction_flow(words)` in `sam8905_algo_analysis.py`
- [ ] Add unit test: verify trace output matches interpreter trace for algorithm 027A
- [x] Update `AlgoNodeGraph.rebuild()` to use `trace_instruction_flow()` instead of `backtrack_dataflow()`
- [x] Rewrite `_create_instruction_nodes()` with trace-based input/output pins
- [x] Rewrite `_create_links()` using flow provenance data
- [x] Update `_create_destination_nodes()` for per-contribution WACC inputs
- [x] Add PHI/WF/MUL/MIX output pins and link creation
- [x] Split into separate files: `algo_node_themes.py`, `algo_node_graph.py`, `algo_editor.py`
- [ ] Add new NodeTheme entries for register pipeline link categories
- [ ] Test with simple algorithm (SINUS - 1 oscillator, 1 WACC)
- [ ] Test with FM algorithm (027A - 2 oscillators, 3 WACC, FM modulation via RP)
- [ ] Test with organ algorithm (5+ oscillators, many RM+WACC direct accumulations)

---

## Phase 1 Known Limitations (to be resolved by Phase 1b)

The issues below are addressed by the trace-based redesign above:

1. ~~RM WACC not in analysis['outputs']~~ → trace tracks WACC per-instruction regardless of emitter
2. ~~RP X/Y source tracking incomplete~~ → trace tracks mul_writer consumed by RP
3. ~~WSP dual meaning~~ → trace distinguishes WPHI+WSP (forced WF), WXY+WSP (mix), WM+WSP (conditional), WA+WSP (envelope)

Remaining limitations:

4. **OutputHandler has no slot attribute**: Handled by skipping in `_build_handler_map()` since OutputHandler terminates the handler stream.

5. **Multi/Sub program tables not scanned**: Currently only scans the Simple program table (0x00C4, 46 programs). Multi-instrument and sub-program tables could be added.

---

## SAM8905 Algorithm Primer

The SAM8905 DSP runs a microcode algorithm of 32 instructions at 44.1kHz sample rate. Each instruction is 15 bits:

```
Bits 14-11: MAD       D-RAM address (0-15)
Bits 10-9:  Emitter   00=RM (read D-RAM), 01=RADD (A+B), 10=RP (X*Y), 11=RSP (special)
Bit 8:      WSP       Write special (active HIGH - unlike all others)
Bit 7:      WA        Write A register (active LOW)
Bit 6:      WB        Write B register (active LOW)
Bit 5:      WM        Write to D-RAM (active LOW)
Bit 4:      WPHI      Write phase register (active LOW)
Bit 3:      WXY       Write X/Y registers (active LOW)
Bit 2:      clearB    Clear B register (active LOW)
Bit 1:      WWF       Write waveform register (active LOW)
Bit 0:      WACC      Accumulate to output (active LOW)
```

D-RAM has 16 slots per voice. Programs configure these via handlers:
- **PitchHandler (0x08)**: Writes frequency/phase accumulator parameters
- **AmplitudeHandler (0x10)**: Writes volume/envelope parameters
- **XferHandler (0x18)**: Writes constant values (mix, waveform select)

The algorithm reads D-RAM slots via RM instructions and computes outputs via RADD (adder) and RP (multiplier). Final audio goes to WACC (accumulator output).

Algorithm categories (from `classify_algorithm()`):
- **ORGAN**: 5+ oscillators (additive synthesis)
- **FM4/FM3/FM2**: Phase modulation with 2-4 oscillators
- **FM2+WF**: 2 oscillators with external waveform
- **FB**: Single oscillator with feedback
- **SAMPLING**: Waveforms without oscillators

See `WIP_samsound_editor_manual.md` Section 6 for the algorithm source format (.ALG).

---

## Phase 6: Interpreter Integration – Debug/Stepping Mode

### Goal

Integrate `sam8905_interpreter.py` to run the current algorithm live and display per-frame execution results. Captures all DRAM writes and per-WACC-PC accumulator contributions, shown as a scrollable text log in a right-side pane.

### Architecture

```
┌─────────┬──────────────────────┬──────────────┐
│ Disasm  │    Node Editor       │  Debug Log   │
│ (left)  │    (center)          │  (right)     │
│         │                      │              │
│ PC00:.. │  [src] → [inst] →   │ Frame 0:     │
│ PC01:.. │         [wacc] →    │  PC02: D[1]= │
│ PC02:.. │         [dest]      │  PC05: WACC  │
│ ...     │                      │  L=+1234     │
│         │                      │ Frame 1:     │
│         │                      │  ...         │
└─────────┴──────────────────────┴──────────────┘
```

**New class**: `AlgoDebugRunner` in `editor/algo_debug.py`
- Wraps `SAM8905Interpreter`
- Knows how to initialize DRAM from program handlers + MIDI note/velocity
- Runs frames capturing per-instruction changes
- Returns structured log data

### DRAM Initialization from Handlers

Each handler type produces a DRAM word for its slot:

| Handler | DRAM value |
|---------|-----------|
| PitchHandler | Phase increment from MIDI note: `midi_note_to_dphi(note + offset)` in bits [18:7] |
| AmplitudeHandler | Amplitude in bits [18:7], env flags in low bits |
| XferHandler | `handler.dram.to_word()` (mix bits, waveform select) |
| SlotNopHandler | 0 |
| OutputHandler | param15: `(alg_index << 8)` (algorithm select, IDLE=0) |

The `midi_note_to_dphi()` formula: `dphi = round(4096 * freq / 44100)` where `freq = 440 * 2^((note-69)/12)`.

Phase accumulators (D-RAM slots read by WPHI instructions) start at 0.

### Per-Instruction Capture Format

**Phase 6 (original, replaced by Phase 6b)**:
Used `FrameLog`/`InstructionLog` dataclasses with dict return from `execute_instruction()`.

**Phase 6b (current)**:
Pre-allocated numpy structured array indexed by `[frame, pc]`. See `SNAPSHOT_DTYPE` in
`sam8905_interpreter.py`. Each element captures full register state + DRAM write info.
WACC contribution is derived from `l_acc`/`r_acc` delta between adjacent PCs.

### UI Changes (algo_editor.py)

1. Add right-side `child_window` (tag: `debug_pane`, width ~250px scaled)
2. Control bar at top of debug pane:
   - "Run" button → runs N frames
   - Frame count input (default: 10)
   - MIDI note input (default: 60 = middle C)
   - MIDI velocity input (default: 100)
3. Scrollable text log below controls
4. Each frame shows: header with L/R sample, then per-PC changes
5. Only PCs with non-empty changes shown (skip NOPs and unchanged)

### Implementation Plan

- [x] Create `editor/algo_debug.py` with `AlgoDebugRunner` class
  - [x] `__init__(aram_words, dram_handlers)` – stores program data
  - [x] `midi_note_to_dphi(note)` – frequency to phase increment
  - [x] `init_dram(midi_note, velocity)` – compute 16 DRAM words from handlers
  - [x] `run_frames(n_frames, midi_note, velocity)` – run interpreter, return `List[FrameLog]`
  - [x] Per-instruction change capture with WACC delta tracking
- [x] Add right-side debug pane to `algo_editor.py` UI layout
  - [x] Control bar: Run button, frame count, MIDI note, velocity
  - [x] Scrollable text output area (tag: `debug_log`)
- [x] Wire up: "Run" button → create `AlgoDebugRunner` from current program → display log
- [x] Format log text: frame header, per-PC DRAM writes (hex values), WACC contributions (signed decimal)
- [x] Test with SINUS program (`--compile` flag) – phase accumulation and WACC output visible
- [x] Test with ROM program (dxketron) – DRAM writes visible, WACC muted (mix not initialized)
- [x] Add waveform plots (bottom pane) with line series per DRAM slot and per WACC PC
- [ ] Improve DRAM initialization for ROM programs (mix slots, waveform slots)
- [ ] Validate DRAM initialization against MAME emulator traces

---

## Phase 6b: Snapshot Trace Optimization + VCD Export + Register Waveforms (2026-02-12)

### Motivation

Phase 6 used `Dict[str, Any]` return from `execute_instruction()` (30K dicts for 1000 frames)
and `FrameLog`/`InstructionLog` dataclasses. This was slow and only captured DRAM writes and
WACC contributions — intermediate registers (A, B, X, Y, MUL, PHI) were discarded.

### Changes

**Interpreter (`sam8905_interpreter.py`)**:

- Added `SNAPSHOT_DTYPE` — numpy structured dtype with 16 fields (a, b, bus, x, y, phi, wf,
  mul, carry, mix_l, mix_r, l_acc, r_acc, dram_addr, dram_old, dram_new)
- `execute_instruction()` now takes optional `snap_array`/`snap_idx` params; fills post-instruction
  state via tuple assignment (~14x faster than field-by-field numpy void writes)
- Returns `None` instead of a dict. Carry flag latched at instruction start (confirmed matching
  MAME C++ where post-receiver update_carry calls are commented out)
- Removed `history`, `trace_enabled`, `trace_output`, `get_state_snapshot()`

**Debug runner (`editor/algo_debug.py`)**:

- Removed `FrameLog`, `InstructionLog` dataclasses
- `run_frames()` pre-allocates `(n_frames, 30)` numpy snapshot array, stores output separately
- `extract_series()` reads from snapshots (same output format, compatible with plots)
- New `extract_register_series(pc)` — returns per-register time series at a given PC,
  skipping constant-valued series. Used for register waveform display
- New `export_vcd(path)` — IEEE 1364 VCD with all registers + 16 DRAM signals.
  Time model: `time = frame * 32 + pc`. Open with GTKWave

**Editor (`editor/algo_editor.py`)**:

- `_debug_runner` stored on editor for register queries after run
- Click disasm line or right-click instruction node → register waveforms overlaid on WACC plot
- "VCD" button exports to `/tmp/sam8905_debug.vcd`
- `check_node_right_click()` in render loop detects right-click on instruction nodes

### Task List

- [x] Fix carry (already commented out — confirmed matching MAME)
- [x] Add `SNAPSHOT_DTYPE`, tuple-based snapshot fill in `execute_instruction()`
- [x] Remove dict return, trace infrastructure, history from interpreter
- [x] Rewrite `run_frames()` with pre-allocated numpy array
- [x] Rewrite `extract_series()` to read from snapshots
- [x] Add `extract_register_series(pc)` method
- [x] Add `export_vcd()` method
- [x] Rewrite `format_log()` to read from snapshots
- [x] Register plot overlay on PC selection (disasm click + node right-click)
- [x] VCD export button in debug pane
- [x] Verified: ROM program runs, DRAM plots correct, VCD opens in GTKWave
- [x] Interpreter hot path optimized (2.69x speedup): inlined all helper functions,
  pre-computed sin table, skip multiply when WXY not active, inline external waveform
  None check. 3.77s → 1.40s for 4410 frames (0.1s audio at 44.1kHz)
- [x] C-accelerated interpreter (`sam8905_interp_c.c` + `sam8905_interp_c.py`):
  67x speedup over original Python. 3.77s → 0.056s for 4410 frames.
  1 second of audio in 0.257s (~4x faster than realtime).
  SAMControl auto-selects C backend when `libsam8905_interp.so` is available.
  Build: `cd sam8905 && make`

### VCD Usage

```bash
cd sam8905 && python3 editor/algo_editor.py
# Select program → Run → VCD → open in GTKWave:
gtkwave /tmp/sam8905_debug.vcd
```

---

## Phase 7: SAMControl Integration – Dynamic Modulation & MAME Comparison

### Goal

Integrate `sam_control.py` (the Python control layer) into the algo editor alongside the existing debug runner. This enables running the full voice lifecycle (note-on → envelope/LFO → modulation → D-RAM updates) and comparing D-RAM evolution against reference traces from the MAME emulator.

The existing Phase 6 debug runner (`AlgoDebugRunner`) runs the DSP interpreter directly with static D-RAM init — it shows what the algorithm *does* with fixed parameters. SAMControl adds the firmware-level control loop: envelopes ramp amplitude, LFOs modulate pitch, portamento glides between notes. This is how D-RAM actually evolves during a real note.

### Background: Current State

**What works (sam_control.py Stage 1, completed 2026-02-09)**:
- All interfaces use `CompiledProgram` from `parse_program()` — no legacy dict format
- `ProgramLoader.load_program()` computes initial D-RAM from handlers + MIDI note/velocity
- `_build_mod_states()` maps PitchHandler/AmplitudeHandler to ModState (mod routing, LFO block assignment)
- `_init_lfo_from_modulators()` initializes LFOBlock state from Modulator objects
- Voice lifecycle: note-on → allocate slot → run → note-off → release → free
- `SAMControl.generate(n_samples)` runs the full loop (periodic update + DSP execution)

**What doesn't work yet**:
- ROM programs produce silence because dynamic modulation (periodic_voice_update) needs firmware investigation (Stage 2 of WIP_sam_control.md)
- Envelope segment tables are read from ROM but processing may not match firmware behavior
- Velocity curves not extracted from ROM (using linear approximation)
- Mix attenuation init path not fully understood

### Architecture

```
┌─────────┬──────────────────────┬──────────────────────────┐
│ Disasm  │    Node Editor       │   Debug / Controller     │
│ (left)  │    (center)          │   (right pane)           │
│         │                      │                          │
│         │                      │ [Mode: Debug | Control]  │
│         │                      │ Note: [60]  Vel: [100]   │
│         │                      │ Frames: [500]  [▶ Run]   │
│         │                      │                          │
│         │                      │ === Controller State ===  │
│         │                      │ Voice 0: note=60 vel=100 │
│         │                      │  ModState[0]: PITCH D[1] │
│         │                      │    base=0x00613          │
│         │                      │  ModState[1]: AMP D[6]   │
│         │                      │    base=0x19F80 env=127  │
│         │                      │  LFO[0]: wave=sin d=0    │
│         │                      │                          │
├─────────┴──────────────────────┴──────────────────────────┤
│ [DRAM Writes]         [Output L/R]         [WACC Contribs]│
│  (existing plots)     (existing)           (existing)     │
├───────────────────────────────────────────────────────────┤
│ [D-RAM Evolution]     [Envelope Levels]    [MAME Compare] │
│  (new: control layer  (new: per-LFO        (new: overlay  │
│   D-RAM over time)     block level)         reference)    │
└───────────────────────────────────────────────────────────┘
```

The right pane gets a mode selector: **Debug** (existing `AlgoDebugRunner` mode) and **Control** (new `SAMControl` mode). Both share MIDI note/velocity/frame count inputs. The bottom plot area adds a second row for controller-specific time series.

### Data to Capture from SAMControl

Per update tick (~90Hz, every ~490 samples):

| Series | Source | Meaning |
|--------|--------|---------|
| `D[N] ctrl` | `sam.state.dram[slot*16 + N]` | D-RAM word N after modulation applied |
| `Env[K]` | `voice.lfo_blocks[K].level` | Envelope level for LFO block K (0-127) |
| `LFO[K]` | `voice.lfo_blocks[K].output` | LFO output for block K (signed -128..127) |
| `Mod[N]` | `voice.mod_state[N].current_value` | Current modulated value for slot N |

Per DSP frame (44.1kHz, same as debug runner):

| Series | Source | Meaning |
|--------|--------|---------|
| `Output L/R` | `sam.execute_frame()` | Audio samples |

### Implementation Plan

**7a: Controller runner class**
- [ ] Create `editor/algo_control_runner.py` with `AlgoControlRunner` class
  - Wraps `SAMControl` instance
  - `run(prog, note, vel, n_frames)` → captures time series:
    - Per-update-tick: D-RAM snapshot, envelope levels, LFO outputs, mod values
    - Per-DSP-frame: L/R audio output
  - Returns structured data matching `AlgoDebugRunner.extract_series()` format
  - Hook into `SAMControl.update()` to capture state at each 90Hz tick

**7b: Mode selector in debug pane**
- [ ] Add "Mode" radio buttons or combo: Debug / Controller
- [ ] Debug mode: existing behavior (AlgoDebugRunner, per-instruction log)
- [ ] Controller mode: runs AlgoControlRunner, shows controller state text
- [ ] Both modes share MIDI note/velocity/frame inputs and "Run" button
- [ ] Controller text log shows: voice state, mod states with types and base values, LFO block states

**7c: Controller plot series**
- [ ] Add second row of plots below existing ones (or replace when in Controller mode)
- [ ] "D-RAM Evolution" plot: D-RAM slot values sampled at 90Hz ticks (not 44.1kHz — too many points)
- [ ] "Envelope Levels" plot: per-LFO-block level (0-127) over time
- [ ] Color-code envelope series by mod type: pitch=blue, amplitude=green

**7d: MAME reference trace overlay (prerequisite: WIP_sam_control.md Stage 2a)**
- [ ] Define trace file format: JSON with `{tick: int, dram: [16 words], event: str}`
- [ ] Capture script: MAME lua plugin or MAME debugger watchpoint script that dumps D-RAM slot state at each periodic_voice_update call
- [ ] Load reference trace file in editor: `--mame-trace PATH`
- [ ] Overlay MAME D-RAM values as dashed lines on "D-RAM Evolution" plot
- [ ] Highlight divergence points where Python and MAME values differ
- [ ] This is the primary debugging tool for iterating on sam_control.py Stage 2 fixes

### Dependencies

| Prerequisite | Status | Needed for |
|-------------|--------|------------|
| sam_control.py Stage 1 | Done | 7a, 7b, 7c |
| sam_control.py Stage 2 (partial) | Pending | 7d (comparison only meaningful when modulation produces non-zero output) |
| MAME D-RAM trace capture | Not started | 7d |
| Envelope table parsing correctness | Untested | 7c (envelope plot accuracy) |

### Open Questions

1. **Plot density**: At 90Hz update rate and 500 frames (~11 seconds), that's ~1000 data points per D-RAM series. Should we subsample or use full resolution? DearPyGui handles thousands of points fine, so probably full resolution.

2. **Multiple voices**: SAMControl supports 16 voices but the editor currently shows one program at a time. For Phase 7, restrict to single voice (slot 0). Multi-voice visualization can be a later phase.

3. **Note-off timing**: Should the controller UI have a "sustain duration" input to auto-trigger note-off after N ticks? This would show the full ADSR envelope cycle. Default: note-on for full duration (no release during run).
