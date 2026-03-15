"""
DRAM Handler Widgets

Reusable UI components for each handler type.
Can be embedded in list views, node editors, or standalone panels.
"""

import dearpygui.dearpygui as dpg
from typing import Callable, Optional, Union
from dataclasses import dataclass


from ...program.dram_stream import (
    PitchHandler, AmplitudeHandler, XferHandler,
    SlotNopHandler, OutputHandler
)
from ...program.parser import XferWrapHandler
from .dram_word import DramWordWidget


@dataclass
class HandlerWidgetConfig:
    """Common configuration for handler widgets."""
    scale: float = 2.0
    dev_mode: bool = False
    read_only: bool = False


class BaseHandlerWidget:
    """Base class for handler widgets."""

    def __init__(
        self,
        handler,
        parent: int | str,
        on_change: Optional[Callable[[str, any], None]] = None,
        config: Optional[HandlerWidgetConfig] = None,
    ):
        """
        Args:
            handler: The handler dataclass instance
            parent: DearPyGui parent ID
            on_change: Callback(field_name, new_value) when a field changes
            config: Widget configuration
        """
        self.handler = handler
        self.parent = parent
        self.on_change = on_change
        self.config = config or HandlerWidgetConfig()

    def _scaled(self, value: int) -> int:
        return int(value * self.config.scale)

    def _on_field_change(self, sender, app_data, user_data):
        """Internal callback that updates handler and forwards to on_change."""
        if user_data is None:
            return
        field_name = user_data
        if hasattr(self.handler, field_name):
            setattr(self.handler, field_name, app_data)
        if self.on_change:
            self.on_change(field_name, app_data)

    def build(self):
        """Build the widget UI. Override in subclasses."""
        raise NotImplementedError


