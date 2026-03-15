#!/usr/bin/env python3
"""
SAM8905 Program Editor

A graphical editor for SAM8905 sound programs using DearPyGui.

Usage:
    python3 program_editor.py [--rom ROM_PATH] [--scale SCALE]
"""

import sys
import os

# Add parent directory to path for imports

import dearpygui.dearpygui as dpg
from ..program.parser import parse_program, get_word_be
from .soundbank_builder import build_soundbank
from .midi_sender import (
    MIDI_AVAILABLE, list_midi_ports, find_default_port,
    send_soundbank, play_test_note, send_program_change
)
from .widgets import (
    create_handler_widget, ModulatorTableWidget, EnvelopeTableWidget
)
from .widgets.handlers import HandlerWidgetConfig

# Default ROM path
DEFAULT_ROM = "/home/jeff/bastel/roms/hohner/ms4/ms4_05_r1_0.bin"

# UI Scale factor (set via --scale argument, applies to fonts AND widget sizes)
SCALE = 2.0

# Base font size in pixels (ProggyClean default is 13px)
BASE_FONT_SIZE = 13

# Font search paths (first match wins)
FONT_PATHS = [
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/Hack-Regular.ttf",
]

# Dev mode - shows raw binary data for debugging
DEV_MODE = False


def scaled(value: int) -> int:
    """Apply scale factor to a dimension."""
    return int(value * SCALE)


