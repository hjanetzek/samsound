# samsound

Python toolkit for the **SAM8905** DSP chip by Dream.
Used in Hohner XE9/Adam, Wersi KF10/KF20/Max1, Solton MS3/MS4/MS5,
and Evolution EVS-1 synthesizers.

Includes a cycle-accurate interpreter, firmware-matching voice controller,
program compiler, and a DearPyGui-based sound editor.

## Install

```bash
# Core (interpreter, compiler, controller)
uv pip install -e .

# With GUI editor
uv pip install -e '.[editor]'

# Build C-accelerated interpreter (67x faster)
make
```

## Quick Start

```python
from samsound import SAMControl, parse_program

with open("rom.bin", "rb") as f:
    rom = f.read()

prog = parse_program(rom, program_address)
ctrl = SAMControl(rom_data=rom)
ctrl.note_on(channel=0, note=60, velocity=100, prog=prog)
```

## Launch Editor

```bash
python -m samsound.editor.app
python -m samsound.editor.app --rom path/to/rom.bin
```

## Package Structure

```
samsound/
├── core/           Interpreter, ARAM decoder, assembler, algorithm analysis
├── control/        Firmware-matching voice lifecycle (envelopes, LFO, modulation)
├── program/        Program compiler, parser, D-RAM stream handler definitions
└── editor/         DearPyGui sound editor (algorithm + program editors)
    └── widgets/    Handler and modulator UI widgets
```

## C Extension

The C interpreter is loaded via ctypes at runtime. Build with `make` or:

```bash
cd samsound/core
gcc -shared -fPIC -O2 -std=c99 -o libsam8905_interp.so interp_c.c -lm
```

Falls back to pure Python if the `.so` is not found.

## Dependencies

- **numpy** (core)
- **dearpygui** >= 1.9, **mido**, **python-rtmidi**, **pyyaml** (editor)