class PitchHandlerWidget(BaseHandlerWidget):
    """Widget for PitchHandler (0x08)."""

    @staticmethod
    def _to_signed(val: int) -> int:
        """Convert unsigned byte to signed (-128..127)."""
        return val if val < 128 else val - 256

    @staticmethod
    def _to_unsigned(val: int) -> int:
        """Convert signed to unsigned byte (0..255)."""
        return val & 0xFF

    def _on_signed_field_change(self, sender, app_data, user_data):
        """Callback for signed fields - convert to unsigned before storing."""
        if user_data is None:
            return
        field_name = user_data
        unsigned_val = self._to_unsigned(app_data)
        if hasattr(self.handler, field_name):
            setattr(self.handler, field_name, unsigned_val)
        if self.on_change:
            self.on_change(field_name, unsigned_val)

    def build(self):
        h = self.handler
        p = self.parent

        # Dev mode: show raw bytes with interpretation
        if self.config.dev_mode and h.raw_data and len(h.raw_data) >= 10:
            with dpg.collapsing_header(label="Raw Bytes (10)", default_open=True, parent=p):
                b = h.raw_data
                ctrl = b[3]
                byte4 = b[4]
                dpg.add_text(f"[0] dispatch: 0x{b[0]:02X} = 0x08|{b[0]&0x07} (flags={b[0]&0x07})",
                             color=(150, 150, 150))
                dpg.add_text(f"[1] detune:   0x{b[1]:02X} = {self._to_signed(b[1]):+4d} (±127=±1/2 tone)",
                             color=(150, 150, 150))
                dpg.add_text(f"[2] detone:   0x{b[2]:02X} = {self._to_signed(b[2]):+4d} semitones",
                             color=(150, 150, 150))
                dpg.add_text(f"[3] ctrl:     0x{ctrl:02X} = mod={bool(ctrl&0x80)}, port={bool(ctrl&0x40)}, raw={bool(ctrl&0x08)}",
                             color=(150, 150, 150))
                dpg.add_text(f"[4] mod_rt:   0x{byte4:02X} = kbd_crv={byte4>>5&3}, lfo_en={bool(byte4&0x10)}, eg_en={bool(byte4&0x08)}, mod_nb={byte4&0x07}",
                             color=(150, 150, 150))
                dpg.add_text(f"[5] eg_depth: 0x{b[5]:02X} = {b[5]:3d} (EG amount → slot[5])",
                             color=(150, 150, 150))
                dpg.add_text(f"[6] lfo_dep:  0x{b[6]:02X} = {b[6]:3d} (LFO amount → slot[6])",
                             color=(150, 150, 150))
                dpg.add_text(f"[7] SKIP:     0x{b[7]:02X} (firmware never reads)",
                             color=(120, 120, 120))
                dpg.add_text(f"[8] port_rt:  0x{b[8]:02X} = {b[8]:3d} (→ R5)",
                             color=(150, 150, 150))
                dpg.add_text(f"[9] port_dp:  0x{b[9]:02X} = {b[9]:3d} (→ R6)",
                             color=(150, 150, 150))

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Detune:")
            dpg.add_input_int(default_value=self._to_signed(h.pitch_detune),
                              width=self._scaled(60), step=1,
                              callback=self._on_signed_field_change, user_data="pitch_detune")
            dpg.add_text("Detone:")
            dpg.add_input_int(default_value=self._to_signed(h.note_offset),
                              width=self._scaled(60), step=1,
                              callback=self._on_signed_field_change, user_data="note_offset")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("EG Depth:")
            dpg.add_input_int(default_value=h.eg_mod_depth, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="eg_mod_depth")
            dpg.add_text("LFO Depth:")
            dpg.add_input_int(default_value=h.lfo_mod_depth, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="lfo_mod_depth")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_checkbox(label="Pitch Bend", default_value=h.ctrl_bend,
                             callback=self._on_field_change, user_data="ctrl_bend")
            dpg.add_checkbox(label="Mod Wheel", default_value=h.ctrl_wheel,
                             callback=self._on_field_change, user_data="ctrl_wheel")
            dpg.add_checkbox(label="Portamento", default_value=h.ctrl_port,
                             callback=self._on_field_change, user_data="ctrl_port")
            dpg.add_checkbox(label="Raw", default_value=h.ctrl_raw,
                             callback=self._on_field_change, user_data="ctrl_raw")

        # Modulation settings
        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Mod#:")
            dpg.add_input_int(default_value=h.mod_nb, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="mod_nb")
            dpg.add_text("Kbd Curve:")
            dpg.add_input_int(default_value=h.kbd_curve, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="kbd_curve")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_checkbox(label="EG Enable", default_value=h.eg_enable,
                             callback=self._on_field_change, user_data="eg_enable")
            dpg.add_checkbox(label="LFO Enable", default_value=h.lfo_enable,
                             callback=self._on_field_change, user_data="lfo_enable")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Port Rate:")
            dpg.add_input_int(default_value=h.port_rate, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="port_rate")
            dpg.add_text("Port Depth:")
            dpg.add_input_int(default_value=h.port_depth, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="port_depth")

        # Advanced/unknown fields
        with dpg.collapsing_header(label="Advanced", default_open=False, parent=p):
            with dpg.group(horizontal=True):
                dpg.add_text("Dispatch flags:")
                dpg.add_input_int(default_value=h.dispatch_flags, width=self._scaled(40), step=0,
                                  callback=self._on_field_change, user_data="dispatch_flags")
                dpg.add_text("Ctrl extra:")
                dpg.add_input_int(default_value=h.ctrl_extra, width=self._scaled(40), step=0,
                                  callback=self._on_field_change, user_data="ctrl_extra")
                # Byte 7 is skipped by firmware (double INC DPTR), but show for completeness
                dpg.add_text("Skip7:")
                dpg.add_input_int(default_value=h._skipped7, width=self._scaled(40), step=0,
                                  callback=self._on_field_change, user_data="_skipped7")


