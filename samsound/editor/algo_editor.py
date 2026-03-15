#!/usr/bin/env python3
"""
SAM8905 Algorithm Visual Editor

Visualizes SAM8905 microcode algorithms as node graphs showing
D-RAM sources, instruction dataflow, and output destinations.

Usage:
    python3 algo_editor.py [--rom ROM_PATH] [--scale SCALE]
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

# Sentinel base for compiled programs (negative addresses)
_COMPILED_SENTINEL = -1

# Default ROM path
DEFAULT_ROM = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"

# UI Scale factor
SCALE = 2.0

# Base font size in pixels
BASE_FONT_SIZE = 13

# Font search paths: (regular, bold) pairs – first match wins
FONT_PAIRS = [
    ("/usr/share/fonts/noto/NotoSans-Regular.ttf",
     "/usr/share/fonts/noto/NotoSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/DejaVuSans.ttf",
     "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/Hack-Regular.ttf",
     "/usr/share/fonts/TTF/Hack-Bold.ttf"),
]


def scaled(value: int) -> int:
    """Apply scale factor to a dimension."""
    return int(value * SCALE)


# =============================================================================
# Algorithm Editor
# =============================================================================

class AlgoEditor:
    def __init__(self, rom_path: str = DEFAULT_ROM):
        self.rom_path = rom_path
        self.rom_data: bytes = b''
        self.current_program = None
        self.current_program_addr = None
        self.programs: List[Tuple[str, int]] = []
        self.compiled_programs: Dict[int, CompiledProgram] = {}
        self.node_graph: Optional[AlgoNodeGraph] = None  # Created after UI
        self.disasm_items: Dict[int, int] = {}   # pc → selectable item id
        self._item_to_pc: Dict[int, int] = {}    # item id → pc
        self._last_hover_pc: Optional[int] = None
        self._selected_pc: Optional[int] = None
        self._debug_runner: Optional[AlgoDebugRunner] = None
        self._run_mode = "debug"  # "debug" or "control"
        self._last_series: Optional[Dict[str, Tuple[List[float], List[float]]]] = None
        self._play_proc = None  # subprocess for audio playback

        self._load_rom()
        self._scan_programs()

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

    def load_program(self, addr: int):
        """Load a program and rebuild the node graph."""
        self.current_program_addr = addr

        if addr in self.compiled_programs:
            self.current_program = self.compiled_programs[addr]
        else:
            self.current_program = parse_program(self.rom_data, addr)

        self._update_info()

        prog = self.current_program
        if prog.aram_words and len(prog.aram_words) >= 32:
            self.node_graph.rebuild(prog.aram_words[:32], prog.dram_handlers)
        else:
            self.node_graph.clear()
        self._rebuild_disasm()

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
        self._debug_runner = runner

        # Update text log
        show_all = bool(dpg.get_value("show_all_dram"))
        text = runner.format_init_dram(midi_note, velocity, show_all=show_all) + runner.format_log()
        if dpg.does_item_exist("debug_log"):
            dpg.set_value("debug_log", text)

        # Update plots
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
        """Populate DRAM, output, and WACC plots from extracted series."""
        # Clear old series from all 3 plot Y-axes
        for axis_tag in ("plot_dram_y", "plot_output_y", "plot_wacc_y"):
            if dpg.does_item_exist(axis_tag):
                dpg.delete_item(axis_tag, children_only=True)

        for name, (xs, ys) in series.items():
            if name == "_tick_markers":
                # Red vertical lines at tick positions on DRAM plot
                item = dpg.add_inf_line_series(xs, label="ticks",
                                               parent="plot_dram_y")
                # Apply red theme
                with dpg.theme() as t:
                    with dpg.theme_component(dpg.mvInfLineSeries):
                        dpg.add_theme_color(dpg.mvPlotCol_Line,
                                            (180, 40, 40, 80),
                                            category=dpg.mvThemeCat_Plots)
                dpg.bind_item_theme(item, t)
                continue
            if name.startswith("D["):
                axis = "plot_dram_y"
            elif name.startswith("Output"):
                axis = "plot_output_y"
            elif name.startswith("WACC"):
                # WACC-scale output overlay on contributions plot
                axis = "plot_wacc_y"
            elif name.startswith("Env[") or name.startswith("LFO["):
                axis = "plot_wacc_y"
            else:
                # ACC L/R series (debug mode)
                axis = "plot_wacc_y"
            dpg.add_line_series(xs, ys, label=name, parent=axis)

        # If a PC is selected and we have debug data, overlay register series
        if self._selected_pc is not None and self._debug_runner:
            self._add_register_series(self._selected_pc)

        # Auto-fit all axes
        for axis in ("plot_dram_x", "plot_dram_y",
                      "plot_output_x", "plot_output_y",
                      "plot_wacc_x", "plot_wacc_y"):
            if dpg.does_item_exist(axis):
                dpg.fit_axis_data(axis)

    def _add_register_series(self, pc: int):
        """Add register waveform series for a given PC to the WACC plot."""
        if not self._debug_runner:
            return
        reg_series = self._debug_runner.extract_register_series(pc)
        for name, (xs, ys) in reg_series.items():
            dpg.add_line_series(xs, ys,
                                label=f"{name}@PC{pc:02d}",
                                parent="plot_wacc_y")

    def _update_register_plot(self, pc: int):
        """Re-plot the WACC plot with register series for selected PC."""
        if not self._last_series or self._run_mode != "debug":
            return

        # Clear and re-add WACC series
        if dpg.does_item_exist("plot_wacc_y"):
            dpg.delete_item("plot_wacc_y", children_only=True)

        # Re-add ACC series from last run
        for name, (xs, ys) in self._last_series.items():
            if name.startswith("ACC "):
                dpg.add_line_series(xs, ys, label=name, parent="plot_wacc_y")

        # Add register series for selected PC
        self._add_register_series(pc)

        for axis in ("plot_wacc_x", "plot_wacc_y"):
            if dpg.does_item_exist(axis):
                dpg.fit_axis_data(axis)

    def play_audio(self):
        """Play the last generated output as normalized 16-bit stereo WAV."""
        if not self._last_series:
            return
        out_l = self._last_series.get("Output L")
        out_r = self._last_series.get("Output R")
        if not out_l or not out_r:
            return

        samples_l = out_l[1]
        samples_r = out_r[1]
        n = min(len(samples_l), len(samples_r))
        if n == 0:
            return

        # Kill any previous playback
        if self._play_proc and self._play_proc.poll() is None:
            self._play_proc.terminate()

        # Find peak for normalization
        peak = max(
            max(abs(v) for v in samples_l),
            max(abs(v) for v in samples_r),
        )
        if peak == 0:
            return

        scale = 32000.0 / peak  # leave a little headroom below 32767

        # Build interleaved 16-bit PCM
        pcm = bytearray(n * 4)  # 2 channels * 2 bytes
        for i in range(n):
            l = max(-32768, min(32767, int(samples_l[i] * scale)))
            r = max(-32768, min(32767, int(samples_r[i] * scale)))
            struct.pack_into('<hh', pcm, i * 4, l, r)

        # Write temp WAV and play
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

    def _update_info(self):
        """Update the info text with algorithm classification."""
        if self.current_program is None:
            return
        prog = self.current_program
        info = f"  A-RAM: 0x{prog.aram_ptr:04X}" if prog.aram_ptr else "  A-RAM: None"
        info += f"  Slots: {prog.flags & 0x0F}"

        # Classify algorithm
        if prog.aram_words and len(prog.aram_words) >= 32:
            cat, n_osc, n_wf, topology, _ = classify_algorithm(prog.aram_words[:32])
            info += f"  [{cat}] {n_osc} osc, {n_wf} wf"
            if topology:
                info += f"  ({' | '.join(topology)})"

        if dpg.does_item_exist("algo_info_text"):
            dpg.set_value("algo_info_text", info)

        title = f"SAM8905 Algorithm Editor - {prog.name}"
        dpg.set_viewport_title(title)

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
        self.load_program(addr)

    def prev_program(self):
        if not self.programs:
            return
        idx = (self.get_current_index() - 1) % len(self.programs)
        name, addr = self.programs[idx]
        if dpg.does_item_exist("program_combo"):
            dpg.set_value("program_combo", name)
        self.load_program(addr)


# =============================================================================
# Callbacks
# =============================================================================

def on_program_select(sender, app_data, user_data):
    editor = user_data
    selected = dpg.get_value(sender)
    for name, addr in editor.programs:
        if name == selected:
            editor.load_program(addr)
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
            print(f"Layout saved for {prog_name}")


def on_disasm_click(sender, app_data, user_data):
    """Handle click on a disassembly line selectable."""
    editor = user_data
    clicked_item = sender
    pc = editor._item_to_pc.get(clicked_item)
    if pc is None:
        return

    is_selected = dpg.get_value(clicked_item)
    if is_selected:
        # Deselect all others
        for p, item_id in editor.disasm_items.items():
            if p != pc:
                dpg.set_value(item_id, False)
        editor._selected_pc = pc
        # Update register plot if debug data available
        if editor._debug_runner and editor._run_mode == "debug":
            editor._update_register_plot(pc)
    else:
        editor._selected_pc = None
        # Restore WACC plot without register overlay
        if editor._last_series and editor._run_mode == "debug":
            if dpg.does_item_exist("plot_wacc_y"):
                dpg.delete_item("plot_wacc_y", children_only=True)
            for name, (xs, ys) in editor._last_series.items():
                if name.startswith("ACC "):
                    dpg.add_line_series(xs, ys, label=name, parent="plot_wacc_y")
            if dpg.does_item_exist("plot_wacc_y"):
                dpg.fit_axis_data("plot_wacc_y")


def check_disasm_hover(editor: AlgoEditor):
    """Per-frame check: highlight nodes for hovered/selected disasm line."""
    if not editor.disasm_items or not editor.node_graph:
        return

    hovered_pc = None
    for pc, item_id in editor.disasm_items.items():
        if dpg.does_item_exist(item_id) and dpg.is_item_hovered(item_id):
            hovered_pc = pc
            break

    # Hover overrides selection; selection persists when not hovering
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


def on_export_vcd(sender, app_data, user_data):
    editor = user_data
    if not editor._debug_runner:
        return
    path = "/tmp/sam8905_debug.vcd"
    editor._debug_runner.export_vcd(path)
    if dpg.does_item_exist("debug_log"):
        current = dpg.get_value("debug_log") or ""
        dpg.set_value("debug_log", f"VCD exported: {path}\n\n{current}")


def check_node_right_click(editor: AlgoEditor):
    """Detect right-click on instruction nodes to select PC."""
    if not dpg.is_mouse_button_clicked(dpg.mvMouseButton_Right):
        return
    if not editor.node_graph:
        return
    for key, node_id in editor.node_graph.node_ids.items():
        if key.startswith("inst_") and dpg.is_item_hovered(node_id):
            pc = int(key.split("_")[1])
            # Set selected PC (same as disasm click)
            editor._selected_pc = pc
            editor.node_graph.clear_highlight()
            editor.node_graph.highlight_pc(pc)
            editor._last_hover_pc = pc
            # Update disasm selection
            for p, item_id in editor.disasm_items.items():
                dpg.set_value(item_id, p == pc)
            # Update register plot
            if editor._debug_runner and editor._run_mode == "debug":
                editor._update_register_plot(pc)
            break


def on_mode_change(sender, app_data, user_data):
    editor = user_data
    editor._run_mode = app_data.lower()
    is_debug = (editor._run_mode == "debug")
    dpg.configure_item("debug_frames_group", show=is_debug)
    dpg.configure_item("ctrl_duration_group", show=not is_debug)
    # Relabel third plot and X-axes
    if is_debug:
        dpg.configure_item("plot_wacc", label="WACC Contributions")
        for ax in ("plot_dram_x", "plot_output_x", "plot_wacc_x"):
            if dpg.does_item_exist(ax):
                dpg.configure_item(ax, label="Frame")
    else:
        dpg.configure_item("plot_wacc", label="Envelope / LFO")
        for ax in ("plot_dram_x", "plot_output_x", "plot_wacc_x"):
            if dpg.does_item_exist(ax):
                dpg.configure_item(ax, label="Tick (90Hz)")


_layout_state = {
    'bottom_h': scaled(165),  # desired bottom pane height (updated by user drag)
    'prev_vh': 0,             # previous viewport height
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
    for tag in ("plot_cw_dram", "plot_cw_wacc", "plot_cw_output"):
        if dpg.does_item_exist(tag):
            dpg.set_item_width(tag, plot_w)

    # Top/bottom split: keep bottom pane at constant height on window resize,
    # but allow user dragging to change it
    if dpg.does_item_exist("top_section"):
        if _layout_state['prev_vh'] == 0:
            # First frame: force correct split from our default bottom_h
            desired_top = vh - _layout_state['bottom_h']
            if desired_top > 100:
                dpg.set_item_height("top_section", desired_top)
            _layout_state['prev_vh'] = vh
        elif vh != _layout_state['prev_vh']:
            # Viewport resized: keep bottom_h constant, adjust top
            desired_top = vh - _layout_state['bottom_h']
            if desired_top > 100:
                dpg.set_item_height("top_section", desired_top)
            _layout_state['prev_vh'] = vh
        else:
            # Viewport same size: user may have dragged the divider
            top_h = dpg.get_item_height("top_section") or 0
            _layout_state['bottom_h'] = vh - top_h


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
# UI Creation
# =============================================================================

def create_ui(editor: AlgoEditor, layout: str = 'graphviz'):
    dpg.create_context()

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
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarBg, (30, 34, 41))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrab, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabHovered, (80, 85, 95))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabActive, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_CheckMark, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrab, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrabActive, (32, 131, 123))
            dpg.add_theme_color(dpg.mvThemeCol_Separator, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_TableHeaderBg, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderStrong, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderLight, (45, 49, 57))
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, 4)
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 3)
            # Node editor grid: darker background, subtle grid lines
            cat = dpg.mvThemeCat_Nodes
            dpg.add_theme_color(dpg.mvNodeCol_GridBackground, (25, 28, 34, 255),
                                category=cat)
            dpg.add_theme_color(dpg.mvNodeCol_GridLine, (45, 48, 56, 80),
                                category=cat)
            dpg.add_theme_style(dpg.mvNodeStyleVar_GridSpacing, 24, category=cat)
    dpg.bind_theme(global_theme)

    # Create main window
    with dpg.window(label="SAM8905 Algorithm Editor", tag="main_window"):
        with dpg.menu_bar():
            with dpg.menu(label="File"):
                dpg.add_menu_item(label="Open ROM...")
                dpg.add_separator()
                dpg.add_menu_item(label="Exit",
                                  callback=lambda: dpg.stop_dearpygui())

        # Program selector and layout switcher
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

        # Top section: disasm (left) + node editor (center) + debug log (right)
        # Negative height reserves initial space for bottom; resizable_y allows drag;
        # enforce_layout() keeps bottom height constant on window resize.
        with dpg.child_window(height=-scaled(165), border=False,
                              resizable_y=True, tag="top_section"):
            with dpg.group(horizontal=True):
                # resizable_x: drag right border to adjust disasm width
                with dpg.child_window(width=scaled(180), tag="disasm_pane",
                                      border=True, resizable_x=True):
                    pass  # Populated by _rebuild_disasm()

                # Center pane fills available space minus debug pane width
                with dpg.child_window(width=-scaled(165), border=False):
                    with dpg.node_editor(
                        tag="algo_editor",
                        callback=link_callback,
                        delink_callback=delink_callback,
                        minimap=True,
                        minimap_location=dpg.mvNodeMiniMap_Location_BottomRight
                    ):
                        pass  # Populated by AlgoNodeGraph.rebuild()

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
                                       user_data=editor, width=scaled(50))
                        dpg.add_button(label="Play", callback=on_play,
                                       user_data=editor, width=scaled(50))
                        dpg.add_button(label="VCD", callback=on_export_vcd,
                                       user_data=editor, width=scaled(40))
                        dpg.add_checkbox(label="All D-RAM",
                                         tag="show_all_dram",
                                         default_value=False)
                    dpg.add_separator()
                    dpg.add_input_text(tag="debug_log", multiline=True,
                                       readonly=True, width=-1, height=-1)

        # Bottom section: waveform plots (DRAM | WACC | Output L/R)
        # Widths enforced proportionally by enforce_layout() in render loop
        with dpg.child_window(border=False):
            with dpg.group(horizontal=True):
                with dpg.child_window(tag="plot_cw_dram", border=False):
                    with dpg.plot(label="DRAM Writes", tag="plot_dram",
                                  height=-1, width=-1):
                        dpg.add_plot_legend()
                        dpg.add_plot_axis(dpg.mvXAxis, label="Frame",
                                          tag="plot_dram_x")
                        dpg.add_plot_axis(dpg.mvYAxis, label="Value",
                                          tag="plot_dram_y")
                with dpg.child_window(tag="plot_cw_wacc", border=False):
                    with dpg.plot(label="WACC Contributions", tag="plot_wacc",
                                  height=-1, width=-1):
                        dpg.add_plot_legend()
                        dpg.add_plot_axis(dpg.mvXAxis, label="Frame",
                                          tag="plot_wacc_x")
                        dpg.add_plot_axis(dpg.mvYAxis, label="Value",
                                          tag="plot_wacc_y")
                with dpg.child_window(tag="plot_cw_output", border=False):
                    with dpg.plot(label="Output L/R", tag="plot_output",
                                  height=-1, width=-1):
                        dpg.add_plot_legend()
                        dpg.add_plot_axis(dpg.mvXAxis, label="Frame",
                                          tag="plot_output_x")
                        dpg.add_plot_axis(dpg.mvYAxis, label="Sample",
                                          tag="plot_output_y")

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

    dpg.create_viewport(title="SAM8905 Algorithm Editor",
                        width=scaled(900), height=scaled(700))
    dpg.setup_dearpygui()
    dpg.set_primary_window("main_window", True)

    # Load first program
    if editor.programs:
        editor.load_program(editor.programs[0][1])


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


def main():
    global SCALE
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
        else:
            i += 1

    editor = AlgoEditor(rom_path)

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
        check_node_right_click(editor)
        enforce_layout()
        dpg.render_dearpygui_frame()
    dpg.destroy_context()


if __name__ == "__main__":
    main()