class ProgramEditor:
    def __init__(self, rom_path: str = DEFAULT_ROM):
        self.rom_path = rom_path
        self.rom_data = None
        self.current_program = None
        self.current_program_addr = None
        self.programs = []  # List of (name, address) tuples
        self.midi_port = find_default_port()  # Selected MIDI port
        self.last_soundbank = None  # Cached soundbank for current program
        self.modified = False  # Track if program has been edited
        self.pending_program_addr = None  # For confirmation dialog

        self._load_rom()
        self._scan_programs()

    def mark_modified(self):
        """Mark current program as modified."""
        if not self.modified:
            self.modified = True
            self._update_title()

    def clear_modified(self):
        """Clear modified state."""
        self.modified = False
        self._update_title()

    def _update_title(self):
        """Update viewport title with modified indicator."""
        title = "SAM8905 Program Editor"
        if self.current_program:
            title += f" - {self.current_program.name}"
        if self.modified:
            title += " *"
        if dpg.does_item_exist("main_window"):
            dpg.set_viewport_title(title)

    def _load_rom(self):
        """Load ROM data from file."""
        with open(self.rom_path, 'rb') as f:
            self.rom_data = f.read()

    def _scan_programs(self):
        """Scan ROM for all programs."""
        self.programs = []
        tables = [
            (0x00C4, 46, "Simple"),
            # (0x0040, 66, "Multi"),
            # (0x0140, 119, "Sub"),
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
                    except:
                        pass

        # Sort by name
        self.programs.sort(key=lambda x: x[0].lower())

    def load_program(self, addr: int):
        """Load a program by address."""
        self.current_program_addr = addr
        self.current_program = parse_program(self.rom_data, addr)
        self.clear_modified()
        self._update_ui()
        self._update_title()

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
            # Update combo to reflect new selection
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
        # Restore combo to current program
        if dpg.does_item_exist("program_combo"):
            for name, addr in self.programs:
                if addr == self.current_program_addr:
                    dpg.set_value("program_combo", name)
                    break

    def get_current_index(self) -> int:
        """Get index of current program in list."""
        for i, (name, addr) in enumerate(self.programs):
            if addr == self.current_program_addr:
                return i
        return 0

    def select_program_by_index(self, index: int):
        """Select program by index, with confirmation if modified."""
        if not self.programs:
            return
        index = index % len(self.programs)
        name, addr = self.programs[index]
        # Update combo first (will be reverted if cancelled)
        if dpg.does_item_exist("program_combo"):
            dpg.set_value("program_combo", name)
        self.request_load_program(addr)

    def next_program(self):
        """Select next program in list."""
        self.select_program_by_index(self.get_current_index() + 1)

    def prev_program(self):
        """Select previous program in list."""
        self.select_program_by_index(self.get_current_index() - 1)

    def _update_ui(self):
        """Update all UI elements to reflect current program."""
        if self.current_program is None:
            return

        prog = self.current_program

        # Update header info
        dpg.set_value("prog_name", prog.name)
        dpg.set_value("prog_flags", f"0x{prog.flags:02X}")
        dpg.set_value("prog_slots", prog.flags & 0x0F)
        dpg.set_value("prog_aram", f"0x{prog.aram_ptr:04X}" if prog.aram_ptr else "None")

        # Clear and rebuild handler list
        if dpg.does_item_exist("handlers_container"):
            dpg.delete_item("handlers_container", children_only=True)

        for i, handler in enumerate(prog.dram_handlers):
            self._create_handler_ui(i, handler)

        # Update modulator/envelope tables
        if dpg.does_item_exist("modulators_container"):
            dpg.delete_item("modulators_container", children_only=True)

        self._create_modulators_table()

    def _create_handler_ui(self, index: int, handler):
        """Create UI elements for a single handler using widget classes."""
        handler_type = type(handler).__name__

        # Friendly names for handler types
        type_names = {
            "PitchHandler": "Pitch",
            "AmplitudeHandler": "Amplitude",
            "XferHandler": "XFer",
            "SlotNopHandler": "-",
            "OutputHandler": "Output",
            "XferWrapHandler": "XFer",
            "ConstHandler": "Const",
        }
        display_name = type_names.get(handler_type, handler_type)

        # Create on_change callback that marks modified
        def on_handler_change(field_name, value):
            self.mark_modified()

        with dpg.collapsing_header(
            label=f"Slot {index}: {display_name}",
            parent="handlers_container",
            default_open=(index < 3)
        ) as header:
            config = HandlerWidgetConfig(scale=SCALE, dev_mode=DEV_MODE)
            create_handler_widget(handler, header, on_handler_change, config)

    def _create_modulators_table(self):
        """Create modulator and envelope tables using widget classes."""
        prog = self.current_program
        if prog is None:
            return

        # Callback that marks modified
        def on_mod_change(mod_idx, field_name, value):
            self.mark_modified()

        def on_env_change(env_idx, seg_idx, field_name, value):
            self.mark_modified()

        from editor.widgets.modulators import ModulatorWidgetConfig

        config = ModulatorWidgetConfig(scale=SCALE)

        # Modulator table
        mod_widget = ModulatorTableWidget(
            prog.modulators, prog.envelopes,
            "modulators_container",
            on_change=on_mod_change,
            config=config
        )
        mod_widget.build()

        # Envelope section
        dpg.add_separator(parent="modulators_container")
        dpg.add_text("Envelopes", parent="modulators_container", color=(150, 200, 255))

        env_widget = EnvelopeTableWidget(
            prog.envelopes,
            "modulators_container",
            on_change=on_env_change,
            config=config
        )
        env_widget.build()

    def compile_dram_handlers(self) -> bytes:
        """Compile current program's DRAM handlers to binary stream."""
        from dram_stream_compiler import compile_dram_stream
        if self.current_program is None:
            return b''
        return compile_dram_stream(self.current_program.dram_handlers)

    def build_current_soundbank(self) -> bytes | None:
        """Build soundbank from current program."""
        if self.current_program_addr is None:
            return None

        self.last_soundbank = build_soundbank(
            self.rom_data, self.current_program_addr,
            program=self.current_program
        )
        return self.last_soundbank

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
        """Update status bar message."""
        if dpg.does_item_exist("status_text"):
            dpg.set_value("status_text", f"Status: {message}")


def on_program_select(sender, app_data, user_data):
    """Callback when a program is selected from the list."""
    editor = user_data
    selected = dpg.get_value(sender)
    for name, addr in editor.programs:
        if name == selected:
            editor.request_load_program(addr)
            break


def on_confirm_discard(sender, app_data, user_data):
    """Callback for Discard button in confirmation dialog."""
    editor = user_data
    editor.confirm_discard()


def on_cancel_discard(sender, app_data, user_data):
    """Callback for Cancel button in confirmation dialog."""
    editor = user_data
    editor.cancel_discard()


def on_send_to_device(sender, app_data, user_data):
    """Callback for Send to Device menu item."""
    editor = user_data
    editor.set_status("Sending...")
    success, message = editor.send_to_device()
    editor.set_status(message)


def on_play_note(sender, app_data, user_data):
    """Callback for Play Note menu item."""
    editor = user_data
    editor.set_status("Playing note...")
    success, message = editor.test_note()
    editor.set_status(message)


def on_select_midi_port(sender, app_data, user_data):
    """Callback when MIDI port is selected."""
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


def on_prev_program(sender, app_data, user_data):
    """Shift+Up: previous program."""
    if dpg.is_key_down(dpg.mvKey_LShift) or dpg.is_key_down(dpg.mvKey_RShift):
        editor = user_data
        editor.prev_program()


def on_next_program(sender, app_data, user_data):
    """Shift+Down: next program."""
    if dpg.is_key_down(dpg.mvKey_LShift) or dpg.is_key_down(dpg.mvKey_RShift):
        editor = user_data
        editor.next_program()


def create_ui(editor: ProgramEditor):
    """Create the main UI layout."""
    dpg.create_context()

    # Load a proper font at the scaled size instead of scaling the default bitmap font
    font_size = int(BASE_FONT_SIZE * SCALE)
    font_loaded = False
    for font_path in FONT_PATHS:
        if os.path.exists(font_path):
            with dpg.font_registry():
                default_font = dpg.add_font(font_path, font_size)
            dpg.bind_font(default_font)
            font_loaded = True
            break
    if not font_loaded and SCALE != 1.0:
        dpg.set_global_font_scale(SCALE)  # fallback to bitmap scaling

    # Breeze Dark color scheme
    with dpg.theme() as global_theme:
        with dpg.theme_component(dpg.mvAll):
            # Base colors (from KDE Breeze Dark)
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg, (30, 34, 41))           # #1e2229
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg, (30, 34, 41))
            dpg.add_theme_color(dpg.mvThemeCol_PopupBg, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_Text, (200, 204, 208))            # #c8ccd0
            dpg.add_theme_color(dpg.mvThemeCol_TextDisabled, (108, 112, 118))
            dpg.add_theme_color(dpg.mvThemeCol_Border, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_BorderShadow, (0, 0, 0, 0))
            # Title bar
            dpg.add_theme_color(dpg.mvThemeCol_TitleBg, (37, 41, 49))            # #252931
            dpg.add_theme_color(dpg.mvThemeCol_TitleBgActive, (45, 49, 57))      # #2d3139
            dpg.add_theme_color(dpg.mvThemeCol_TitleBgCollapsed, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_MenuBarBg, (37, 41, 49))
            # Frames (input fields, checkboxes)
            dpg.add_theme_color(dpg.mvThemeCol_FrameBg, (42, 46, 54))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered, (50, 55, 65))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive, (42, 161, 152))    # teal accent
            # Buttons
            dpg.add_theme_color(dpg.mvThemeCol_Button, (50, 55, 65))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (42, 161, 152))    # #2aa198
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (32, 131, 123))
            # Headers (collapsing headers, tree nodes)
            dpg.add_theme_color(dpg.mvThemeCol_Header, (42, 46, 54))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, (50, 55, 65))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, (42, 161, 152))
            # Tabs
            dpg.add_theme_color(dpg.mvThemeCol_Tab, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TabHovered, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_TabActive, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_TabUnfocused, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TabUnfocusedActive, (45, 49, 57))
            # Scrollbar
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarBg, (30, 34, 41))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrab, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabHovered, (80, 85, 95))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabActive, (42, 161, 152))
            # Widgets
            dpg.add_theme_color(dpg.mvThemeCol_CheckMark, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrab, (42, 161, 152))
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrabActive, (32, 131, 123))
            dpg.add_theme_color(dpg.mvThemeCol_Separator, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_TextSelectedBg, (42, 161, 152, 90))
            dpg.add_theme_color(dpg.mvThemeCol_ResizeGrip, (42, 161, 152, 40))
            dpg.add_theme_color(dpg.mvThemeCol_ResizeGripHovered, (42, 161, 152, 170))
            dpg.add_theme_color(dpg.mvThemeCol_ResizeGripActive, (42, 161, 152, 220))
            # Table
            dpg.add_theme_color(dpg.mvThemeCol_TableHeaderBg, (37, 41, 49))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderStrong, (58, 62, 70))
            dpg.add_theme_color(dpg.mvThemeCol_TableBorderLight, (45, 49, 57))
            dpg.add_theme_color(dpg.mvThemeCol_TableRowBgAlt, (35, 39, 46))
            # Rounding
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, 4)
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 3)
    dpg.bind_theme(global_theme)

    # Create main window
    with dpg.window(label="SAM8905 Program Editor", tag="main_window"):
        # Menu bar
        with dpg.menu_bar():
            with dpg.menu(label="File"):
                dpg.add_menu_item(label="Open ROM...")
                dpg.add_menu_item(label="Save Soundbank...")
                dpg.add_separator()
                dpg.add_menu_item(label="Exit", callback=lambda: dpg.stop_dearpygui())

            with dpg.menu(label="Edit"):
                dpg.add_menu_item(label="Copy Program")
                dpg.add_menu_item(label="Paste Program")

            with dpg.menu(label="Test"):
                dpg.add_menu_item(label="Send to Device", callback=on_send_to_device, user_data=editor)
                dpg.add_menu_item(label="Play Note", callback=on_play_note, user_data=editor)
                dpg.add_separator()
                # MIDI port submenu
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
                            dpg.add_menu_item(label="(No ports available)", enabled=False)
                    else:
                        dpg.add_menu_item(label="(MIDI not installed)", enabled=False)

        # Header section
        with dpg.group(horizontal=True):
            dpg.add_text("Program:")
            program_names = [name for name, addr in editor.programs]
            dpg.add_combo(
                tag="program_combo",
                items=program_names,
                default_value=program_names[0] if program_names else "",
                callback=on_program_select,
                user_data=editor,
                width=scaled(200)
            )
            dpg.add_text("  Name:")
            dpg.add_input_text(tag="prog_name", width=scaled(80), readonly=True)
            dpg.add_text("  Flags:")
            dpg.add_input_text(tag="prog_flags", width=scaled(50), readonly=True)
            dpg.add_text("  Slots:")
            dpg.add_input_int(tag="prog_slots", width=scaled(50), readonly=True)

        with dpg.group(horizontal=True):
            dpg.add_text("A-RAM ptr:")
            dpg.add_input_text(tag="prog_aram", width=scaled(70), readonly=True)

        dpg.add_separator()

        # Main content - two columns using table for proportional sizing
        with dpg.table(header_row=False, resizable=True, policy=dpg.mvTable_SizingStretchProp):
            dpg.add_table_column(init_width_or_weight=1.0)
            dpg.add_table_column(init_width_or_weight=0.8)

            with dpg.table_row():
                # Left column: DRAM Handlers
                with dpg.child_window(height=-scaled(30), border=True):
                    dpg.add_text("DRAM Handlers", color=(150, 200, 255))
                    dpg.add_separator()
                    with dpg.group(tag="handlers_container"):
                        pass  # Populated dynamically

                # Right column: Modulators & Envelopes
                with dpg.child_window(height=-scaled(30), border=True):
                    with dpg.group(tag="modulators_container"):
                        pass  # Populated dynamically with tables

        # Status bar
        with dpg.group(horizontal=True):
            dpg.add_text("Status: Ready", tag="status_text")
            dpg.add_text(f"  |  ROM: {os.path.basename(editor.rom_path)}")
            midi_status = f"MIDI: {editor.midi_port}" if editor.midi_port else "MIDI: None"
            dpg.add_text(f"  |  {midi_status}")

    # Register keyboard shortcuts
    with dpg.handler_registry():
        dpg.add_key_press_handler(dpg.mvKey_F1, callback=on_f1_pressed, user_data=editor)
        dpg.add_key_press_handler(dpg.mvKey_Up, callback=on_prev_program, user_data=editor)
        dpg.add_key_press_handler(dpg.mvKey_Down, callback=on_next_program, user_data=editor)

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

    dpg.create_viewport(title="SAM8905 Program Editor", width=scaled(900), height=scaled(700))
    dpg.setup_dearpygui()
    dpg.set_primary_window("main_window", True)

    # Load first program
    if editor.programs:
        editor.load_program(editor.programs[0][1])


def main():
    global SCALE, DEV_MODE
    rom_path = DEFAULT_ROM

    # Parse command line args
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--rom" and i + 1 < len(args):
            rom_path = args[i + 1]
            i += 2
        elif args[i] == "--scale" and i + 1 < len(args):
            SCALE = float(args[i + 1])
            i += 2
        elif args[i] == "--dev":
            DEV_MODE = True
            i += 1
        else:
            i += 1

    editor = ProgramEditor(rom_path)
    create_ui(editor)

    dpg.show_viewport()
    dpg.start_dearpygui()
    dpg.destroy_context()


if __name__ == "__main__":
    main()
