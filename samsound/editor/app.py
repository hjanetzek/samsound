#!/usr/bin/env python3
"""
SAM8905 Sound Editor — Integrated Algorithm + Program Editor

Combines the algorithm visual editor (node graph, disassembly, debug/control
runner, plots) with the program parameter editor (handler widgets, modulator/
envelope tables) in a tabbed center pane.

Usage:
    python3 editor/sound_editor.py [--rom ROM_PATH] [--scale SCALE] [--layout ENGINE] [--compile] [--dev]
"""

import sys
import os
import struct
import subprocess
import tempfile

# Add parent directory to path for imports

import dearpygui.dearpygui as dpg
from typing import Dict, List, Optional, Tuple

from ..core.algo_analysis import classify_algorithm
from ..program.parser import parse_program, get_word_be
from ..program.compiler import (
    CompiledProgram, Modulator, Envelope,
    PitchHandler, AmplitudeHandler, XferHandler, SlotNopHandler, OutputHandler
)
from .algo_node_graph import AlgoNodeGraph, LAYOUT_ENGINES
from .algo_debug import AlgoDebugRunner
from .algo_control_runner import AlgoControlRunner
from .soundbank_builder import build_soundbank
from .midi_sender import (
    MIDI_AVAILABLE, list_midi_ports, find_default_port,
    send_soundbank, play_test_note, send_program_change
)
from .widgets import create_handler_widget, ModulatorTableWidget, EnvelopeTableWidget
from .widgets.handlers import HandlerWidgetConfig
from .widgets.modulators import ModulatorWidgetConfig

# Sentinel base for compiled programs (negative addresses)
_COMPILED_SENTINEL = -1

# Default ROM path
DEFAULT_ROM = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"

# UI Scale factor
SCALE = 2.0

# Base font size in pixels
BASE_FONT_SIZE = 13

# Dev mode — shows raw byte display in handler widgets
DEV_MODE = False

# Font search paths: (regular, bold) pairs — first match wins
FONT_PAIRS = [
    ("/usr/share/fonts/noto/NotoSans-Regular.ttf",
     "/usr/share/fonts/noto/NotoSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/DejaVuSans.ttf",
     "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/Hack-Regular.ttf",
     "/usr/share/fonts/TTF/Hack-Bold.ttf"),
]

# Handler type friendly names
_HANDLER_TYPE_NAMES = {
    "PitchHandler": "Pitch",
    "AmplitudeHandler": "Amplitude",
    "XferHandler": "XFer",
    "SlotNopHandler": "-",
    "OutputHandler": "Output",
    "XferWrapHandler": "XFer",
    "ConstHandler": "Const",
}


def scaled(value: int) -> int:
    """Apply scale factor to a dimension."""
    return int(value * SCALE)


# =============================================================================
# Sound Editor
# =============================================================================