class AmplitudeHandlerWidget(BaseHandlerWidget):
    """Widget for AmplitudeHandler (0x10)."""

    def build(self):
        h = self.handler
        p = self.parent

        # Dev mode: show raw bytes with interpretation
        if self.config.dev_mode and h.raw_data and len(h.raw_data) >= 9:
            with dpg.collapsing_header(label="Raw Bytes (9)", default_open=True, parent=p):
                b = h.raw_data
                dispatch = b[0]
                env_ctrl = b[3]
                attack = b[4]
                dpg.add_text(f"[0] dispatch: 0x{dispatch:02X} = 0x10|out={bool(dispatch&1)}, copy={bool(dispatch&2)}, slope={bool(dispatch&4)}",
                             color=(150, 150, 150))
                dpg.add_text(f"[1] base_lvl: 0x{b[1]:02X} = {b[1]:3d} (mix bits 5:0)",
                             color=(150, 150, 150))
                dpg.add_text(f"[2] amplitude:0x{b[2]:02X} = {b[2]:3d} (0x7F=max)",
                             color=(150, 150, 150))
                dpg.add_text(f"[3] env_ctrl: 0x{env_ctrl:02X} = env={bool(env_ctrl&0x80)}, no_vel={bool(env_ctrl&0x40)}, spec={bool(env_ctrl&0x10)}, mod={bool(env_ctrl&1)}",
                             color=(150, 150, 150))
                dpg.add_text(f"[4] attack:   0x{attack:02X} = kbd_crv={attack>>5&7}, eg_mode={bool(attack&0x10)}, mod_type={bool(attack&0x08)}, mod_nb={attack&0x07}",
                             color=(150, 150, 150))
                dpg.add_text(f"[5] (unused): 0x{b[5]:02X}",
                             color=(120, 120, 120))
                dpg.add_text(f"[6] sustain:  0x{b[6]:02X} = {b[6]:3d}",
                             color=(150, 150, 150))
                dpg.add_text(f"[7] vel_sens: 0x{b[7]:02X} = {b[7]:3d}",
                             color=(150, 150, 150))
                dpg.add_text(f"[8] mod_amt:  0x{b[8]:02X} = {b[8]:3d}",
                             color=(150, 150, 150))

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Base Level:")
            dpg.add_input_int(default_value=h.base_level, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="base_level")
            dpg.add_text("Amplitude:")
            dpg.add_input_int(default_value=h.amplitude, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="amplitude")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_checkbox(label="Output", default_value=h.output_sel,
                             callback=self._on_field_change, user_data="output_sel")
            dpg.add_checkbox(label="Copy Level", default_value=h.copy_level,
                             callback=self._on_field_change, user_data="copy_level")
            dpg.add_checkbox(label="Phase Inv", default_value=h.phase_inv,
                             callback=self._on_field_change, user_data="phase_inv")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_checkbox(label="EG Mod", default_value=h.env_enable,
                             callback=self._on_field_change, user_data="env_enable")
            dpg.add_checkbox(label="LFO Mod", default_value=h.mod_enable,
                             callback=self._on_field_change, user_data="mod_enable")
            dpg.add_checkbox(label="LFO+EG", default_value=h.mod_type,
                             callback=self._on_field_change, user_data="mod_type")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_checkbox(label="No Vel Scale", default_value=h.no_vel_scale,
                             callback=self._on_field_change, user_data="no_vel_scale")
            dpg.add_checkbox(label="EG Mode", default_value=h.eg_mode,
                             callback=self._on_field_change, user_data="eg_mode")
            dpg.add_checkbox(label="Special", default_value=h.special_mode,
                             callback=self._on_field_change, user_data="special_mode")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Mod#:")
            dpg.add_input_int(default_value=h.mod_nb, width=self._scaled(50), step=1,
                              callback=self._on_field_change, user_data="mod_nb")
            dpg.add_text("Kbd Curve:")
            dpg.add_input_int(default_value=h.kbd_curve, width=self._scaled(50), step=1,
                              callback=self._on_field_change, user_data="kbd_curve")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Sustain:")
            dpg.add_input_int(default_value=h.sustain, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="sustain")
            dpg.add_text("Vel Sens:")
            dpg.add_input_int(default_value=h.velocity_sens, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="velocity_sens")

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Mod Amount:")
            dpg.add_input_int(default_value=h.mod_amount, width=self._scaled(60), step=1,
                              callback=self._on_field_change, user_data="mod_amount")


class XferHandlerWidget(BaseHandlerWidget):
    """Widget for XferHandler (0x18) - always writes D-RAM."""

    def build(self):
        h = self.handler
        p = self.parent
        d = h.dram

        dpg.add_text("Mode: WRITE (D-RAM direct)", parent=p, color=(255, 200, 150))

        # Show 4 bytes with bit breakdown
        if h.raw_data and len(h.raw_data) >= 4:
            dpg.add_text("Bytes:", parent=p, color=(180, 180, 180))
            dpg.add_text(f"  [0] dispatch: 0x{h.raw_data[0]:02X} = {h.raw_data[0]:08b}",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"  [1] data lo:  0x{d.b1:02X} = {d.b1:08b}  (D-RAM 7:0)",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"  [2] data mid: 0x{d.b2:02X} = {d.b2:08b}  (D-RAM 15:8)",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"  [3] data hi:  0x{d.b3:02X} = {d.b3:08b}  (D-RAM 18:16 + spare 23:19)",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"      └─ D-RAM[18:16]={d.b3 & 0x07}, spare[23:19]={d.spare_bits:05b}",
                         parent=p, color=(120, 120, 120))

        # Mix-specific fields
        dpg.add_text("As Mix/Amp:", parent=p, color=(180, 180, 180))
        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("  Mix L:")
            dpg.add_slider_int(default_value=h.mix_l, min_value=0, max_value=7,
                               width=self._scaled(80),
                               callback=self._on_field_change, user_data="mix_l")
            dpg.add_text("Mix R:")
            dpg.add_slider_int(default_value=h.mix_r, min_value=0, max_value=7,
                               width=self._scaled(80),
                               callback=self._on_field_change, user_data="mix_r")
        dpg.add_checkbox(label="  Mix Enable", default_value=h.mix_enable, parent=p,
                         callback=self._on_field_change, user_data="mix_enable")

        # D-RAM word interpretation
        dram_widget = DramWordWidget(
            d, p,
            scale=self.config.scale,
            dev_mode=self.config.dev_mode,
            read_only=self.config.read_only
        )
        dram_widget.build()


