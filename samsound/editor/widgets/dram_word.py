"""
D-RAM Word Widget

Displays and edits 19-bit D-RAM word interpretation (amplitude + waveform).
Used by XferHandler and XferWrapHandler widgets.
"""

import dearpygui.dearpygui as dpg
from typing import Callable, Optional


from ...program.dram_stream import DramWord


class DramWordWidget:
    """Widget for displaying/editing D-RAM word interpretation."""

    def __init__(
        self,
        dram_word: DramWord,
        parent: int | str,
        scale: float = 2.0,
        on_change: Optional[Callable[[str, any], None]] = None,
        dev_mode: bool = False,
        read_only: bool = False,
    ):
        """
        Args:
            dram_word: The DramWord to display/edit
            parent: DearPyGui parent ID
            scale: UI scale factor
            on_change: Callback(field_name, new_value) when a field changes
            dev_mode: Show raw binary data
            read_only: Disable editing
        """
        self.dram_word = dram_word
        self.parent = parent
        self.scale = scale
        self.on_change = on_change
        self.dev_mode = dev_mode
        self.read_only = read_only

    def _scaled(self, value: int) -> int:
        return int(value * self.scale)

    def _on_field_change(self, sender, app_data, user_data):
        """Internal callback that forwards to on_change."""
        if self.on_change and user_data:
            self.on_change(user_data, app_data)

    def build(self):
        """Build the widget UI."""
        d = self.dram_word

        # Amplitude interpretation (bits 18:7)
        dpg.add_text(f"  Amplitude[18:7]: {d.amplitude} (0x{d.amplitude:03X})",
                     parent=self.parent, color=(150, 150, 150))

        # Waveform interpretation
        dpg.add_text("As Waveform:", parent=self.parent, color=(180, 180, 180))
        dpg.add_text(f"  {d.waveform_desc()}", parent=self.parent, color=(200, 255, 200))

        dpg.add_text(f"D-RAM[18:0]: 0x{d.word:05X}", parent=self.parent, color=(180, 180, 180))

        if d.is_internal_waveform:
            with dpg.group(horizontal=True, parent=self.parent):
                dpg.add_checkbox(label="Ramp", default_value=d.wf_ramp,
                                 enabled=not self.read_only)
                dpg.add_checkbox(label="Invert", default_value=d.wf_invert,
                                 enabled=not self.read_only)
                dpg.add_checkbox(label="Zero", default_value=d.wf_zero,
                                 enabled=not self.read_only)

            with dpg.group(horizontal=True, parent=self.parent):
                dpg.add_text("Freq Sel:")
                sel_items = ["2×PHI", "Constant", "PHI", "PHI/2"]
                dpg.add_combo(items=sel_items, default_value=sel_items[d.wf_sel],
                              width=self._scaled(80), enabled=not self.read_only)
        else:
            with dpg.group(horizontal=True, parent=self.parent):
                dpg.add_text("External Wave#:")
                dpg.add_input_int(default_value=d.ext_wave_num, width=self._scaled(60),
                                  step=1, enabled=not self.read_only)

        if self.dev_mode:
            dpg.add_separator(parent=self.parent)
            dpg.add_text("Dev: Raw bytes", parent=self.parent, color=(255, 200, 100))
            dpg.add_text(f"  [1] 0x{d.b1:02X} = {d.b1:08b}", parent=self.parent, color=(180, 180, 180))
            dpg.add_text(f"  [2] 0x{d.b2:02X} = {d.b2:08b}", parent=self.parent, color=(180, 180, 180))
            dpg.add_text(f"  [3] 0x{d.b3:02X} = {d.b3:08b}", parent=self.parent, color=(180, 180, 180))
            dpg.add_text(f"  19-bit: {d.word:019b}", parent=self.parent, color=(180, 180, 180))