class SoundEditor:
    """Integrated algorithm + program editor."""

    def __init__(self, rom_path: str = DEFAULT_ROM):
        self.rom_path = rom_path
        self.rom_data: bytes = b''

        # Program state (shared between algo + program tabs)
        self.current_program = None
        self.current_program_addr = None
        self.programs: List[Tuple[str, int]] = []
        self.compiled_programs: Dict[int, CompiledProgram] = {}

        # Algo tab state
        self.node_graph: Optional[AlgoNodeGraph] = None
        self.disasm_items: Dict[int, int] = {}   # pc -> selectable item id
        self._item_to_pc: Dict[int, int] = {}    # item id -> pc
        self._last_hover_pc: Optional[int] = None
        self._selected_pc: Optional[int] = None

        # Debug/control runner state
        self._run_mode = "debug"  # "debug" or "control"
        self._last_series: Optional[Dict[str, Tuple[List[float], List[float]]]] = None
        self._play_proc = None

        # Program tab state
        self.modified = False
        self.pending_program_addr = None

        # MIDI
        self.midi_port = find_default_port()

        self._load_rom()
        self._scan_programs()

    # ── ROM and program scanning ──────────────────────────────────────

    def _load_rom(self):
        with open(self.rom_path, 'rb') as f:
            self.rom_data = f.read()

    def _scan_programs(self):
        """Scan ROM for all programs."""
        self.programs = []
        tables = [
            (0x00C4, 46, "Simple"),
        ]
        seen_addrs = set()
        for ptr_table, num_programs, category in tables:
            for i in range(num_programs):
                prog_addr = get_word_be(self.rom_data, ptr_table + i * 2)
                if prog_addr < len(self.rom_data) and prog_addr not in seen_addrs:
                    seen_addrs.add(prog_addr)
                    try:
                        prog = parse_program(self.rom_data, prog_addr)
                        self.programs.append((f"{prog.name} ({category})", prog_addr))
                    except Exception:
                        pass
        self.programs.sort(key=lambda x: x[0].lower())

    def add_compiled_program(self, prog: CompiledProgram):
        """Add a compiled program to the program list."""
        global _COMPILED_SENTINEL
        sentinel = _COMPILED_SENTINEL
        _COMPILED_SENTINEL -= 1
        prog.compile(base_addr=0x8000)
        self.compiled_programs[sentinel] = prog
        self.programs.append((f"{prog.name} (Compiled)", sentinel))

    # ── Program loading ───────────────────────────────────────────────

    def load_program(self, addr: int):
        """Load a program and rebuild both tabs."""
        self.current_program_addr = addr
        if addr in self.compiled_programs:
            self.current_program = self.compiled_programs[addr]
        else:
            self.current_program = parse_program(self.rom_data, addr)

        self.clear_modified()
        self._update_info()

        # Rebuild algo tab
        prog = self.current_program
        if prog.aram_words and len(prog.aram_words) >= 32:
            self.node_graph.rebuild(prog.aram_words[:32], prog.dram_handlers)
        else:
            self.node_graph.clear()
        self._rebuild_disasm()

        # Rebuild program tab
        self._rebuild_program_tab()

    def request_load_program(self, addr: int):
        """Request to load a program, showing confirmation if modified."""
        if self.modified:
            self.pending_program_addr = addr
            if dpg.does_item_exist("confirm_dialog"):
                dpg.configure_item("confirm_dialog", show=True)
        else:
            self.load_program(addr)

    def confirm_discard(self):
        """User confirmed discarding changes."""
        if dpg.does_item_exist("confirm_dialog"):
            dpg.configure_item("confirm_dialog", show=False)
        if self.pending_program_addr is not None:
            self.load_program(self.pending_program_addr)
            self.pending_program_addr = None
            if dpg.does_item_exist("program_combo"):
                for name, addr in self.programs:
                    if addr == self.current_program_addr:
                        dpg.set_value("program_combo", name)
                        break

    def cancel_discard(self):
        """User cancelled, keep current program."""
        if dpg.does_item_exist("confirm_dialog"):
            dpg.configure_item("confirm_dialog", show=False)
        self.pending_program_addr = None
        if dpg.does_item_exist("program_combo"):
            for name, addr in self.programs:
                if addr == self.current_program_addr:
                    dpg.set_value("program_combo", name)
                    break

    # ── Modified tracking ─────────────────────────────────────────────

    def mark_modified(self):
        if not self.modified:
            self.modified = True
            self._update_title()

    def clear_modified(self):
        self.modified = False
        self._update_title()

    def _update_title(self):
        title = "SAM8905 Sound Editor"
        if self.current_program:
            title += f" - {self.current_program.name}"
        if self.modified:
            title += " *"
        if dpg.does_item_exist("main_window"):
            dpg.set_viewport_title(title)

    # ── Algorithm info ────────────────────────────────────────────────

    def _update_info(self):
        """Update the info text with algorithm classification."""
        if self.current_program is None:
            return
        prog = self.current_program
        info = f"  A-RAM: 0x{prog.aram_ptr:04X}" if prog.aram_ptr else "  A-RAM: None"
        info += f"  Slots: {prog.flags & 0x0F}"

        if prog.aram_words and len(prog.aram_words) >= 32:
            cat, n_osc, n_wf, topology, _ = classify_algorithm(prog.aram_words[:32])
            info += f"  [{cat}] {n_osc} osc, {n_wf} wf"
            if topology:
                info += f"  ({' | '.join(topology)})"

        if dpg.does_item_exist("algo_info_text"):
            dpg.set_value("algo_info_text", info)

    # ── Disassembly pane ──────────────────────────────────────────────

    def _rebuild_disasm(self):
        """Rebuild the disassembly pane from current node graph trace."""
        if not dpg.does_item_exist("disasm_pane"):
            return
        dpg.delete_item("disasm_pane", children_only=True)
        self.disasm_items.clear()
        self._item_to_pc.clear()
        self._last_hover_pc = None
        self._selected_pc = None

        if not self.node_graph or not self.node_graph._trace:
            return

        for pc, text, is_active in self.node_graph.get_disassembly():
            if is_active:
                sel = dpg.add_selectable(
                    label=text, parent="disasm_pane",
                    callback=on_disasm_click, user_data=self)
                self.disasm_items[pc] = sel
                self._item_to_pc[sel] = pc
            else:
                dpg.add_text(text, parent="disasm_pane", color=(70, 74, 82))

    # ── Program tab widgets ───────────────────────────────────────────

    def _rebuild_program_tab(self):
        """Rebuild handler + modulator widgets for current program."""
        if not dpg.does_item_exist("handlers_container"):
            return

        dpg.delete_item("handlers_container", children_only=True)
        dpg.delete_item("modulators_container", children_only=True)

        prog = self.current_program
        if prog is None:
            return

        # Handler widgets
        handler_config = HandlerWidgetConfig(scale=SCALE, dev_mode=DEV_MODE)

        def on_handler_change(field_name, value):
            self.mark_modified()

        for i, handler in enumerate(prog.dram_handlers):
            handler_type = type(handler).__name__
            display_name = _HANDLER_TYPE_NAMES.get(handler_type, handler_type)
            with dpg.collapsing_header(
                label=f"Slot {i}: {display_name}",
                parent="handlers_container",
                default_open=(i < 3)
            ) as header:
                create_handler_widget(handler, header, on_handler_change, handler_config)

        # Modulator + envelope tables
        mod_config = ModulatorWidgetConfig(scale=SCALE)

        def on_mod_change(mod_idx, field_name, value):
            self.mark_modified()

        def on_env_change(env_idx, seg_idx, field_name, value):
            self.mark_modified()

        mod_widget = ModulatorTableWidget(
            prog.modulators, prog.envelopes,
            "modulators_container",
            on_change=on_mod_change,
            config=mod_config
        )
        mod_widget.build()

        dpg.add_separator(parent="modulators_container")
        dpg.add_text("Envelopes", parent="modulators_container", color=(150, 200, 255))

        env_widget = EnvelopeTableWidget(
            prog.envelopes,
            "modulators_container",
            on_change=on_env_change,
            config=mod_config
        )
        env_widget.build()

    # ── Debug / Control runners ───────────────────────────────────────

    def run_debug(self):
        """Run the interpreter on the current program and display results."""
        if not self.current_program:
            return
        prog = self.current_program
        if not prog.aram_words or len(prog.aram_words) < 32:
            return

        n_frames = int(dpg.get_value("debug_frames") or 1000)
        midi_note = int(dpg.get_value("debug_note") or 60)
        velocity = int(dpg.get_value("debug_velocity") or 100)

        kbd_tables = prog.kbd_scaling.tables if prog.kbd_scaling else None
        runner = AlgoDebugRunner(prog.aram_words[:32], prog.dram_handlers,
                                rom=self.rom_data, kbd_tables=kbd_tables)
        runner.run_frames(n_frames, midi_note, velocity)

        show_all = bool(dpg.get_value("show_all_dram"))
        text = runner.format_init_dram(midi_note, velocity, show_all=show_all) + runner.format_log()
        if dpg.does_item_exist("debug_log"):
            dpg.set_value("debug_log", text)

        series = runner.extract_series()
        self._last_series = series
        self._update_plots(series)

    def run_control(self):
        """Run SAMControl on the current program and display results."""
        if not self.current_program:
            return
        prog = self.current_program
        if not prog.aram_words or len(prog.aram_words) < 32:
            return

        duration_s = float(dpg.get_value("ctrl_duration") or 2.0)
        midi_note = int(dpg.get_value("debug_note") or 60)
        velocity = int(dpg.get_value("debug_velocity") or 100)

        show_all = bool(dpg.get_value("show_all_dram"))
        n_frames = int(duration_s * 44100)
        runner = AlgoControlRunner()
        series, state_text = runner.run(prog, midi_note, velocity, n_frames,
                                        show_all_dram=show_all)

        if dpg.does_item_exist("debug_log"):
            dpg.set_value("debug_log", state_text)

        self._last_series = series
        self._update_plots(series)

    def _update_plots(self, series):
        """Populate Control, DRAM, and WACC/Output plots from extracted series.

        Left:   Control values (Env[N], LFO[N]) — host-calculated
        Center: DRAM values (D[N], tick markers)
        Right:  WACC + Output (ACC contributions, WACC, Output L/R)
        """
        for axis_tag in ("plot_ctrl_y", "plot_dram_y", "plot_output_y"):
            if dpg.does_item_exist(axis_tag):
                dpg.delete_item(axis_tag, children_only=True)

        for name, (xs, ys) in series.items():
            if name == "_tick_markers":
                item = dpg.add_inf_line_series(xs, label="ticks",
                                               parent="plot_dram_y")
                with dpg.theme() as t:
                    with dpg.theme_component(dpg.mvInfLineSeries):
                        dpg.add_theme_color(dpg.mvPlotCol_Line,
                                            (180, 40, 40, 80),
                                            category=dpg.mvThemeCat_Plots)
                dpg.bind_item_theme(item, t)
                continue
            if name.startswith("_"):
                continue  # hidden series (e.g. _audio_l/r for playback)
            if (name.startswith("Env[") or name.startswith("LFO[")):
                axis = "plot_ctrl_y"
            elif name.startswith("D["):
                axis = "plot_dram_y"
            else:
                # S0 L/R, S0 @PCnn L/R, Output L/R
                axis = "plot_output_y"
            dpg.add_line_series(xs, ys, label=name, parent=axis)

        for axis in ("plot_ctrl_x", "plot_ctrl_y",
                      "plot_dram_x", "plot_dram_y",
                      "plot_output_x", "plot_output_y"):
            if dpg.does_item_exist(axis):
                dpg.fit_axis_data(axis)

    def play_audio(self):
        """Play the last generated output as normalized 16-bit stereo WAV."""
        if not self._last_series:
            return
        out_l = self._last_series.get("_audio_l")
        out_r = self._last_series.get("_audio_r")
        if not out_l or not out_r:
            return

        samples_l = out_l[1]
        samples_r = out_r[1]
        n = min(len(samples_l), len(samples_r))
        if n == 0:
            return

        if self._play_proc and self._play_proc.poll() is None:
            self._play_proc.terminate()

        peak = max(
            max(abs(v) for v in samples_l),
            max(abs(v) for v in samples_r),
        )
        if peak == 0:
            return

        audio_scale = 32000.0 / peak

        pcm = bytearray(n * 4)
        for i in range(n):
            l = max(-32768, min(32767, int(samples_l[i] * audio_scale)))
            r = max(-32768, min(32767, int(samples_r[i] * audio_scale)))
            struct.pack_into('<hh', pcm, i * 4, l, r)

        tmp = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)
        try:
            import wave
            with wave.open(tmp.name, 'wb') as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(44100)
                wf.writeframes(bytes(pcm))
            self._play_proc = subprocess.Popen(
                ['pw-play', tmp.name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            print(f"Play failed: {e}", file=sys.stderr)

    # ── MIDI / Soundbank ──────────────────────────────────────────────

    def build_current_soundbank(self) -> bytes | None:
        """Build soundbank from current program."""
        if self.current_program_addr is None:
            return None
        return build_soundbank(
            self.rom_data, self.current_program_addr,
            program=self.current_program
        )

    def send_to_device(self, program_number: int = 112) -> tuple[bool, str]:
        """Send current program to device via MIDI SysEx."""
        if not MIDI_AVAILABLE:
            return False, "MIDI not available - install python-rtmidi and mido"
        soundbank = self.build_current_soundbank()
        if soundbank is None:
            return False, "No program loaded"
        return send_soundbank(soundbank, self.midi_port, program_number)

    def test_note(self, note: int = 60, velocity: int = 100,
                  duration: float = 1.0) -> tuple[bool, str]:
        """Play a test note on the device."""
        if not MIDI_AVAILABLE:
            return False, "MIDI not available"
        return play_test_note(self.midi_port, note, velocity, duration)

    def set_status(self, message: str):
        if dpg.does_item_exist("status_text"):
            dpg.set_value("status_text", f"Status: {message}")

    # ── Navigation ────────────────────────────────────────────────────

    def get_current_index(self) -> int:
        for i, (name, addr) in enumerate(self.programs):
            if addr == self.current_program_addr:
                return i
        return 0

    def next_program(self):
        if not self.programs:
            return
        idx = (self.get_current_index() + 1) % len(self.programs)
        name, addr = self.programs[idx]
        if dpg.does_item_exist("program_combo"):
            dpg.set_value("program_combo", name)
        self.request_load_program(addr)

    def prev_program(self):
        if not self.programs:
            return
        idx = (self.get_current_index() - 1) % len(self.programs)
        name, addr = self.programs[idx]
        if dpg.does_item_exist("program_combo"):
            dpg.set_value("program_combo", name)
        self.request_load_program(addr)


# =============================================================================
# Callbacks
# =============================================================================

def on_program_select(sender, app_data, user_data):
    editor = user_data
    selected = dpg.get_value(sender)
    for name, addr in editor.programs:
        if name == selected:
            editor.request_load_program(addr)
            break


def on_prev_program(sender, app_data, user_data):
    if dpg.is_key_down(dpg.mvKey_LShift) or dpg.is_key_down(dpg.mvKey_RShift):
        user_data.prev_program()


def on_next_program(sender, app_data, user_data):
    if dpg.is_key_down(dpg.mvKey_LShift) or dpg.is_key_down(dpg.mvKey_RShift):
        user_data.next_program()


def on_save_layout(sender, app_data, user_data):
    if dpg.is_key_down(dpg.mvKey_LControl) or dpg.is_key_down(dpg.mvKey_RControl):
        editor = user_data
        if editor.node_graph:
            editor.node_graph.save_layout()
            prog_name = editor.current_program.name if editor.current_program else "?"
            editor.set_status(f"Layout saved for {prog_name}")


def on_disasm_click(sender, app_data, user_data):
    editor = user_data
    clicked_item = sender
    pc = editor._item_to_pc.get(clicked_item)
    if pc is None:
        return
    is_selected = dpg.get_value(clicked_item)
    if is_selected:
        for p, item_id in editor.disasm_items.items():
            if p != pc:
                dpg.set_value(item_id, False)
        editor._selected_pc = pc
    else:
        editor._selected_pc = None


def check_disasm_hover(editor: SoundEditor):
    """Per-frame check: highlight nodes for hovered/selected disasm line."""
    if not editor.disasm_items or not editor.node_graph:
        return
    hovered_pc = None
    for pc, item_id in editor.disasm_items.items():
        if dpg.does_item_exist(item_id) and dpg.is_item_hovered(item_id):
            hovered_pc = pc
            break
    target_pc = hovered_pc if hovered_pc is not None else editor._selected_pc
    if target_pc != editor._last_hover_pc:
        editor.node_graph.clear_highlight()
        if target_pc is not None:
            editor.node_graph.highlight_pc(target_pc)
        editor._last_hover_pc = target_pc


def on_run(sender, app_data, user_data):
    editor = user_data
    if editor._run_mode == "control":
        editor.run_control()
    else:
        editor.run_debug()


def on_play(sender, app_data, user_data):
    user_data.play_audio()


def on_mode_change(sender, app_data, user_data):
    editor = user_data
    editor._run_mode = app_data.lower()
    is_debug = (editor._run_mode == "debug")
    dpg.configure_item("debug_frames_group", show=is_debug)
    dpg.configure_item("ctrl_duration_group", show=not is_debug)
    if is_debug:
        dpg.configure_item("plot_ctrl", label="Control (Env/LFO)")
        dpg.configure_item("plot_output", label="WACC / Output")
        for ax in ("plot_ctrl_x", "plot_dram_x", "plot_output_x"):
            if dpg.does_item_exist(ax):
                dpg.configure_item(ax, label="Frame")
    else:
        dpg.configure_item("plot_ctrl", label="Control (Env/LFO)")
        dpg.configure_item("plot_output", label="WACC / Output")
        for ax in ("plot_ctrl_x", "plot_dram_x", "plot_output_x"):
            if dpg.does_item_exist(ax):
                dpg.configure_item(ax, label="Tick (90Hz)")


def on_tab_change(sender, app_data, user_data):
    """Callback when center tab changes — rebuild algo view if program was modified."""
    editor = user_data
    # app_data is the tab item id that was activated
    if app_data == dpg.get_alias_id("algo_tab"):
        if editor.modified and editor.current_program:
            prog = editor.current_program
            if prog.aram_words and len(prog.aram_words) >= 32:
                editor.node_graph.rebuild(prog.aram_words[:32], prog.dram_handlers)
            editor._rebuild_disasm()


def on_confirm_discard(sender, app_data, user_data):
    user_data.confirm_discard()


def on_cancel_discard(sender, app_data, user_data):
    user_data.cancel_discard()


def on_send_to_device(sender, app_data, user_data):
    editor = user_data
    editor.set_status("Sending...")
    success, message = editor.send_to_device()
    editor.set_status(message)


def on_play_note(sender, app_data, user_data):
    editor = user_data
    editor.set_status("Playing note...")
    success, message = editor.test_note()
    editor.set_status(message)


def on_select_midi_port(sender, app_data, user_data):
    editor = user_data
    editor.midi_port = app_data
    editor.set_status(f"MIDI port: {app_data}")


def on_f1_pressed(sender, app_data, user_data):
    """F1 shortcut: send program and play test note."""
    editor = user_data
    editor.set_status("Sending...")
    success, message = editor.send_to_device()
    if success:
        editor.set_status("Playing note...")
        success, message = editor.test_note()
    editor.set_status(message)


def on_layout_select(sender, app_data, user_data):
    editor = user_data
    selected_label = dpg.get_value(sender)
    for label, key in LAYOUT_ENGINES:
        if label == selected_label:
            editor.node_graph.layout_engine = key
            editor.node_graph.relayout()
            break


def link_callback(sender, app_data):
    dpg.add_node_link(app_data[0], app_data[1], parent=sender)


def delink_callback(sender, app_data):
    dpg.delete_item(app_data)


# =============================================================================
# Layout enforcement
# =============================================================================

_layout_state = {
    'bottom_h': 0,   # initialized from scaled(165) in create_ui
    'prev_vh': 0,
}


def enforce_layout():
    """Per-frame layout enforcement: keep pane sizes stable on window resize."""
    vw = dpg.get_viewport_client_width()
    vh = dpg.get_viewport_client_height()
    if vw < 100 or vh < 100:
        return

    # Debug pane: fixed width
    debug_w = scaled(160)
    if dpg.does_item_exist("debug_pane"):
        dpg.set_item_width("debug_pane", debug_w)

    # Plot panes: equal thirds of viewport width
    plot_w = max(100, (vw - 30) // 3)
    for tag in ("plot_cw_ctrl", "plot_cw_dram", "plot_cw_output"):
        if dpg.does_item_exist(tag):
            dpg.set_item_width(tag, plot_w)

    # Top/bottom split
    if dpg.does_item_exist("top_section"):
        if _layout_state['prev_vh'] == 0:
            desired_top = vh - _layout_state['bottom_h']
            if desired_top > 100:
                dpg.set_item_height("top_section", desired_top)
            _layout_state['prev_vh'] = vh
        elif vh != _layout_state['prev_vh']:
            desired_top = vh - _layout_state['bottom_h']
            if desired_top > 100:
                dpg.set_item_height("top_section", desired_top)
            _layout_state['prev_vh'] = vh
        else:
            top_h = dpg.get_item_height("top_section") or 0
            _layout_state['bottom_h'] = vh - top_h


# =============================================================================
# UI Creation
# =============================================================================

def create_ui(editor: SoundEditor, layout: str = 'graphviz'):
    dpg.create_context()

    _layout_state['bottom_h'] = scaled(165)

    # Font loading (regular + bold)
    font_size = int(BASE_FONT_SIZE * SCALE)
    default_font = None
    bold_font = None
    for regular_path, bold_path in FONT_PAIRS:
        if os.path.exists(regular_path):
            with dpg.font_registry():
                default_font = dpg.add_font(regular_path, font_size)
                if os.path.exists(bold_path):
                    bold_font = dpg.add_font(bold_path, font_size)
            dpg.bind_font(default_font)
            break
    if default_font is None and SCALE != 1.0:
        dpg.set_global_font_scale(SCALE)

    # Breeze Dark theme
    with dpg.theme() as global_theme:
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg, (30, 34, 41))
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg, (30, 34, 41))
            dpg.add_theme_color(dpg.mvThemeCol_PopupBg, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_Text, (200, 204, 208))
            dpg.add_theme_color(dpg.mvThemeCol_TextDisabled, (108, 112, 118))
            dpg.add_theme_color(dpg.mvThemeCol_Border, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_BorderShadow, (0, 0, 0, 0))
            dpg.add_theme_color(dpg.mvThemeCol_TitleBg, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TitleBgActive, (45, 49, 57))
            dpg.add_theme_color(dpg.mvThemeCol_TitleBgCollapsed, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_MenuBarBg, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBg, (42, 46, 54))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered, (50, 55, 65))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_Button, (50, 55, 65))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (32, 131, 123))
            dpg.add_theme_color(dpg.mvThemeCol_Header, (42, 46, 54))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, (50, 55, 65))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_Tab, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TabHovered, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_TabActive, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_TabUnfocused, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TabUnfocusedActive, (45, 49, 57))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarBg, (30, 34, 41))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrab, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabHovered, (80, 85, 95))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabActive, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_CheckMark, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrab, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrabActive, (32, 131, 123))
            dpg.add_theme_color(dpg.mvThemeCol_Separator, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_TextSelectedBg, (42, 161, 152, 90))
            dpg.add_theme_color(dpg.mvThemeCol_ResizeGrip, (42, 161, 152, 40))
            dpg.add_theme_color(dpg.mvThemeCol_ResizeGripHovered, (42, 161, 152, 170))
            dpg.add_theme_color(dpg.mvThemeCol_ResizeGripActive, (42, 161, 152, 220))
            dpg.add_theme_color(dpg.mvThemeCol_TableHeaderBg, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderStrong, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderLight, (45, 49, 57))
            dpg.add_theme_color(dpg.mvThemeCol_TableRowBgAlt, (35, 39, 46))
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, 4)
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 3)
            # Node editor grid
            cat = dpg.mvThemeCat_Nodes
            dpg.add_theme_color(dpg.mvNodeCol_GridBackground, (25, 28, 34, 255),
                                category=cat)
            dpg.add_theme_color(dpg.mvNodeCol_GridLine, (45, 48, 56, 80),
                                category=cat)
            dpg.add_theme_style(dpg.mvNodeStyleVar_GridSpacing, 24, category=cat)
    dpg.bind_theme(global_theme)

    # ── Main window ───────────────────────────────────────────────────
    with dpg.window(label="SAM8905 Sound Editor", tag="main_window"):

        # Menu bar
        with dpg.menu_bar():
            with dpg.menu(label="File"):
                dpg.add_menu_item(label="Open ROM...")
                dpg.add_separator()
                dpg.add_menu_item(label="Exit",
                                  callback=lambda: dpg.stop_dearpygui())

            with dpg.menu(label="Test"):
                dpg.add_menu_item(label="Send to Device",
                                  callback=on_send_to_device, user_data=editor)
                dpg.add_menu_item(label="Play Note",
                                  callback=on_play_note, user_data=editor)
                dpg.add_separator()
                with dpg.menu(label="MIDI Port"):
                    if MIDI_AVAILABLE:
                        ports = list_midi_ports()
                        if ports:
                            for port in ports:
                                dpg.add_menu_item(
                                    label=port,
                                    callback=on_select_midi_port,
                                    user_data=editor,
                                    check=True,
                                    default_value=(port == editor.midi_port)
                                )
                        else:
                            dpg.add_menu_item(label="(No ports available)",
                                              enabled=False)
                    else:
                        dpg.add_menu_item(label="(MIDI not installed)",
                                          enabled=False)

        # Program selector + layout switcher + info
        with dpg.group(horizontal=True):
            dpg.add_text("Program:")
            program_names = [name for name, addr in editor.programs]
            dpg.add_combo(
                tag="program_combo",
                items=program_names,
                default_value=program_names[0] if program_names else "",
                callback=on_program_select,
                user_data=editor,
                width=scaled(250)
            )
            dpg.add_spacer(width=scaled(15))
            dpg.add_text("Layout:")
            layout_labels = [label for label, _key in LAYOUT_ENGINES]
            initial_label = next(
                (label for label, key in LAYOUT_ENGINES if key == layout),
                layout_labels[0]
            )
            dpg.add_combo(
                tag="layout_combo",
                items=layout_labels,
                default_value=initial_label,
                callback=on_layout_select,
                user_data=editor,
                width=scaled(100)
            )
            dpg.add_text("", tag="algo_info_text")

        dpg.add_separator()

        # ── Top section: disasm | center tabs | debug ─────────────────
        with dpg.child_window(height=-scaled(165), border=False,
                              resizable_y=True, tag="top_section"):
            with dpg.group(horizontal=True):

                # Left: disassembly pane
                with dpg.child_window(width=scaled(180), tag="disasm_pane",
                                      border=True, resizable_x=True):
                    pass  # Populated by _rebuild_disasm()

                # Center: tabbed pane (Algorithm + Program)
                with dpg.child_window(width=-scaled(165), border=False):
                    with dpg.tab_bar(tag="center_tabs",
                                     callback=on_tab_change,
                                     user_data=editor):

                        # Tab 1: Algorithm (node graph)
                        with dpg.tab(label="Algorithm", tag="algo_tab"):
                            with dpg.node_editor(
                                tag="algo_editor",
                                callback=link_callback,
                                delink_callback=delink_callback,
                                minimap=True,
                                minimap_location=dpg.mvNodeMiniMap_Location_BottomRight
                            ):
                                pass  # Populated by AlgoNodeGraph.rebuild()

                        # Tab 2: Program (handlers + modulators)
                        with dpg.tab(label="Program", tag="program_tab"):
                            with dpg.child_window(tag="program_content",
                                                   border=False, height=-1):
                                with dpg.table(header_row=False, resizable=True,
                                               policy=dpg.mvTable_SizingStretchProp):
                                    dpg.add_table_column(init_width_or_weight=1.0)
                                    dpg.add_table_column(init_width_or_weight=0.8)
                                    with dpg.table_row():
                                        # Left: handlers
                                        with dpg.child_window(height=-1, border=True):
                                            dpg.add_text("DRAM Handlers",
                                                         color=(150, 200, 255))
                                            dpg.add_separator()
                                            with dpg.group(tag="handlers_container"):
                                                pass
                                        # Right: modulators + envelopes
                                        with dpg.child_window(height=-1, border=True):
                                            with dpg.group(tag="modulators_container"):
                                                pass

                # Right: debug pane
                with dpg.child_window(width=scaled(160), tag="debug_pane",
                                      border=True):
                    dpg.add_radio_button(
                        tag="run_mode", items=["Debug", "Control"],
                        default_value="Debug", callback=on_mode_change,
                        user_data=editor, horizontal=True)
                    dpg.add_separator()
                    with dpg.group(horizontal=True, tag="debug_frames_group"):
                        dpg.add_text("Frames:")
                        dpg.add_input_int(tag="debug_frames", default_value=1000,
                                          width=scaled(50), min_value=1,
                                          max_value=44000, min_clamped=True,
                                          max_clamped=True)
                    with dpg.group(horizontal=True, tag="ctrl_duration_group",
                                   show=False):
                        dpg.add_text("Dur(s):")
                        dpg.add_input_float(tag="ctrl_duration", default_value=0.1,
                                            width=scaled(50), min_value=0.1,
                                            max_value=10.0, min_clamped=True,
                                            max_clamped=True, format="%.1f")
                    with dpg.group(horizontal=True):
                        dpg.add_text("Note:")
                        dpg.add_input_int(tag="debug_note", default_value=60,
                                          width=scaled(40), min_value=0,
                                          max_value=127, min_clamped=True,
                                          max_clamped=True)
                        dpg.add_text("Vel:")
                        dpg.add_input_int(tag="debug_velocity", default_value=100,
                                          width=scaled(40), min_value=1,
                                          max_value=127, min_clamped=True,
                                          max_clamped=True)
                    with dpg.group(horizontal=True):
                        dpg.add_button(label="Run", callback=on_run,
                                       user_data=editor, width=scaled(60))
                        dpg.add_button(label="Play", callback=on_play,
                                       user_data=editor, width=scaled(60))
                        dpg.add_checkbox(label="All D-RAM",
                                         tag="show_all_dram",
                                         default_value=False)
                    dpg.add_separator()
                    dpg.add_input_text(tag="debug_log", multiline=True,
                                       readonly=True, width=-1, height=-1)

        # ── Bottom section: plots ─────────────────────────────────────
        # Left: Control (Env/LFO)  Center: DRAM  Right: WACC/Output
        with dpg.child_window(border=False):
            with dpg.group(horizontal=True):
                with dpg.child_window(tag="plot_cw_ctrl", border=False):
                    with dpg.plot(label="Control (Env/LFO)", tag="plot_ctrl",
                                  height=-1, width=-1):
                        dpg.add_plot_legend(location=dpg.mvPlot_Location_SouthEast)
                        dpg.add_plot_axis(dpg.mvXAxis, label="Frame",
                                          tag="plot_ctrl_x")
                        dpg.add_plot_axis(dpg.mvYAxis, label="Value",
                                          tag="plot_ctrl_y")
                with dpg.child_window(tag="plot_cw_dram", border=False):
                    with dpg.plot(label="DRAM Values", tag="plot_dram",
                                  height=-1, width=-1):
                        dpg.add_plot_legend(location=dpg.mvPlot_Location_SouthEast)
                        dpg.add_plot_axis(dpg.mvXAxis, label="Frame",
                                          tag="plot_dram_x")
                        dpg.add_plot_axis(dpg.mvYAxis, label="Value",
                                          tag="plot_dram_y")
                with dpg.child_window(tag="plot_cw_output", border=False):
                    with dpg.plot(label="WACC / Output", tag="plot_output",
                                  height=-1, width=-1):
                        dpg.add_plot_legend(location=dpg.mvPlot_Location_SouthEast)
                        dpg.add_plot_axis(dpg.mvXAxis, label="Frame",
                                          tag="plot_output_x")
                        dpg.add_plot_axis(dpg.mvYAxis, label="Value",
                                          tag="plot_output_y")

        # Status bar
        with dpg.group(horizontal=True):
            dpg.add_text("Status: Ready", tag="status_text")
            dpg.add_text(f"  |  ROM: {os.path.basename(editor.rom_path)}")
            midi_status = f"MIDI: {editor.midi_port}" if editor.midi_port else "MIDI: None"
            dpg.add_text(f"  |  {midi_status}")

    # Confirmation dialog for unsaved changes
    with dpg.window(label="Unsaved Changes", tag="confirm_dialog",
                    modal=True, show=False, no_resize=True,
                    width=scaled(200), height=scaled(80)):
        dpg.add_text("Discard unsaved changes?")
        dpg.add_spacer(height=scaled(10))
        with dpg.group(horizontal=True):
            dpg.add_button(label="Discard", width=scaled(70),
                           callback=on_confirm_discard, user_data=editor)
            dpg.add_button(label="Cancel", width=scaled(70),
                           callback=on_cancel_discard, user_data=editor)

    # Create the node graph manager
    editor.node_graph = AlgoNodeGraph("algo_editor", scale=SCALE, layout=layout,
                                      default_font=default_font, bold_font=bold_font)

    # Keyboard shortcuts
    with dpg.handler_registry():
        dpg.add_key_press_handler(dpg.mvKey_Up, callback=on_prev_program,
                                  user_data=editor)
        dpg.add_key_press_handler(dpg.mvKey_Down, callback=on_next_program,
                                  user_data=editor)
        dpg.add_key_press_handler(dpg.mvKey_S, callback=on_save_layout,
                                  user_data=editor)
        dpg.add_key_press_handler(dpg.mvKey_F1, callback=on_f1_pressed,
                                  user_data=editor)

    dpg.create_viewport(title="SAM8905 Sound Editor",
                        width=scaled(900), height=scaled(700))
    dpg.setup_dearpygui()
    dpg.set_primary_window("main_window", True)

    # Load first program
    if editor.programs:
        editor.load_program(editor.programs[0][1])


