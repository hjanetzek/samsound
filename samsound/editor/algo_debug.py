"""
Debug runner for the SAM8905 algorithm editor.

Wraps SAM8905Interpreter to run the current algorithm with
computed DRAM initial values, capturing per-instruction register
snapshots into pre-allocated numpy arrays.

Uses compute_dram_from_handlers() from sam_control for firmware-matching
D-RAM initialization (ROL-based amplitude, velocity curve, detune,
keyboard scaling, channel volume, slope mode).
"""

from typing import Dict, List, Optional, Tuple
import numpy as np

from ..core.interpreter import SAM8905Interpreter, SNAPSHOT_DTYPE
from ..control.sam_control import compute_dram_from_handlers

# Maximum instructions per frame (32 - 2 reserved)
MAX_PC = 30


class AlgoDebugRunner:
    """Runs an algorithm through the interpreter, capturing execution data."""

    def __init__(self, aram_words: List[int], dram_handlers: List,
                 rom: Optional[bytes] = None,
                 kbd_tables: Optional[List[bytes]] = None,
                 channel_volume: int = 0x7F):
        self.aram_words = aram_words[:32] if len(aram_words) >= 32 else aram_words
        self.dram_handlers = dram_handlers
        self.rom = rom
        self.kbd_tables = kbd_tables
        self.channel_volume = channel_volume
        self.interpreter = SAM8905Interpreter()
        self.slot_idx = 0  # Run as slot 0

        # Filled by run_frames()
        self.snapshots: Optional[np.ndarray] = None  # (n_frames, MAX_PC) structured
        self.pc_count: Optional[np.ndarray] = None    # actual PCs per frame
        self.output: Optional[np.ndarray] = None      # (n_frames, 2) L/R samples

    def _compute_dram(self, midi_note: int = 60, velocity: int = 100) -> List[int]:
        """Compute 16 DRAM words using firmware-matching formula."""
        return compute_dram_from_handlers(
            self.dram_handlers, self.aram_words,
            midi_note, velocity,
            rom=self.rom,
            channel_volume=self.channel_volume,
            kbd_tables=self.kbd_tables,
        )

    def init_dram(self, midi_note: int = 60, velocity: int = 100):
        """Reset interpreter and load ARAM + computed DRAM."""
        dram_words = self._compute_dram(midi_note, velocity)
        self.interpreter.reset()
        self.interpreter.load_aram(self.aram_words, offset=0)
        self.interpreter.load_dram(self.slot_idx, dram_words)

    def run_frames(self, n_frames: int, midi_note: int = 60,
                   velocity: int = 100) -> None:
        """Run N frames and capture per-instruction snapshots.

        Results are stored in self.snapshots, self.pc_count, and self.output.
        """
        self.init_dram(midi_note, velocity)

        s = self.interpreter.state

        # Pre-allocate snapshot array
        self.snapshots = np.zeros((n_frames, MAX_PC), dtype=SNAPSHOT_DTYPE)
        self.pc_count = np.zeros(n_frames, dtype=np.int32)
        self.output = np.zeros((n_frames, 2), dtype=np.int32)

        for frame_idx in range(n_frames):
            s.l_acc = 0
            s.r_acc = 0

            n_inst = 0
            for pc in range(MAX_PC):
                inst = s.aram[pc]
                if inst == 0x7FFF:  # FIN
                    break
                self.interpreter.execute_instruction(
                    self.slot_idx, inst, pc,
                    snap_array=self.snapshots,
                    snap_idx=(frame_idx, pc))
                n_inst += 1

            self.pc_count[frame_idx] = n_inst
            self.output[frame_idx, 0] = s.l_acc >> 9
            self.output[frame_idx, 1] = s.r_acc >> 9

    def format_init_dram(self, midi_note: int = 60, velocity: int = 100,
                         show_all: bool = False) -> str:
        """Format initial DRAM values as text header."""
        dram = self._compute_dram(midi_note, velocity)
        lines = ["=== Initial DRAM ==="]
        for i in range(16):
            if show_all or dram[i] != 0:
                lines.append(f"  D[{i:2d}] = 0x{dram[i]:05X}")
        lines.append("")
        return "\n".join(lines)

    def extract_series(self) -> Dict[str, Tuple[List[float], List[float]]]:
        """Extract named time series from snapshots for plotting.

        Returns a dict of series_name -> (x_values, y_values).

        Series produced:
        - "D[N]"       : DRAM slot N value over time (19-bit, signed)
        - "ACC L @PCnn": left accumulator contribution at WACC PC
        - "ACC R @PCnn": right accumulator contribution at WACC PC
        - "Output L"   : left sample output per frame
        - "Output R"   : right sample output per frame
        """
        if self.snapshots is None or self.output is None:
            return {}

        n = len(self.output)
        frames = [float(i) for i in range(n)]
        result: Dict[str, Tuple[List[float], List[float]]] = {}

        result["Output L"] = (frames, self.output[:, 0].astype(float).tolist())
        result["Output R"] = (frames, self.output[:, 1].astype(float).tolist())

        # Collect DRAM writes and WACC contributions across all frames
        dram_addrs: set = set()
        wacc_pcs: set = set()
        n_pc = int(self.pc_count.max()) if n > 0 else 0

        for pc in range(n_pc):
            col = self.snapshots[:, pc]
            # Check if any frame has a DRAM write at this PC
            has_write = np.any(col['dram_addr'] >= 0)
            if has_write:
                addrs = col['dram_addr']
                for a in np.unique(addrs[addrs >= 0]):
                    dram_addrs.add(int(a))

            # Check if WACC fires at this PC (l_acc changes between pc-1 and pc)
            # We detect WACC by checking if l_acc or r_acc changed
            if pc > 0:
                prev_col = self.snapshots[:, pc - 1]
                wacc_fired = (col['l_acc'] != prev_col['l_acc']) | (col['r_acc'] != prev_col['r_acc'])
            else:
                wacc_fired = (col['l_acc'] != 0) | (col['r_acc'] != 0)
            if np.any(wacc_fired):
                wacc_pcs.add(pc)

        # Build DRAM series with carry-forward
        dram_current: Dict[int, float] = {}
        dram_series: Dict[int, List[float]] = {a: [0.0] * n for a in dram_addrs}

        for frame_idx in range(n):
            for pc in range(int(self.pc_count[frame_idx])):
                snap = self.snapshots[frame_idx, pc]
                addr = int(snap['dram_addr'])
                if addr >= 0:
                    raw = int(snap['dram_new'])
                    signed_val = raw if raw < 0x40000 else raw - 0x80000
                    dram_current[addr] = float(signed_val)

            for addr in dram_addrs:
                if addr in dram_current:
                    dram_series[addr][frame_idx] = dram_current[addr]

        for addr in sorted(dram_addrs):
            result[f"D[{addr}]"] = (frames, dram_series[addr])

        # Build WACC contribution series
        for pc in sorted(wacc_pcs):
            col = self.snapshots[:, pc]
            if pc > 0:
                prev_col = self.snapshots[:, pc - 1]
                l_contrib = (col['l_acc'] - prev_col['l_acc']).astype(float)
                r_contrib = (col['r_acc'] - prev_col['r_acc']).astype(float)
            else:
                l_contrib = col['l_acc'].astype(float)
                r_contrib = col['r_acc'].astype(float)
            result[f"ACC L @PC{pc:02d}"] = (frames, l_contrib.tolist())
            result[f"ACC R @PC{pc:02d}"] = (frames, r_contrib.tolist())

        return result

    def extract_register_series(self, pc: int) -> Dict[str, Tuple[List[float], List[float]]]:
        """Extract register values at a specific PC across all frames.

        Returns series for registers that actually change across frames.
        Only includes non-constant series.
        """
        if self.snapshots is None or self.pc_count is None:
            return {}

        n = len(self.snapshots)
        # Only use frames where this PC was actually executed
        valid = self.pc_count > pc
        if not np.any(valid):
            return {}

        col = self.snapshots[:, pc]
        frames = np.arange(n, dtype=np.float64)
        result: Dict[str, Tuple[List[float], List[float]]] = {}

        # 19-bit signed fields
        for field_name in ('a', 'b', 'bus', 'mul'):
            vals = col[field_name].astype(np.float64)
            vals[vals >= 0x40000] -= 0x80000
            if np.any(vals != vals[0]):
                result[field_name.upper()] = (frames.tolist(), vals.tolist())

        # 12-bit signed fields
        for field_name in ('x', 'y'):
            vals = col[field_name].astype(np.float64)
            vals[vals >= 0x800] -= 0x1000
            if np.any(vals != vals[0]):
                result[field_name.upper()] = (frames.tolist(), vals.tolist())

        # 12-bit unsigned PHI
        vals = col['phi'].astype(np.float64)
        if np.any(vals != vals[0]):
            result['PHI'] = (frames.tolist(), vals.tolist())

        # 9-bit WF
        vals = col['wf'].astype(np.float64)
        if np.any(vals != vals[0]):
            result['WF'] = (frames.tolist(), vals.tolist())

        # Boolean carry
        vals = col['carry'].astype(np.float64)
        if np.any(vals != vals[0]):
            result['CARRY'] = (frames.tolist(), vals.tolist())

        # Accumulators (24-bit signed)
        for field_name in ('l_acc', 'r_acc'):
            vals = col[field_name].astype(np.float64)
            if np.any(vals != vals[0]):
                label = 'L_ACC' if field_name == 'l_acc' else 'R_ACC'
                result[label] = (frames.tolist(), vals.tolist())

        return result

    def export_vcd(self, path: str) -> None:
        """Export captured snapshots as IEEE 1364 VCD for GTKWave.

        Time model: time = frame * 32 + pc
        """
        if self.snapshots is None or self.pc_count is None:
            return

        n_frames = len(self.snapshots)

        # Signal definitions: (name, width, key)
        signals = [
            ('PC', 5, None),
            ('A', 19, 'a'),
            ('B', 19, 'b'),
            ('BUS', 19, 'bus'),
            ('X', 12, 'x'),
            ('Y', 12, 'y'),
            ('PHI', 12, 'phi'),
            ('WF', 9, 'wf'),
            ('MUL', 19, 'mul'),
            ('CARRY', 1, 'carry'),
            ('MIX_L', 3, 'mix_l'),
            ('MIX_R', 3, 'mix_r'),
            ('L_ACC', 24, 'l_acc'),
            ('R_ACC', 24, 'r_acc'),
        ]

        # Add DRAM signals D[0..15]
        dram_signals = [(f'D{i}', 19) for i in range(16)]

        # VCD identifier characters (printable ASCII starting from '!')
        id_chars = [chr(i) for i in range(33, 127)]

        with open(path, 'w') as f:
            # Header
            f.write("$timescale 1ns $end\n")
            f.write("$scope module SAM8905 $end\n")

            sig_ids = {}
            idx = 0
            for name, width, _key in signals:
                sig_ids[name] = id_chars[idx]
                f.write(f"$var wire {width} {id_chars[idx]} {name} $end\n")
                idx += 1
            for name, width in dram_signals:
                sig_ids[name] = id_chars[idx]
                f.write(f"$var wire {width} {id_chars[idx]} {name} $end\n")
                idx += 1

            f.write("$upscope $end\n")
            f.write("$enddefinitions $end\n")

            # Track previous values for change-only emission
            prev_vals: Dict[str, int] = {}
            # Track DRAM state
            dram_state = [0] * 16

            def emit_signal(sig_name: str, width: int, value: int):
                if prev_vals.get(sig_name) == value:
                    return
                prev_vals[sig_name] = value
                sid = sig_ids[sig_name]
                if width == 1:
                    f.write(f"{value & 1}{sid}\n")
                else:
                    bits = format(value & ((1 << width) - 1), f'0{width}b')
                    f.write(f"b{bits} {sid}\n")

            # Dump values
            for frame_idx in range(n_frames):
                n_inst = int(self.pc_count[frame_idx])
                for pc in range(n_inst):
                    time = frame_idx * 32 + pc
                    f.write(f"#{time}\n")

                    snap = self.snapshots[frame_idx, pc]

                    emit_signal('PC', 5, pc)
                    for name, width, key in signals:
                        if key is not None:
                            emit_signal(name, width, int(snap[key]))

                    # Update DRAM state from snapshot
                    dram_addr = int(snap['dram_addr'])
                    if dram_addr >= 0 and dram_addr < 16:
                        dram_state[dram_addr] = int(snap['dram_new'])
                        emit_signal(f'D{dram_addr}', 19, dram_state[dram_addr])

    def format_log(self, max_frames: int = 0) -> str:
        """Format snapshots as readable text for the debug pane."""
        if self.snapshots is None or self.output is None:
            return ""

        lines = []
        n = len(self.output)
        n_display = n if max_frames <= 0 else min(n, max_frames)

        for frame_idx in range(n_display):
            l_sample = int(self.output[frame_idx, 0])
            r_sample = int(self.output[frame_idx, 1])
            lines.append(
                f"--- Frame {frame_idx:3d} ---  "
                f"L={l_sample:+6d}  R={r_sample:+6d}")

            n_inst = int(self.pc_count[frame_idx])
            for pc in range(n_inst):
                snap = self.snapshots[frame_idx, pc]
                parts = []

                # DRAM write
                dram_addr = int(snap['dram_addr'])
                if dram_addr >= 0:
                    parts.append(f"D[{dram_addr}]=0x{int(snap['dram_new']):05X}")

                # WACC contribution (detect by l_acc/r_acc change)
                if pc > 0:
                    prev = self.snapshots[frame_idx, pc - 1]
                    l_delta = int(snap['l_acc']) - int(prev['l_acc'])
                    r_delta = int(snap['r_acc']) - int(prev['r_acc'])
                else:
                    l_delta = int(snap['l_acc'])
                    r_delta = int(snap['r_acc'])

                if l_delta or r_delta:
                    parts.append(f"ACC L{l_delta:+d} R{r_delta:+d}")

                if parts:
                    lines.append(f"  PC{pc:02d}: " + " ".join(parts))

        return "\n".join(lines)
