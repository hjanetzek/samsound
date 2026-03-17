# samsound TODO

Consolidated from docs/WIP_*.md (2026-03-16). Many items in the WIP docs are
stale (already implemented but not checked off).

## High Priority — Editor Usability

- [ ] Wire up File > Open ROM menu item
- [ ] Wire up File > Save Soundbank to file
- [ ] Multi/Sub program table scanning (currently only Simple table scanned)
- [ ] Per-device ROM config (RomConfig dataclass with table offsets, auto-detect from ROM)
- [ ] Verify handler edits reflect in debug/control runner output
- [ ] Verify modulator/envelope edits affect control runner

## Medium Priority — Editor Features

- [ ] Program header editing: name, flags, slot count (currently read-only)
- [ ] Undo/redo for parameter changes
- [ ] Envelope graph visualization in handler widget
- [ ] Algorithm selection dropdown (programs can share algorithms via aram_ptr)
- [ ] Hex preview panel for compiled bytes (dev mode)
- [ ] Copy/paste programs (serialize CompiledProgram to clipboard)

## Medium Priority — Interpreter / Control

- [ ] Compare output waveform against MAME trace (end-to-end validation)
- [ ] Portamento support (dram_slot_portamento_update, PitchHandler bytes 8-9)
- [ ] Pitch bend (per-channel from XRAM, PitchHandler ctrl bit 7)
- [ ] Mod wheel → pitch (PitchHandler ctrl bit 6, global LFO)
- [ ] Aftertouch (marked "under development" in samSOUND manual)
- [ ] Fixed frequency mode (bypasses note lookup)

## Low Priority — Editor Polish

- [ ] Tooltip on hover showing full instruction decode and handler details
- [ ] Click instruction node to highlight all connected nodes/links
- [ ] Click D-RAM source to highlight all reading instructions
- [ ] Side panel with decoded instruction detail for selected node
- [ ] Compare two algorithms side-by-side
- [ ] Side-by-side original ROM vs edited values
- [ ] MAME trace overlay: load reference JSON, overlay as dashed lines on D-RAM plot

## Low Priority — ARAM Editing

- [ ] Edit A-RAM instruction words directly (hex input)
- [ ] Algorithm assembly from .ALG source format (samSOUND manual Section 6)
- [ ] Compile edited algorithm back to binary
- [ ] Drag-and-drop instruction reordering
- [ ] Add/remove instructions

## Future

- [ ] Export to ROM patch format
- [ ] Live MIDI monitoring via MAME Lua bridge
- [ ] Multi-program soundbank editing and upload
- [ ] VCD export for control runner (dual-trace: Python vs MAME)

## Cleanup

- [ ] Backward-compat symlinks in sam8905/ (WIP_samsound_package.md)
- [ ] Regenerate program exports with corrected naming (WIP_sound_program_structure.md)
- [ ] Update stale checkboxes in docs/WIP_*.md