# =============================================================================
# Build compiled test program
# =============================================================================

def build_sinus_program() -> CompiledProgram:
    """Build the simple SINUS oscillator program."""
    sinus_asm = """
    ; Sinus oscillator
    PHI=1       ; Phase accumulator at D[1]
    DPHI=0      ; Pitch delta at D[0]
    MIX=6       ; Mix bits at D[6]
    AMP=5       ; Amplitude at D[5]

    RM      PHI,    <WA,WPHI,WSP>    ; Load phase, enable internal sine
    RM      DPHI,   <WB>              ; Load pitch delta
    RM      MIX,    <WXY,WSP>         ; Set mix from D[6]
    RM      AMP,    <WXY>             ; Set amplitude from D[5]
    RADD    PHI,    <WM>              ; Update phase accumulator
    RSP                               ; Pipeline delay
    RSP             ,<WACC>           ; Accumulate to output
    FIN
    """
    return CompiledProgram(
        name="SINUS",
        flags=0x01,
        aram_asm=sinus_asm,
        modulators=[Modulator(lsign=True)],
        envelopes=[Envelope.organ()],
        dram_handlers=[
            PitchHandler(slot=0, note_offset=0xF4),
            SlotNopHandler(slot=1),
            SlotNopHandler(slot=2),
            SlotNopHandler(slot=3),
            SlotNopHandler(slot=4),
            AmplitudeHandler(slot=5, output_sel=True, copy_level=True,
                           amplitude=0x7F, mod_type=True),
            XferHandler(slot=6, mix_enable=True, mix_l=7, mix_r=7),
            OutputHandler(flags=0x80),
        ]
    )


