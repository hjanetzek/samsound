# `samsound` Python Package — DONE 2026-03-15

Bundle the SAM8905 interpreter, controller, and editor into a standalone
`samsound` Python package, independent of the MAME tree.

**Status**: Migrated to `sam8905/samsound/` as its own git repo (commit `288792d`).
Installed via `uv pip install -e .`. Editor launches with `python -m samsound.editor.app`.

## Current Layout (in `sam8905/`)

Everything lives flat in `sam8905/` with `editor/` as a subdirectory. Imports
use `sys.path` hacks. The C shared library sits next to the Python files.
Test/analysis scripts are mixed with core modules.

## Proposed Layout

```
samsound/
├── pyproject.toml
├── Makefile                    # builds C extensions
├── README.md
│
├── samsound/
│   ├── __init__.py
│   │
│   ├── core/                   # DSP interpreter + instruction decode
│   │   ├── __init__.py
│   │   ├── interpreter.py      ← sam8905_interpreter.py
│   │   ├── interp_c.py         ← sam8905_interp_c.py
│   │   ├── interp_c.c          ← sam8905_interp_c.c
│   │   ├── aram_decoder.py     ← sam8905_aram_decoder.py
│   │   ├── assembler.py        ← sam8905_assembler.py
│   │   └── algo_analysis.py    ← sam8905_algo_analysis.py
│   │
│   ├── control/                # Firmware-matching voice lifecycle
│   │   ├── __init__.py
│   │   └── sam_control.py      ← sam_control.py (unchanged, large file)
│   │
│   ├── program/                # Program compile/parse/DRAM
│   │   ├── __init__.py
│   │   ├── compiler.py         ← program_compiler.py
│   │   ├── parser.py           ← program_parser.py
│   │   └── dram_stream.py      ← dram_stream_compiler.py
│   │
│   └── editor/                 # GUI application
│       ├── __init__.py
│       ├── app.py              ← sound_editor.py (entry point)
│       ├── algo_editor.py
│       ├── program_editor.py
│       ├── algo_node_graph.py
│       ├── algo_layout.py
│       ├── algo_node_themes.py
│       ├── algo_debug.py
│       ├── algo_control_runner.py
│       ├── soundbank_builder.py
│       ├── midi_sender.py
│       ├── algo_layouts.json
│       └── widgets/
│           ├── __init__.py
│           ├── handlers.py
│           ├── modulators.py
│           └── dram_word.py
│
├── tests/
│   ├── test_compiler_round_trip.py
│   └── test_interp_c.py
│
└── tools/                      # Standalone CLI scripts & WIP utilities
    ├── codegen.py              ← sam8905_codegen.py (WIP, extend later)
    ├── compare_dram.py
    ├── compile_program_data.py
    ├── create_minimal_soundbank.py
    └── verify_program_compiler.py
```

## Files NOT Included

These stay in `sam8905/` (MAME-specific, analysis, one-off):

- `firmware/` — C firmware extracts for MAME trace comparison
- `scripts/` — Lua MAME debug scripts
- `notebooks/` — Jupyter analysis notebooks
- `cache/` — MAME trace captures
- `WIP_*.md` — Work-in-progress docs
- `editor/lib/` — Vendored GUI libs (DearBagPlayer, NodeGraphQt, etc.)

## Import Changes

Current (sys.path hack):
```python
from sam_control import SAMControl
from program_compiler import CompiledProgram
from sam8905_interp_c import SAM8905InterpreterC
```

Proposed (proper package imports):
```python
from samsound.control.sam_control import SAMControl
from samsound.program.compiler import CompiledProgram
from samsound.core.interp_c import SAM8905InterpreterC
```

Public re-exports in `samsound/__init__.py`:
```python
from samsound.control.sam_control import SAMControl
from samsound.core.interpreter import SAM8905Interpreter
from samsound.program.compiler import CompiledProgram
from samsound.program.parser import parse_program
```

## pyproject.toml

```toml
[project]
name = "samsound"
version = "0.1.0"
description = "SAM8905 DSP interpreter, voice controller, and sound editor"
requires-python = ">=3.10"
dependencies = [
    "numpy",
]

[project.optional-dependencies]
editor = [
    "dearpygui>=1.9",
    "mido",
    "python-rtmidi",
    "pyyaml",
]

[project.scripts]
samsound-editor = "samsound.editor.app:main"
```

## C Extension Build

The C interpreter (`interp_c.c`) is loaded via ctypes at runtime, not a
setuptools extension. Build with:

```bash
cd samsound/samsound/core
gcc -shared -fPIC -O2 -std=c99 -o libsam8905_interp.so interp_c.c -lm
```

The Makefile handles this. `interp_c.py` searches for the .so relative to
its own `__file__`.

## Migration Steps

- [x] Create `samsound/` repo with proposed directory structure
- [x] Copy files with renames per table above
- [x] Update all imports to use package-relative paths (relative intra-package, absolute in tools/tests)
- [x] Add `__init__.py` with public re-exports for each subpackage
- [x] Write `pyproject.toml` with dependencies
- [x] Write `Makefile` for C extension build
- [x] Update `interp_c.py` .so search path (already uses `Path(__file__).parent`)
- [x] Verify: `uv pip install -e .` — all imports OK
- [x] Verify: editor launches with `python -m samsound.editor.app`
- [ ] Keep symlinks or copies in `sam8905/` during transition so MAME
  workflow doesn't break
