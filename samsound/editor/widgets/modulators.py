"""
Modulator and Envelope Widgets

Reusable UI components for modulator tables and envelope segments.
"""

import dearpygui.dearpygui as dpg
from typing import Callable, Optional, List
from dataclasses import dataclass



@dataclass
class ModulatorWidgetConfig:
    """Configuration for modulator/envelope widgets."""
    scale: float = 2.0
    read_only: bool = False


class ModulatorTableWidget:
    """Table widget for displaying/editing modulators."""

    # LFO waveform names
    LFO_WAVES = ["Sin", "RampUp", "RampDn", "Sqr", "S&H", "Sin", "Sin", "Sin"]
    LFO_WAVE_ITEMS = ["Sin", "RampUp", "RampDn", "Sqr", "S&H"]

    def __init__(
        self,
        modulators: List,
        envelopes: List,
        parent: int | str,
        on_change: Optional[Callable[[int, str, any], None]] = None,
        config: Optional[ModulatorWidgetConfig] = None,
    ):
        """
        Args:
            modulators: List of Modulator dataclass instances
            envelopes: List of Envelope instances (for EG# lookup)
            parent: DearPyGui parent ID
            on_change: Callback(mod_idx, field_name, new_value) when a field changes
            config: Widget configuration
        """
        self.modulators = modulators
        self.envelopes = envelopes
        self.parent = parent
        self.on_change = on_change
        self.config = config or ModulatorWidgetConfig()

    def _scaled(self, value: int) -> int:
        return int(value * self.config.scale)

    def _on_field_change(self, sender, app_data, user_data):
        """Internal callback that updates modulator and forwards to on_change."""
        if user_data is None:
            return
        mod_idx, field_name = user_data

        if mod_idx >= len(self.modulators):
            return

        mod = self.modulators[mod_idx]

        # Handle LFO wave combo specially (string -> int)
        if field_name == "lfo_wave" and isinstance(app_data, str):
            wave_map = {"Sin": 0, "RampUp": 1, "RampDn": 2, "Sqr": 3, "S&H": 4}
            app_data = wave_map.get(app_data, 0)

        if hasattr(mod, field_name):
            setattr(mod, field_name, app_data)

        if self.on_change:
            self.on_change(mod_idx, field_name, app_data)

    def build(self):
        """Build the modulator table UI."""
        mods = self.modulators
        num_mods = len(mods)

        if num_mods == 0:
            dpg.add_text("No modulators", parent=self.parent)
            return

        dpg.add_text("Modulators", parent=self.parent, color=(150, 200, 255))

        with dpg.table(parent=self.parent, header_row=True,
                       borders_innerH=True, borders_innerV=True,
                       borders_outerH=True, borders_outerV=True,
                       resizable=True):
            # Label column + modulator columns
            dpg.add_table_column(label="", init_width_or_weight=0.4)
            for i in range(num_mods):
                dpg.add_table_column(label=f"Mod {i}", init_width_or_weight=0.3)

            # EG number row (display only)
            with dpg.table_row():
                dpg.add_text("EG#")
                for i, mod in enumerate(mods):
                    eg_num = "?"
                    for j, env in enumerate(self.envelopes):
                        if env.rom_addr == mod.env_ptr:
                            eg_num = str(j)
                            break
                    dpg.add_input_int(default_value=int(eg_num) if eg_num.isdigit() else 0,
                                      width=self._scaled(40), step=0, enabled=False)

            # No sustain row
            with dpg.table_row():
                dpg.add_text("No sustain")
                for i, mod in enumerate(mods):
                    dpg.add_checkbox(default_value=mod.nosustain,
                                     callback=self._on_field_change,
                                     user_data=(i, "nosustain"))

            # Free run row
            with dpg.table_row():
                dpg.add_text("Free run")
                for i, mod in enumerate(mods):
                    dpg.add_checkbox(default_value=mod.freerun,
                                     callback=self._on_field_change,
                                     user_data=(i, "freerun"))

            # Reset row
            with dpg.table_row():
                dpg.add_text("Reset")
                for i, mod in enumerate(mods):
                    dpg.add_checkbox(default_value=mod.reset,
                                     callback=self._on_field_change,
                                     user_data=(i, "reset"))

            # LFO wave row
            with dpg.table_row():
                dpg.add_text("LFO wave")
                for i, mod in enumerate(mods):
                    dpg.add_combo(items=self.LFO_WAVE_ITEMS,
                                  default_value=self.LFO_WAVES[mod.lfo_wave & 0x7],
                                  width=self._scaled(60),
                                  callback=self._on_field_change,
                                  user_data=(i, "lfo_wave"))

            # LFO attack row
            with dpg.table_row():
                dpg.add_text("LFO attack")
                for i, mod in enumerate(mods):
                    dpg.add_input_int(default_value=mod.attack, width=self._scaled(40), step=0,
                                      callback=self._on_field_change,
                                      user_data=(i, "attack"))

            # LFO speed row
            with dpg.table_row():
                dpg.add_text("LFO speed")
                for i, mod in enumerate(mods):
                    dpg.add_input_int(default_value=mod.rate, width=self._scaled(40), step=0,
                                      callback=self._on_field_change,
                                      user_data=(i, "rate"))

            # LFO depth row
            with dpg.table_row():
                dpg.add_text("LFO depth")
                for i, mod in enumerate(mods):
                    dpg.add_input_int(default_value=mod.depth, width=self._scaled(40), step=0,
                                      callback=self._on_field_change,
                                      user_data=(i, "depth"))

            # LFO Kbd curve row
            with dpg.table_row():
                dpg.add_text("LFO Kbd crv")
                for i, mod in enumerate(mods):
                    dpg.add_input_int(default_value=mod.lfo_kbd_curve, width=self._scaled(40), step=0,
                                      callback=self._on_field_change,
                                      user_data=(i, "lfo_kbd_curve"))

            # EG Kbd curve row
            with dpg.table_row():
                dpg.add_text("EG Kbd crv")
                for i, mod in enumerate(mods):
                    dpg.add_input_int(default_value=mod.eg_kbd_curve, width=self._scaled(40), step=0,
                                      callback=self._on_field_change,
                                      user_data=(i, "eg_kbd_curve"))