# =============================================================================
# Main
# =============================================================================

def main():
    global SCALE, DEV_MODE
    rom_path = DEFAULT_ROM
    compile_sinus = False
    layout_engine = 'graphviz'

    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--rom" and i + 1 < len(args):
            rom_path = args[i + 1]
            i += 2
        elif args[i] == "--scale" and i + 1 < len(args):
            SCALE = float(args[i + 1])
            i += 2
        elif args[i] == "--layout" and i + 1 < len(args):
            layout_engine = args[i + 1]
            i += 2
        elif args[i] == "--compile":
            compile_sinus = True
            i += 1
        elif args[i] == "--dev":
            DEV_MODE = True
            i += 1
        else:
            i += 1

    editor = SoundEditor(rom_path)

    if compile_sinus:
        sinus = build_sinus_program()
        editor.add_compiled_program(sinus)

    create_ui(editor, layout=layout_engine)

    # If --compile, select the compiled program on startup
    if compile_sinus and editor.programs:
        for name, addr in editor.programs:
            if "Compiled" in name:
                if dpg.does_item_exist("program_combo"):
                    dpg.set_value("program_combo", name)
                editor.load_program(addr)
                break

    dpg.set_viewport_vsync(True)
    dpg.show_viewport()

    while dpg.is_dearpygui_running():
        check_disasm_hover(editor)
        enforce_layout()
        dpg.render_dearpygui_frame()

    dpg.destroy_context()


if __name__ == "__main__":
    main()
