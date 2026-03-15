"""
Node themes for the SAM8905 algorithm visual editor.

Pre-creates DearPyGui themes for different node categories
(emitter type, source role, destination type), plus highlight variants.
"""

import dearpygui.dearpygui as dpg
from typing import Dict


class NodeThemes:
    """Pre-creates and caches DearPyGui themes for different node types."""

    COLORS = {
        # Emitter type title bars
        'emitter_rm':    (60, 110, 200),
        'emitter_radd':  (60, 160, 100),
        'emitter_rp':    (210, 130, 55),
        'emitter_rsp':   (130, 130, 150),
        # Source node title bars
        'source_oscillator': (155, 90, 200),
        'source_waveform':   (75, 170, 190),
        'source_parameter':  (140, 140, 170),
        # Accumulator node title bars
        'wacc_acc':       (185, 80, 120),
        # Destination node title bars
        'dest_wacc':      (200, 70, 70),
        'dest_wsp':       (200, 155, 55),
        'dest_writeback': (130, 100, 180),
    }

    # Per-link-type colors (see WIP_algo_editor.md link type table)
    LINK_COLORS = {
        'link_dram': (90, 140, 220),       # blue - D-RAM reads
        'link_reg':  (80, 180, 120),       # green - register A/B forwarding
        'link_phi':  (175, 110, 220),      # purple - phase register pipeline
        'link_wf':   (95, 190, 210),       # teal - waveform selector pipeline
        'link_mul':  (230, 150, 70),       # orange - multiplier result pipeline
        'link_mix':  (220, 175, 70),       # amber - mix attenuation pipeline
        'link_wacc': (220, 90, 90),        # red - WACC → audio output
        'link_wm':   (150, 120, 200),      # purple-blue - D-RAM writeback
        'link_fb':   (210, 100, 180),      # pink-magenta - iteration feedback
    }

    def __init__(self):
        self.themes: Dict[str, int] = {}
        self._create_all()

    def _create_node_theme(self, title_color: tuple,
                           bg_color: tuple = (40, 44, 52),
                           outline_color: tuple = (80, 84, 95),
                           border_thickness: float = 1.0) -> int:
        hovered = [min(c + 20, 255) for c in title_color]
        selected = [min(c + 35, 255) for c in title_color]
        cat = dpg.mvThemeCat_Nodes
        with dpg.theme() as theme:
            with dpg.theme_component(0):
                dpg.add_theme_color(dpg.mvNodeCol_TitleBar, title_color, category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_TitleBarHovered, hovered, category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_TitleBarSelected, selected, category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_NodeBackground, bg_color, category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_NodeBackgroundHovered,
                                    [min(c + 10, 255) for c in bg_color], category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_NodeBackgroundSelected,
                                    [min(c + 15, 255) for c in bg_color], category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_NodeOutline, outline_color, category=cat)
                dpg.add_theme_style(dpg.mvNodeStyleVar_NodeBorderThickness,
                                    border_thickness, category=cat)
        return theme

    def _create_link_theme(self, color: tuple, thickness: float = 3.0) -> int:
        cat = dpg.mvThemeCat_Nodes
        brighter = [min(c + 40, 255) for c in color]
        with dpg.theme() as theme:
            with dpg.theme_component(0):
                dpg.add_theme_color(dpg.mvNodeCol_Link, color, category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_LinkHovered, brighter, category=cat)
                dpg.add_theme_color(dpg.mvNodeCol_LinkSelected, brighter, category=cat)
                dpg.add_theme_style(dpg.mvNodeStyleVar_LinkThickness,
                                    thickness, category=cat)
        return theme

    def _create_all(self):
        for key, color in self.COLORS.items():
            self.themes[key] = self._create_node_theme(color)
            # Highlight variant: bright outline, slightly brighter background
            self.themes[f"{key}_hl"] = self._create_node_theme(
                color, bg_color=(52, 56, 64),
                outline_color=(255, 220, 50), border_thickness=2.5)
        # Per-link-type themes
        for key, color in self.LINK_COLORS.items():
            self.themes[key] = self._create_link_theme(color, thickness=2.0)
        # Link highlight theme (gold, thicker)
        self.themes['link_hl'] = self._create_link_theme((255, 220, 50), thickness=3.5)

    def get(self, category: str) -> int:
        return self.themes.get(category, 0)