class XferWrapHandlerWidget(BaseHandlerWidget):
    """Widget for XferWrapHandler (0x00) - decision handler."""

    def build(self):
        h = self.handler
        p = self.parent
        d = h.dram

        # Write D-RAM toggle (read-only - complex semantics)
        with dpg.group(horizontal=True, parent=p):
            dpg.add_checkbox(label="Write D-RAM", default_value=h.is_write_mode, enabled=False)
            if h.is_skip_mode:
                dpg.add_text("(skip - internal sinus via WPHI+WSP)", color=(150, 150, 255))
            elif h.is_write_mode:
                dpg.add_text("(falls through to handler_18)", color=(255, 200, 150))

        # Show 4 bytes with bit breakdown
        if len(h.data) >= 4:
            dpg.add_text("Bytes:", parent=p, color=(180, 180, 180))
            dpg.add_text(f"  [0] dispatch: 0x{h.data[0]:02X} = {h.data[0]:08b}",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"  [1] data lo:  0x{d.b1:02X} = {d.b1:08b}  (D-RAM 7:0)",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"  [2] data mid: 0x{d.b2:02X} = {d.b2:08b}  (D-RAM 15:8)",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"  [3] data hi:  0x{d.b3:02X} = {d.b3:08b}  (D-RAM 18:16 + spare 23:19)",
                         parent=p, color=(150, 150, 150))
            dpg.add_text(f"      └─ D-RAM[18:16]={d.b3 & 0x07}, spare[23:19]={d.spare_bits:05b} ← decision bits",
                         parent=p, color=(120, 120, 120))

        # D-RAM word interpretation
        dram_widget = DramWordWidget(
            d, p,
            scale=self.config.scale,
            dev_mode=self.config.dev_mode,
            read_only=True  # XferWrap is always read-only for now
        )
        dram_widget.build()


class OutputHandlerWidget(BaseHandlerWidget):
    """Widget for OutputHandler (0x20)."""

    def build(self):
        h = self.handler
        p = self.parent

        with dpg.group(horizontal=True, parent=p):
            dpg.add_text("Flags:")
            dpg.add_input_int(default_value=h.flags, width=self._scaled(60), step=0,
                              callback=self._on_field_change, user_data="flags")


class SlotNopHandlerWidget(BaseHandlerWidget):
    """Widget for SlotNopHandler (0x38)."""

    def build(self):
        dpg.add_text("(No parameters - slot placeholder)", parent=self.parent)


# Factory function to create the appropriate widget
def create_handler_widget(
    handler,
    parent: int | str,
    on_change: Optional[Callable[[str, any], None]] = None,
    config: Optional[HandlerWidgetConfig] = None,
) -> BaseHandlerWidget:
    """Create the appropriate widget for a handler type.

    Args:
        handler: The handler dataclass instance
        parent: DearPyGui parent ID
        on_change: Callback(field_name, new_value) when a field changes
        config: Widget configuration

    Returns:
        The appropriate widget instance (already built)
    """
    widget_map = {
        PitchHandler: PitchHandlerWidget,
        AmplitudeHandler: AmplitudeHandlerWidget,
        XferHandler: XferHandlerWidget,
        XferWrapHandler: XferWrapHandlerWidget,
        OutputHandler: OutputHandlerWidget,
        SlotNopHandler: SlotNopHandlerWidget,
    }

    handler_type = type(handler)
    widget_class = widget_map.get(handler_type)

    if widget_class:
        widget = widget_class(handler, parent, on_change, config)
        widget.build()
        return widget
    else:
        # Fallback for unknown handler types
        dpg.add_text(f"Unknown handler: {handler_type.__name__}", parent=parent)
        return None
