"""
Control runner for the SAM8905 algorithm editor.

Wraps SAMControl to run the full voice lifecycle (note-on → envelope/LFO →
modulation → D-RAM updates) and capture time series at each 90Hz control tick.
"""

from typing import Dict, List, Tuple

from ..control.sam_control import (
    SAMControl,
    SAMPLES_PER_UPDATE,
    MOD_TYPE_PITCH,
    MOD_TYPE_AMPLITUDE,
    MOD_TYPE_SKIP,
)
from ..program.compiler import CompiledProgram


_MOD_TYPE_NAMES = {
    MOD_TYPE_PITCH: "PITCH",
    MOD_TYPE_AMPLITUDE: "AMP",
    MOD_TYPE_SKIP: "SKIP",
}

_LFO_WAVE_NAMES = ["sin", "ramp+", "ramp-", "sq", "noise", "sin", "sin", "sin"]


class AlgoControlRunner:
    """Runs SAMControl with state capture for the algo editor."""

    def run(
        self,
        prog: CompiledProgram,
        note: int,
        velocity: int,
        n_frames: int,
        show_all_dram: bool = False,
    ) -> Tuple[Dict[str, Tuple[List[float], List[float]]], str]:
        """Run SAMControl for n_frames audio samples, capturing state at 90Hz.

        Args:
            prog: Compiled program to run
            note: MIDI note (0-127)
            velocity: MIDI velocity (1-127)
            n_frames: Number of audio samples (44100 = 1 second)
            show_all_dram: If True, include all D-RAM slots in plot/text

        Returns:
            (series_dict, state_text) where series_dict maps series name
            to (x_values, y_values) for plotting.
        """
        # Compile program into self-contained ROM so edited values are used
        scratch_rom = self._build_scratch_rom(prog)
        ctrl = SAMControl(rom_data=scratch_rom)
        ctrl.note_on(channel=0, note=note, velocity=velocity, prog=prog)

        # Find voice (assume slot 0)
        voice = ctrl.voices.voices.get(0)
        if voice is None:
            return {}, "No voice allocated (slot 0 unavailable)"

        # Check if interpreter supports per-slot WACC capture
        has_slot_capture = hasattr(ctrl.sam, 'execute_slot')

        # Capture buffers
        tick_xs: List[float] = []
        tick_frames: List[float] = []  # frame index at each tick (for vlines)
        # Per-handler control series: {label: [values]} on tick_xs
        ctrl_ticks: Dict[str, List[float]] = {}
        # Full-rate D-RAM (every frame)
        dram_frames: Dict[int, List[float]] = {i: [] for i in range(16)}
        frame_xs: List[float] = []
        # Full-rate audio for playback (not plotted)
        audio_l: List[float] = []
        audio_r: List[float] = []
        # Per-slot totals + per-PC WACC (every frame, on frame_xs)
        # {series_name: [values]}
        slot_series: Dict[str, List[float]] = {}

        # Unique LFO blocks used by active handlers
        active_blocks: Dict[int, List[str]] = {}  # blk_idx → [handler labels]
        for i, ms in enumerate(voice.mod_state):
            if ms.mod_type == MOD_TYPE_SKIP:
                continue
            tname = _MOD_TYPE_NAMES.get(ms.mod_type, "?")
            label = f"{tname}→D[{ms.dram_addr}]"
            blk = ms.get_lfo_block_index()
            active_blocks.setdefault(blk, []).append(label)

        tick_idx = 0

        def capture_dram():
            """Capture D-RAM state at every frame."""
            for addr in range(16):
                raw = ctrl.sam.state.dram[addr]
                signed = raw if raw < 0x40000 else raw - 0x80000
                dram_frames[addr].append(float(signed))

        def capture_tick():
            """Capture unique block Env/LFO values at each 90Hz tick."""
            nonlocal tick_idx
            tick_xs.append(float(tick_idx))
            tick_frames.append(float(frame_idx))

            v = ctrl.voices.voices.get(0)
            if v:
                for blk_idx, labels in active_blocks.items():
                    if blk_idx >= len(v.lfo_blocks):
                        continue
                    block = v.lfo_blocks[blk_idx]
                    targets = ",".join(labels)

                    # Envelope level (0-127)
                    ctrl_ticks.setdefault(
                        f"Env[{blk_idx}] {targets}", []).append(
                        float(block.level))

                    # LFO output (signed -128..127)
                    lfo_val = (block.output if block.output < 128
                               else block.output - 256)
                    key = f"LFO[{blk_idx}] {targets}"
                    if lfo_val != 0 or key in ctrl_ticks:
                        ctrl_ticks.setdefault(key, []).append(float(lfo_val))

            # Back-fill any series that didn't fire this tick
            n = len(tick_xs)
            for k in ctrl_ticks:
                while len(ctrl_ticks[k]) < n:
                    ctrl_ticks[k].append(
                        ctrl_ticks[k][-1] if ctrl_ticks[k] else 0.0)

            tick_idx += 1

        def get_active_slots() -> List[int]:
            """Return list of active (non-IDLE) slot indices."""
            slots = []
            for s in range(16):
                param15 = ctrl.sam.state.dram[(s << 4) | 15]
                if not (param15 & 0x800):
                    slots.append(s)
            return slots

        def execute_frame_slots():
            """Execute one frame via per-slot calls, capturing WACC per slot."""
            ctrl.sam.state.l_acc = 0
            ctrl.sam.state.r_acc = 0
            for slot in get_active_slots():
                sl, sr, contribs = ctrl.sam.execute_slot(slot)
                # Slot total
                slot_series.setdefault(f"S{slot} L", []).append(float(sl))
                slot_series.setdefault(f"S{slot} R", []).append(float(sr))
                # Per-PC WACC within this slot
                for pc, wl, wr in contribs:
                    if wl:
                        slot_series.setdefault(
                            f"S{slot} @PC{pc:02d} L", []).append(float(wl))
                    if wr:
                        slot_series.setdefault(
                            f"S{slot} @PC{pc:02d} R", []).append(float(wr))
            # Back-fill any series that didn't fire this frame with 0
            n_frames_so_far = len(frame_xs) + 1  # +1 for current frame
            for k in slot_series:
                while len(slot_series[k]) < n_frames_so_far:
                    slot_series[k].append(0.0)
            # Output = final accumulator (raw, not >>9)
            slot_series.setdefault("Output L", []).append(
                float(ctrl.sam.state.l_acc))
            slot_series.setdefault("Output R", []).append(
                float(ctrl.sam.state.r_acc))

        # Capture tick 0: initial state after note_on
        frame_idx = 0
        capture_dram()
        capture_tick()
        if has_slot_capture:
            execute_frame_slots()
        else:
            ctrl.sam.execute_frame()
        frame_xs.append(float(frame_idx))
        audio_l.append(float(ctrl.sam.state.l_acc >> 9))
        audio_r.append(float(ctrl.sam.state.r_acc >> 9))
        frame_idx += 1

        # Main generate loop
        ctrl.sample_counter = 1
        for i in range(n_frames - 1):
            ctrl.sample_counter += 1
            is_tick = ctrl.sample_counter >= SAMPLES_PER_UPDATE
            if is_tick:
                ctrl.sample_counter = 0
                ctrl.update()
                capture_tick()

            if has_slot_capture:
                execute_frame_slots()
            else:
                ctrl.sam.execute_frame()

            capture_dram()
            frame_xs.append(float(frame_idx))
            audio_l.append(float(ctrl.sam.state.l_acc >> 9))
            audio_r.append(float(ctrl.sam.state.r_acc >> 9))
            frame_idx += 1

        # Build series dict
        series: Dict[str, Tuple[List[float], List[float]]] = {}

        # Full-rate audio for playback (hidden, starts with _)
        if audio_l:
            series["_audio_l"] = (frame_xs, audio_l)
            series["_audio_r"] = (frame_xs, audio_r)

        # Per-slot WACC and output series (full-rate, on frame_xs)
        for name in sorted(slot_series.keys()):
            vals = slot_series[name]
            if any(v != 0.0 for v in vals):
                series[name] = (frame_xs[:len(vals)], vals)

        # D-RAM evolution per frame
        for addr in range(16):
            vals = dram_frames[addr]
            if not vals:
                continue
            if show_all_dram or not all(v == vals[0] for v in vals):
                series[f"D[{addr}] ctrl"] = (frame_xs, vals)

        # Tick markers for DRAM plot (vertical lines at tick frame positions)
        if tick_frames:
            series["_tick_markers"] = (tick_frames, tick_frames)

        # Per-handler control values (Env, LFO, Mod)
        for name in sorted(ctrl_ticks.keys()):
            vals = ctrl_ticks[name]
            if vals and not all(v == 0.0 for v in vals):
                series[name] = (tick_xs[:len(vals)], vals)

        # State text
        state_text = self._format_state_text(ctrl, voice,
                                             show_all_dram=show_all_dram)

        return series, state_text

    @staticmethod
    def _build_scratch_rom(prog: CompiledProgram) -> bytes:
        """Compile the current program into a self-contained ROM buffer.

        env_ptr and other pointers resolve to the compiled data.
        """
        base_addr = 0
        prog.compile(base_addr)
        return prog.compile_to_binary(base_addr)

    def _format_state_text(self, ctrl: SAMControl, voice,
                           show_all_dram: bool = False) -> str:
        """Format controller state as text for the log pane."""
        lines = []

        # Initial D-RAM
        lines.append("=== Initial D-RAM (slot 0) ===")
        for i in range(16):
            val = ctrl.sam.state.dram[i]
            if show_all_dram or val != 0:
                lines.append(f"  D[{i:2d}] = 0x{val:05X}")

        lines.append("")
        lines.append(f"Note: {voice.note}  Vel: {voice.velocity}")
        lines.append(f"Slots: {voice.slot_count}  Releasing: {voice.releasing}")

        # ModState summary
        lines.append("")
        lines.append("=== Modulation State ===")
        for i, ms in enumerate(voice.mod_state):
            type_name = _MOD_TYPE_NAMES.get(ms.mod_type, f"0x{ms.mod_type:02X}")
            lines.append(
                f"  [{i}] {type_name} D[{ms.dram_addr}]"
                f"  base=0x{ms.base_value:05X}"
                f"  ctrl=0x{ms.ctrl_flags:02X}"
            )

        # LFO block summary
        lines.append("")
        lines.append("=== LFO/Envelope Blocks ===")
        for i, block in enumerate(voice.lfo_blocks):
            if not (block.ctrl or block.depth_param or block.env_ptr):
                continue
            wave = _LFO_WAVE_NAMES[block.ctrl & 0x07]
            env_en = "env" if block.ctrl & 0x80 else "---"
            lines.append(
                f"  [{i}] {wave} depth={block.depth_param}"
                f"  level={block.level} {env_en}"
                f"  ptr=0x{block.env_ptr:04X}"
            )

        return "\n".join(lines)
