# SAM8905 Sound Editor — Integrated Algorithm + Program Editor

**Status**: Initial version working (2026-02-12)
**File**: `editor/sound_editor.py` (1152 lines)
**Predecessors**: `editor/algo_editor.py` (WIP_algo_editor.md), `editor/program_editor.py` (WIP_program_editor.md)
**Dependencies**: DearPyGui, all algo_editor + program_editor dependencies

---

## Overview

Merges the algorithm visual editor and program parameter editor into a single
application with a tabbed center pane. Editing handler/modulator/envelope
parameters in the Program tab is immediately reflected when running the
debug/control runner — no need to switch between two separate apps.

Both original editors remain intact for reference.

---

## Running

```bash
cd sam8905 && python3 editor/sound_editor.py
```

Options:
- `--rom PATH` — ROM file (default: MS4 ROM)
- `--scale N` — UI scale factor (default: 2.0 for HiDPI)
- `--layout ENGINE` — Layout engine: graphviz, compact, columns (default: graphviz)
- `--compile` — Include built-in SINUS test program
- `--dev` — Show raw byte display in handler widgets

Keyboard shortcuts:

| Key | Action |
|-----|--------|
| Shift+Up | Previous program |
| Shift+Down | Next program |
| Ctrl+S | Save node layout |
| F1 | Send to device + play test note |

---

## Architecture

### Layout

```
+--------------------------------------------------------------+
| Menu: File | Test (Send, Play, MIDI Port)                    |
+--------------------------------------------------------------+
| Program: [combo]  Layout: [combo]  [algo info text]          |
+----------+----------------------------------+----------------+
|          |  Tab: Algorithm | Program        |                |
| Disasm   |  ┌──────────────────────────┐    |  Debug pane    |
| pane     |  │ Algorithm: node_editor   │    |  Mode, Frames  |
|          |  │ Program: handlers +      │    |  Note, Vel     |
| (resize  |  │   modulators + envelopes │    |  Run, Play     |
|  -able)  |  └──────────────────────────┘    |  Log output    |
+----------+----------------------------------+----------------+
| Plot: DRAM Writes  | Plot: WACC/Env/LFO  | Plot: Output L/R |
+--------------------+----------------------+------------------+
| Status: ...  |  ROM: ...  |  MIDI: ...                       |
+--------------------------------------------------------------+
```

### Data Flow

```
ROM program → parse_program() → CompiledProgram
                                      │
           ┌──────────────────────────┤
           ▼                          ▼
    Algorithm tab               Program tab
    (node graph,                (handler widgets,
     disassembly)                modulator tables,
                                 envelope tables)
           │                          │
           │              edits mutate dataclasses in-place
           │                          │
           │                    mark_modified()
           │                          │
           ▼                          ▼
    tab switch ◄──── if modified, rebuild node graph
           │
           ▼
    Run (debug/control) reads current_program directly
           │
           ▼
    Plots + log output
```

### Modules Reused (unchanged)

| Module | Role |
|--------|------|
| `editor/algo_node_graph.py` | Node graph visualization |
| `editor/algo_node_themes.py` | DearPyGui node themes |
| `editor/algo_layout.py` | Layout engines (graphviz, columns) |
| `editor/algo_debug.py` | Debug runner (numpy snapshot capture, VCD export) |
| `editor/algo_control_runner.py` | Control runner (SAMControl) |
| `editor/widgets/handlers.py` | Handler parameter widgets |
| `editor/widgets/modulators.py` | Modulator/envelope table widgets |
| `editor/widgets/dram_word.py` | D-RAM word display widget |
| `editor/soundbank_builder.py` | Soundbank binary builder |
| `editor/midi_sender.py` | MIDI SysEx + test notes |

### Key Design Decisions

1. **Tabbed center pane**: DearPyGui `tab_bar` replaces the algo_editor's direct
   `node_editor`. Algorithm tab contains the `node_editor`, Program tab contains
   a scrollable two-column layout with handler widgets and modulator/envelope tables.

2. **Shared program data**: Both tabs reference the same `CompiledProgram` instance.
   Handler widgets mutate dataclasses in-place (existing pattern from program_editor).
   When Run is clicked, the runner reads the current (possibly modified) program.

3. **Tab switch rebuild**: `on_tab_change` callback detects switching to the Algorithm
   tab when `modified=True` and triggers `node_graph.rebuild()` + `_rebuild_disasm()`.

4. **Modified tracking with confirmation**: Switching programs when edits are unsaved
   shows a modal confirmation dialog (Discard/Cancel), same as program_editor.

5. **Manual render loop**: Required for per-frame hover detection on disassembly pane
   and layout enforcement (pane sizing). Same pattern as algo_editor.

---

## Current State (2026-02-12)

### What works

- [x] ROM loading and program scanning (45 simple programs)
- [x] Program combo with Shift+Up/Down navigation
- [x] Algorithm tab: node graph, minimap, disassembly with hover/click highlighting
- [x] Program tab: handler widgets, modulator table, envelope table
- [x] Tab switching with node graph rebuild on modification
- [x] Debug runner (numpy snapshot capture, register waveforms on PC selection)
- [x] Control runner (SAMControl with envelope/LFO/modulation)
- [x] Plots: DRAM writes, WACC/Envelope/LFO, Output L/R
- [x] VCD export for GTKWave analysis (`/tmp/sam8905_debug.vcd`)
- [x] Audio playback (pw-play)
- [x] Layout engine switching (graphviz, compact, columns, saved)
- [x] Layout save (Ctrl+S)
- [x] Modified tracking with title indicator and discard confirmation
- [x] MIDI: Send to Device, Play Note, port selection (Test menu)
- [x] F1 shortcut (send + play)
- [x] Compiled program support (--compile flag)
- [x] Dev mode (--dev flag for raw byte display)
- [x] Breeze Dark theme (merged superset of both editors' themes)
- [x] Startup tested clean — no import errors, no runtime crashes

### What's missing / not yet tested interactively

- [ ] Verify handler edits are actually reflected in debug runner output
- [ ] Verify modulator/envelope edits affect control runner
- [ ] Verify node graph correctly rebuilds after handler slot changes
- [ ] Open ROM menu item (not wired — same as both predecessors)
- [ ] Copy/Paste program (not included — was unimplemented in program_editor too)
- [ ] Save Soundbank to file (not included — was unimplemented stub)

---

## Outlook / Future Work

### Short-term

- **Interactive verification**: Load a program, edit a PitchHandler detune, run debug,
  confirm D-RAM value changes. Same for amplitude/envelope edits in control mode.
- **Soundbank save**: Wire up File > Save Soundbank menu item.
- **Program header editing**: Name, flags, slot count fields (currently read-only).

### Medium-term

- **Undo/redo**: Track parameter changes for undo. Current approach (in-place mutation)
  would need shallow-copy snapshots or a command pattern.
- **Side-by-side comparison**: Show original ROM values vs edited values.
- **Copy/paste programs**: Serialize CompiledProgram to/from clipboard.
- **Multi-program soundbank**: Edit and upload banks of multiple programs.

### Long-term

- **Replace both predecessors**: Once stable, sound_editor.py becomes the single editor
  entry point. algo_editor.py and program_editor.py can be archived.
- **ARAM editing**: Visual instruction editing in the node graph (currently read-only).
- **Live MIDI monitoring**: Show real-time D-RAM state from MAME via Lua bridge.