class EnvelopeTableWidget:
    """Table widget for displaying/editing envelopes."""

    ACTION_ITEMS = ["Next", "Sustain", "End", "Loop"]
    ACTION_TO_NAME = {0: "Next", 2: "Sustain", 3: "End", 4: "Loop"}
    NAME_TO_ACTION = {"Next": 0, "Sustain": 2, "End": 3, "Loop": 4}

    def __init__(
        self,
        envelopes: List,
        parent: int | str,
        on_change: Optional[Callable[[int, int, str, any], None]] = None,
        config: Optional[ModulatorWidgetConfig] = None,
    ):
        """
        Args:
            envelopes: List of Envelope dataclass instances
            parent: DearPyGui parent ID
            on_change: Callback(env_idx, seg_idx, field_name, new_value) when a field changes
            config: Widget configuration
        """
        self.envelopes = envelopes
        self.parent = parent
        self.on_change = on_change
        self.config = config or ModulatorWidgetConfig()

    def _scaled(self, value: int) -> int:
        return int(value * self.config.scale)

    def _on_field_change(self, sender, app_data, user_data):
        """Internal callback that updates envelope segment and forwards to on_change."""
        if user_data is None:
            return
        env_idx, seg_idx, field_name = user_data

        if env_idx >= len(self.envelopes):
            return

        env = self.envelopes[env_idx]
        if seg_idx >= len(env.segments):
            return

        seg = env.segments[seg_idx]

        # Handle action combo specially (string -> int)
        if field_name == "action" and isinstance(app_data, str):
            app_data = self.NAME_TO_ACTION.get(app_data, 0)

        if hasattr(seg, field_name):
            setattr(seg, field_name, app_data)

        if self.on_change:
            self.on_change(env_idx, seg_idx, field_name, app_data)

    def build(self):
        """Build the envelope table UI."""
        envs = self.envelopes

        if not envs:
            dpg.add_text("No envelopes", parent=self.parent)
            return

        # Find max segments across all envelopes
        max_segs = max(len(env.segments) for env in envs) if envs else 0

        with dpg.table(parent=self.parent, header_row=True,
                       borders_innerH=True, borders_innerV=True,
                       borders_outerH=True, borders_outerV=True):
            # EG column + segment columns
            dpg.add_table_column(label="EG", init_width_or_weight=0.1)
            for i in range(max_segs):
                dpg.add_table_column(label=f"Seg{i}", init_width_or_weight=0.25)

            # One row per envelope
            for env_idx, env in enumerate(envs):
                with dpg.table_row():
                    dpg.add_text(f"{env_idx}")
                    for seg_idx in range(max_segs):
                        if seg_idx < len(env.segments):
                            seg = env.segments[seg_idx]
                            with dpg.group(horizontal=True):
                                dpg.add_input_int(
                                    default_value=seg.target, width=self._scaled(35), step=0,
                                    callback=self._on_field_change,
                                    user_data=(env_idx, seg_idx, "target"))
                                dpg.add_input_int(
                                    default_value=seg.rate, width=self._scaled(30), step=0,
                                    callback=self._on_field_change,
                                    user_data=(env_idx, seg_idx, "rate"))
                                dpg.add_combo(
                                    items=self.ACTION_ITEMS,
                                    default_value=self.ACTION_TO_NAME.get(seg.action, "Next"),
                                    width=self._scaled(55),
                                    callback=self._on_field_change,
                                    user_data=(env_idx, seg_idx, "action"))
                        else:
                            dpg.add_text("")  # Empty cell
