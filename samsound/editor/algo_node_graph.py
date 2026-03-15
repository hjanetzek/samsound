"""
Algorithm node graph for the SAM8905 visual editor.

Manages the DearPyGui node editor content: source nodes (left),
instruction nodes (center), destination nodes (right), and all links
based on trace_instruction_flow() analysis.
"""

import hashlib
import json
import os

import dearpygui.dearpygui as dpg
from typing import Dict, List, Optional, Tuple, Any

from ..core.algo_analysis import trace_instruction_flow, analyze_persistence

# Layout file lives next to this module
LAYOUT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "algo_layouts.json")
from ..program.parser import XferWrapHandler
from ..program.dram_stream import (
    PitchHandler, AmplitudeHandler, XferHandler, SlotNopHandler, OutputHandler
)
from .algo_node_themes import NodeThemes
from .algo_layout import layout_graphviz, layout_graphviz_compact, layout_columns

# Available layout engines (label → engine key)
LAYOUT_ENGINES = [
    ('Graphviz', 'graphviz'),
    ('Compact', 'compact'),
    ('Columns', 'columns'),
    ('Saved', 'saved'),
]


class AlgoNodeGraph:
    """Manages the node editor content for algorithm visualization.

    Uses trace_instruction_flow() for accurate register pipeline tracking.
    Each instruction node shows input/output pins based on what it actually
    consumes and produces (PHI, WF, MUL, MIX, A, B registers).
    """

    def __init__(self, editor_tag: str, scale: float = 2.0, layout: str = 'graphviz',
                 default_font=None, bold_font=None):
        self.editor_tag = editor_tag
        self.scale = scale
        self.layout_engine = layout
        self.default_font = default_font
        self.bold_font = bold_font
        self.themes = None  # Created after dpg context
        self.node_ids: Dict[str, int] = {}
        self.attr_ids: Dict[str, int] = {}
        self.link_ids: List[int] = []
        self._node_theme_keys: Dict[str, str] = {}
        self._link_endpoints: Dict[int, Tuple[str, str]] = {}  # link_id → (src_node, dst_node)
        self._link_theme_keys: Dict[int, str] = {}  # link_id → theme key
        self._highlighted: set = set()
        self._highlighted_links: set = set()
        self._trace: Optional[Dict] = None
        self._persistence: Optional[Dict] = None
        self.current_aram_hash: Optional[str] = None
        self._last_aram_words: Optional[List[int]] = None
        self._last_dram_handlers: Optional[List] = None

    def _bind_font(self, item_id, bold: bool = False):
        """Bind bold or default font to an item (no-op if fonts not loaded)."""
        font = self.bold_font if bold else self.default_font
        if font is not None:
            dpg.bind_item_font(item_id, font)

    def ensure_themes(self):
        if self.themes is None:
            self.themes = NodeThemes()

    def clear(self):
        """Remove all nodes and links from the editor."""
        dpg.delete_item(self.editor_tag, children_only=True)
        self.node_ids.clear()
        self.attr_ids.clear()
        self.link_ids.clear()
        self._node_theme_keys.clear()
        self._link_endpoints.clear()
        self._link_theme_keys.clear()
        self._highlighted.clear()
        self._highlighted_links.clear()

    @staticmethod
    def _aram_hash(aram_words: List[int]) -> str:
        """Hash A-RAM words to identify an algorithm layout."""
        data = b''.join(w.to_bytes(2, 'little') for w in aram_words[:32])
        return hashlib.sha1(data).hexdigest()[:12]

    def get_positions(self) -> Dict[str, List[int]]:
        """Read current node positions from DearPyGui."""
        positions = {}
        for key, node_id in self.node_ids.items():
            if dpg.does_item_exist(node_id):
                pos = dpg.get_item_pos(node_id)
                positions[key] = [int(pos[0]), int(pos[1])]
        return positions

    def save_layout(self):
        """Save current node positions for this algorithm."""
        if not self.current_aram_hash:
            return
        positions = self.get_positions()
        if not positions:
            return

        layouts = {}
        if os.path.exists(LAYOUT_FILE):
            with open(LAYOUT_FILE, 'r') as f:
                layouts = json.load(f)

        layouts[self.current_aram_hash] = positions
        with open(LAYOUT_FILE, 'w') as f:
            json.dump(layouts, f, indent=2)

    def _load_saved_layout(self, aram_hash: str) -> Optional[Dict[str, List[int]]]:
        """Load saved positions for an algorithm hash, or None."""
        if not os.path.exists(LAYOUT_FILE):
            return None
        with open(LAYOUT_FILE, 'r') as f:
            layouts = json.load(f)
        return layouts.get(aram_hash)

    @staticmethod
    def _saved_to_positions(saved: Dict[str, List[int]]) -> Dict[str, Any]:
        """Convert saved node-key positions to the positions dict structure."""
        sources = {}
        instructions = {}
        wacc = {}
        destinations = {}
        for key, pos in saved.items():
            if key.startswith('src_'):
                sources[int(key.split('_')[1])] = pos
            elif key.startswith('inst_'):
                instructions[int(key.split('_')[1])] = pos
            elif key.startswith('wacc_'):
                wacc[int(key.split('_')[1])] = pos
            elif key == 'dest_wacc':
                destinations['WACC'] = pos
            elif key.startswith('dest_wm_'):
                destinations[f"WM_{key.split('_')[2]}"] = pos
        return {'sources': sources, 'instructions': instructions,
                'wacc': wacc, 'destinations': destinations}

    def _compute_layout(self, trace):
        """Dispatch to the configured layout engine."""
        if self.layout_engine == 'saved':
            saved = self._load_saved_layout(self.current_aram_hash)
            if saved:
                return self._saved_to_positions(saved)
            # Fall back to graphviz if no saved layout
            return layout_graphviz(trace, self.scale)

        engines = {
            'graphviz': layout_graphviz,
            'compact': layout_graphviz_compact,
            'columns': layout_columns,
        }
        fn = engines.get(self.layout_engine, layout_graphviz)
        return fn(trace, self.scale)

    def rebuild(self, aram_words: List[int], dram_handlers: List):
        """Build complete node graph from algorithm and program handlers."""
        self.ensure_themes()
        self.clear()

        self.current_aram_hash = self._aram_hash(aram_words)
        self._last_aram_words = aram_words
        self._last_dram_handlers = dram_handlers

        # 1. Trace-based analysis (mirrors interpreter execution model)
        trace = trace_instruction_flow(aram_words)
        self._trace = trace
        persistence = analyze_persistence(aram_words)
        self._persistence = persistence

        # 2. Build handler lookup: {slot: handler}
        handler_map = self._build_handler_map(dram_handlers)

        # 3. Compute positions via layout engine
        positions = self._compute_layout(trace)

        # 4. Create nodes
        self._create_source_nodes(handler_map, trace, persistence, positions)
        self._create_instruction_nodes(trace, positions)
        self._create_wacc_nodes(trace, positions)
        self._create_destination_nodes(trace, positions)

        # 5. Create links
        self._create_links(trace)

    def relayout(self):
        """Re-run layout on the current program (after layout engine change)."""
        if self._last_aram_words and self._last_dram_handlers:
            self.rebuild(self._last_aram_words, self._last_dram_handlers)

    def _build_handler_map(self, dram_handlers: List) -> Dict[int, Any]:
        handler_map = {}
        for i, h in enumerate(dram_handlers):
            if hasattr(h, 'slot'):
                handler_map[h.slot] = h
            elif not isinstance(h, OutputHandler):
                handler_map[i] = h
        return handler_map

    def _handler_summary(self, handler) -> Tuple[str, str]:
        """Return (type_name, params_string) for a handler."""
        if isinstance(handler, PitchHandler):
            return "Pitch", f"detune={handler.pitch_detune} offset={handler.note_offset}"
        elif isinstance(handler, AmplitudeHandler):
            parts = [f"amp=0x{handler.amplitude:02X}"]
            if handler.env_enable:
                parts.append("env")
            return "Amplitude", " ".join(parts)
        elif isinstance(handler, XferHandler):
            parts = []
            if handler.mix_enable:
                parts.append(f"L:{handler.mix_l} R:{handler.mix_r}")
            wf_desc = handler.dram.waveform_desc()
            if wf_desc:
                parts.append(wf_desc)
            return "XFer", " ".join(parts)
        elif isinstance(handler, XferWrapHandler):
            return "XFer(W)", f"{len(handler.data)}B"
        elif isinstance(handler, SlotNopHandler):
            return "Skip", ""
        elif isinstance(handler, OutputHandler):
            return "Output", f"flags=0x{handler.flags:02X}"
        return type(handler).__name__, ""

    def _create_source_nodes(self, handler_map, trace, persistence, positions):
        """Create D-RAM source nodes in left column."""
        for addr in sorted(trace['dram_reads'].keys()):
            handler = handler_map.get(addr)
            if handler:
                type_name, params = self._handler_summary(handler)
            else:
                type_name, params = "?", ""

            is_osc = addr in trace['oscillators']
            is_wf = addr in trace['wf_reads']
            fb_info = persistence.get('iteration_feedback', {})
            fb_type = fb_info.get(addr)
            is_feedback = fb_type in ('uses_previous', 'intra_iteration')

            if is_osc:
                theme_key = 'source_oscillator'
            elif is_wf:
                theme_key = 'source_waveform'
            else:
                theme_key = 'source_parameter'

            pos = positions['sources'].get(addr, [0, 0])

            with dpg.node(label=f"D[{addr}]: {type_name}",
                          parent=self.editor_tag, pos=pos) as node_id:
                if params:
                    with dpg.node_attribute(attribute_type=dpg.mvNode_Attr_Static):
                        t = dpg.add_text(params)
                        self._bind_font(t, bold=False)

                role_parts = []
                if is_osc:
                    role_parts.append("Oscillator")
                if is_wf:
                    role_parts.append("Waveform")
                if is_feedback:
                    role_parts.append("Feedback")
                if role_parts:
                    with dpg.node_attribute(attribute_type=dpg.mvNode_Attr_Static):
                        t = dpg.add_text(", ".join(role_parts), color=(200, 200, 100))
                        self._bind_font(t, bold=False)

                # Feedback input pin (left side, receives from WM writeback)
                if is_feedback:
                    fb_label = "\u2190prev" if fb_type == 'uses_previous' else "\u2190intra"
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_CircleFilled
                    ) as attr_id:
                        t = dpg.add_text(fb_label, color=(210, 100, 180))
                        self._bind_font(t, bold=False)
                    self.attr_ids[f"src_{addr}_fb_in"] = attr_id

                with dpg.node_attribute(
                    attribute_type=dpg.mvNode_Attr_Output,
                    shape=dpg.mvNode_PinShape_QuadFilled
                ) as attr_id:
                    dpg.add_text("value")
                self.attr_ids[f"src_{addr}_out"] = attr_id

            self._bind_font(node_id, bold=True)
            dpg.bind_item_theme(node_id, self.themes.get(theme_key))
            self.node_ids[f"src_{addr}"] = node_id
            self._node_theme_keys[f"src_{addr}"] = theme_key

    def _create_instruction_nodes(self, trace, positions):
        """Create instruction nodes with trace-based input/output pins."""
        flows = trace['flows']

        for pc in sorted(flows.keys()):
            flow = flows[pc]
            inst = flow['inst']
            pos = positions['instructions'].get(pc, [0, 0])
            theme_key = f"emitter_{inst.emitter.lower()}"

            label = f"PC{pc:02d}: {inst.emitter}"
            if inst.emitter == 'RM':
                label += f" D[{inst.mad}]"
            elif inst.emitter in ('RADD', 'RP') and inst.wm:
                label += f" →D[{inst.mad}]"

            with dpg.node(label=label, parent=self.editor_tag, pos=pos) as node_id:
                # === INPUT PINS ===

                # Emitter inputs
                if inst.emitter == 'RM':
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_QuadFilled
                    ) as attr_id:
                        dpg.add_text(f"D[{inst.mad}]")
                    self.attr_ids[f"inst_{pc}_dram_in"] = attr_id

                elif inst.emitter == 'RADD':
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input
                    ) as attr_id:
                        dpg.add_text("A")
                    self.attr_ids[f"inst_{pc}_a_in"] = attr_id

                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input
                    ) as attr_id:
                        dpg.add_text("B")
                    self.attr_ids[f"inst_{pc}_b_in"] = attr_id

                elif inst.emitter == 'RP':
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_CircleFilled
                    ) as attr_id:
                        dpg.add_text("MUL in")
                    self.attr_ids[f"inst_{pc}_mul_in"] = attr_id

                # WXY inputs: PHI and WF from pipeline
                if flow['wxy']:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_TriangleFilled
                    ) as attr_id:
                        dpg.add_text("PHI")
                    self.attr_ids[f"inst_{pc}_phi_in"] = attr_id

                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_TriangleFilled
                    ) as attr_id:
                        dpg.add_text("WF")
                    self.attr_ids[f"inst_{pc}_wf_in"] = attr_id

                # === STATIC: receiver summary ===
                receivers = []
                for flag in ['wa', 'wb', 'wm', 'wphi', 'wxy', 'clear_b', 'wwf', 'wacc']:
                    if getattr(inst, flag):
                        receivers.append(flag.upper())
                if inst.wsp:
                    receivers.append('WSP')
                recv_str = ", ".join(receivers)
                with dpg.node_attribute(attribute_type=dpg.mvNode_Attr_Static):
                    t = dpg.add_text(recv_str if recv_str else "NOP",
                                     color=(150, 150, 170))
                    self._bind_font(t, bold=False)

                # === OUTPUT PINS ===

                # PHI output (produced by WPHI)
                if 'PHI' in flow['produces']:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output,
                        shape=dpg.mvNode_PinShape_TriangleFilled
                    ) as attr_id:
                        if inst.wsp and inst.wphi:
                            dpg.add_text("PHI (int.sin)")
                        else:
                            dpg.add_text("PHI")
                    self.attr_ids[f"inst_{pc}_phi_out"] = attr_id

                # WF output (produced by WWF or WPHI+WSP)
                if 'WF' in flow['produces'] and not (inst.wphi and inst.wsp):
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output,
                        shape=dpg.mvNode_PinShape_TriangleFilled
                    ) as attr_id:
                        dpg.add_text("WF")
                    self.attr_ids[f"inst_{pc}_wf_out"] = attr_id

                # MUL output (produced by WXY)
                if 'MUL' in flow['produces']:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output,
                        shape=dpg.mvNode_PinShape_CircleFilled
                    ) as attr_id:
                        dpg.add_text("MUL")
                    self.attr_ids[f"inst_{pc}_mul_out"] = attr_id

                # MIX output (produced by WXY+WSP)
                if 'MIX' in flow['produces']:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output,
                        shape=dpg.mvNode_PinShape_QuadFilled
                    ) as attr_id:
                        dpg.add_text("MIX")
                    self.attr_ids[f"inst_{pc}_mix_out"] = attr_id

                # A output (produced by WA)
                if 'A' in flow['produces']:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output
                    ) as attr_id:
                        dpg.add_text("A")
                    self.attr_ids[f"inst_{pc}_a_out"] = attr_id

                # B output (produced by WB or clearB)
                if 'B' in flow['produces']:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output
                    ) as attr_id:
                        dpg.add_text("B")
                    self.attr_ids[f"inst_{pc}_b_out"] = attr_id

                # WM output (D-RAM writeback)
                if flow['wm_addr'] is not None:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output,
                        shape=dpg.mvNode_PinShape_QuadFilled
                    ) as attr_id:
                        dpg.add_text(f"WM D[{flow['wm_addr']}]")
                    self.attr_ids[f"inst_{pc}_wm_out"] = attr_id

            self._bind_font(node_id, bold=True)
            dpg.bind_item_theme(node_id, self.themes.get(theme_key))
            self.node_ids[f"inst_{pc}"] = node_id
            self._node_theme_keys[f"inst_{pc}"] = theme_key

    def _create_wacc_nodes(self, trace, positions):
        """Create separate accumulator nodes for instructions with WACC."""
        flows = trace['flows']
        wacc_positions = positions.get('wacc', {})

        for pc in sorted(flows.keys()):
            flow = flows[pc]
            if not flow['wacc']:
                continue

            wacc = flow['wacc']
            mul_pc = wacc['mul_source']
            mix_pc = wacc['mix_source']
            pos = wacc_positions.get(pc, [0, 0])

            with dpg.node(label=f"ACC @PC{pc:02d}",
                          parent=self.editor_tag, pos=pos) as node_id:
                # MUL input
                if mul_pc is not None:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_CircleFilled
                    ) as attr_id:
                        dpg.add_text(f"MUL (PC{mul_pc:02d})")
                    self.attr_ids[f"wacc_{pc}_mul_in"] = attr_id

                # MIX input
                if mix_pc is not None:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_QuadFilled
                    ) as attr_id:
                        dpg.add_text(f"MIX (PC{mix_pc:02d})")
                    self.attr_ids[f"wacc_{pc}_mix_in"] = attr_id

                # →ACC output
                with dpg.node_attribute(
                    attribute_type=dpg.mvNode_Attr_Output,
                    shape=dpg.mvNode_PinShape_CircleFilled
                ) as attr_id:
                    dpg.add_text("→ACC")
                self.attr_ids[f"wacc_{pc}_out"] = attr_id

            self._bind_font(node_id, bold=True)
            dpg.bind_item_theme(node_id, self.themes.get('wacc_acc'))
            self.node_ids[f"wacc_{pc}"] = node_id
            self._node_theme_keys[f"wacc_{pc}"] = 'wacc_acc'

    def _create_destination_nodes(self, trace, positions):
        """Create Audio Output and D-RAM writeback destination nodes."""
        flows = trace['flows']

        # WACC destination - one input pin per contributing instruction
        wacc_pcs = sorted(pc for pc, f in flows.items() if f['wacc'])
        if wacc_pcs:
            pos = positions['destinations'].get('WACC', [0, 0])
            with dpg.node(label="Audio Output",
                          parent=self.editor_tag, pos=pos) as node_id:
                for wacc_pc in wacc_pcs:
                    wacc_info = flows[wacc_pc]['wacc']
                    mul_pc = wacc_info['mul_source']
                    label = f"PC{wacc_pc:02d}"
                    if mul_pc is not None and mul_pc != wacc_pc:
                        label += f" (mul@{mul_pc})"
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Input,
                        shape=dpg.mvNode_PinShape_CircleFilled
                    ) as attr_id:
                        dpg.add_text(label)
                    self.attr_ids[f"dest_wacc_in_{wacc_pc}"] = attr_id

                with dpg.node_attribute(attribute_type=dpg.mvNode_Attr_Static):
                    t = dpg.add_text(f"{len(wacc_pcs)} contributions",
                                     color=(200, 100, 100))
                    self._bind_font(t, bold=False)
            self._bind_font(node_id, bold=True)
            dpg.bind_item_theme(node_id, self.themes.get('dest_wacc'))
            self.node_ids['dest_wacc'] = node_id
            self._node_theme_keys['dest_wacc'] = 'dest_wacc'

        # D-RAM writeback destinations
        dram_writes = trace['dram_writes']
        fb_info = self._persistence.get('iteration_feedback', {}) if self._persistence else {}
        for addr in sorted(dram_writes.keys()):
            write_pc = dram_writes[addr]
            key = f"WM_{addr}"
            pos = positions['destinations'].get(key, [0, 0])

            is_osc = addr in trace['oscillators']
            has_feedback = addr in fb_info
            role = "Oscillator" if is_osc else "State"

            with dpg.node(label=f"WM D[{addr}]: {role}",
                          parent=self.editor_tag, pos=pos) as node_id:
                with dpg.node_attribute(
                    attribute_type=dpg.mvNode_Attr_Input
                ) as attr_id:
                    dpg.add_text(f"from PC{write_pc:02d}")
                self.attr_ids[f"dest_wm_{addr}_in"] = attr_id

                # Feedback output pin (right side, feeds back to source node)
                if has_feedback:
                    with dpg.node_attribute(
                        attribute_type=dpg.mvNode_Attr_Output,
                        shape=dpg.mvNode_PinShape_CircleFilled
                    ) as attr_id:
                        t = dpg.add_text("\u2192D[" + str(addr) + "]",
                                         color=(210, 100, 180))
                        self._bind_font(t, bold=False)
                    self.attr_ids[f"dest_wm_{addr}_fb_out"] = attr_id

            self._bind_font(node_id, bold=True)
            dpg.bind_item_theme(node_id, self.themes.get('dest_writeback'))
            self.node_ids[f"dest_wm_{addr}"] = node_id
            self._node_theme_keys[f"dest_wm_{addr}"] = 'dest_writeback'

    def _create_links(self, trace):
        """Create all links based on trace flow provenance, with per-type colors."""
        flows = trace['flows']

        for pc in sorted(flows.keys()):
            flow = flows[pc]
            bus = flow['bus']

            # === EMITTER LINKS ===

            # RM: link from D-RAM source (blue)
            if bus[0] == 'DRAM':
                self._add_link(f"src_{bus[1]}_out", f"inst_{pc}_dram_in",
                               'link_dram')

            # RADD: link from A and B writers (green)
            elif bus[0] == 'RADD':
                a_pc, b_pc = bus[1], bus[2]
                if a_pc is not None:
                    self._add_link(f"inst_{a_pc}_a_out", f"inst_{pc}_a_in",
                                   'link_reg')
                if b_pc is not None:
                    self._add_link(f"inst_{b_pc}_b_out", f"inst_{pc}_b_in",
                                   'link_reg')

            # RP: link from mul_writer (orange)
            elif bus[0] == 'RP':
                mul_pc = bus[1]
                if mul_pc is not None:
                    self._add_link(f"inst_{mul_pc}_mul_out", f"inst_{pc}_mul_in",
                                   'link_mul')

            # === WXY PIPELINE LINKS ===
            if flow['wxy']:
                wxy = flow['wxy']
                # PHI pipeline (purple)
                phi_pc = wxy['phi_source']
                if phi_pc is not None:
                    self._add_link(f"inst_{phi_pc}_phi_out", f"inst_{pc}_phi_in",
                                   'link_phi')
                # WF pipeline (teal)
                wf_pc = wxy['wf_source']
                if wf_pc is not None:
                    if f"inst_{wf_pc}_wf_out" in self.attr_ids:
                        self._add_link(f"inst_{wf_pc}_wf_out", f"inst_{pc}_wf_in",
                                       'link_wf')
                    elif f"inst_{wf_pc}_phi_out" in self.attr_ids:
                        self._add_link(f"inst_{wf_pc}_phi_out", f"inst_{pc}_wf_in",
                                       'link_wf')

            # === WACC PIPELINE LINKS (routed through separate WACC nodes) ===
            if flow['wacc']:
                wacc = flow['wacc']

                # MUL → WACC node (orange)
                mul_pc = wacc['mul_source']
                if mul_pc is not None:
                    self._add_link(f"inst_{mul_pc}_mul_out", f"wacc_{pc}_mul_in",
                                   'link_mul')

                # MIX → WACC node (amber)
                mix_pc = wacc['mix_source']
                if mix_pc is not None:
                    self._add_link(f"inst_{mix_pc}_mix_out", f"wacc_{pc}_mix_in",
                                   'link_mix')

                # WACC node → Audio Output destination (red)
                self._add_link(f"wacc_{pc}_out", f"dest_wacc_in_{pc}",
                               'link_wacc')

            # === WM LINK (purple-blue) ===
            if flow['wm_addr'] is not None:
                self._add_link(f"inst_{pc}_wm_out", f"dest_wm_{flow['wm_addr']}_in",
                               'link_wm')

        # === FEEDBACK LINKS (WM dest → source, right-to-left) ===
        fb_info = self._persistence.get('iteration_feedback', {}) if self._persistence else {}
        for addr in fb_info:
            self._add_link(f"dest_wm_{addr}_fb_out", f"src_{addr}_fb_in",
                           'link_fb')

    @staticmethod
    def _attr_to_node_key(attr_key: str) -> str:
        """Extract the node key from an attribute key.

        src_0_out       → src_0
        inst_5_phi_out  → inst_5
        wacc_6_mul_in   → wacc_6
        dest_wacc_in_6  → dest_wacc
        dest_wm_1_in    → dest_wm_1
        """
        if attr_key.startswith('src_'):
            return f"src_{attr_key.split('_')[1]}"
        if attr_key.startswith('inst_'):
            return f"inst_{attr_key.split('_')[1]}"
        if attr_key.startswith('wacc_'):
            return f"wacc_{attr_key.split('_')[1]}"
        if attr_key.startswith('dest_wacc'):
            return 'dest_wacc'
        if attr_key.startswith('dest_wm_'):
            return f"dest_wm_{attr_key.split('_')[2]}"
        return attr_key

    def _add_link(self, src_key: str, dst_key: str, link_type: str = ''):
        """Add a link between two attributes if both exist."""
        if src_key in self.attr_ids and dst_key in self.attr_ids:
            link_id = dpg.add_node_link(
                self.attr_ids[src_key], self.attr_ids[dst_key],
                parent=self.editor_tag
            )
            self.link_ids.append(link_id)
            self._link_endpoints[link_id] = (
                self._attr_to_node_key(src_key),
                self._attr_to_node_key(dst_key)
            )
            if link_type:
                theme = self.themes.get(link_type)
                if theme:
                    dpg.bind_item_theme(link_id, theme)
                    self._link_theme_keys[link_id] = link_type

    # =================================================================
    # Disassembly & highlight
    # =================================================================

    def get_disassembly(self) -> List[Tuple[int, str, bool]]:
        """Return (pc, text, is_active) for all 32 instruction slots."""
        if not self._trace:
            return []

        flows = self._trace['flows']
        lines = []
        for pc in range(32):
            if pc in flows:
                flow = flows[pc]
                inst = flow['inst']
                lines.append((pc, self._format_instruction(pc, inst), True))
            else:
                lines.append((pc, f"{pc:02d}: FIN", False))
        return lines

    @staticmethod
    def _format_instruction(pc: int, inst) -> str:
        """Format one instruction for the disassembly pane."""
        emitter = inst.emitter
        addr_part = f"{pc:02d}: {emitter:4s}"

        if emitter == 'RM':
            operand = f" D[{inst.mad}]"
        elif emitter in ('RADD', 'RP') and inst.wm:
            operand = f" \u2192D[{inst.mad}]"
        else:
            operand = ""

        receivers = []
        for flag in ['wa', 'wb', 'wm', 'wphi', 'wxy', 'clear_b', 'wwf', 'wacc']:
            if getattr(inst, flag):
                receivers.append(flag.upper())
        if inst.wsp:
            receivers.append('WSP')

        recv_str = ",".join(receivers)
        return f"{addr_part}{operand:8s} {recv_str}"

    def highlight_pc(self, pc: int):
        """Highlight the instruction node at *pc* and its direct neighbours."""
        self.clear_highlight()

        if not self._trace:
            return
        flows = self._trace['flows']
        if pc not in flows:
            return

        flow = flows[pc]
        keys = [f"inst_{pc}"]

        # DRAM source
        if flow['bus'][0] == 'DRAM':
            keys.append(f"src_{flow['bus'][1]}")

        # WACC accumulator node
        if flow['wacc']:
            keys.append(f"wacc_{pc}")

        # WM writeback destination
        if flow['wm_addr'] is not None:
            keys.append(f"dest_wm_{flow['wm_addr']}")

        for key in keys:
            if key in self.node_ids and key in self._node_theme_keys:
                theme_key = self._node_theme_keys[key]
                hl_theme = self.themes.get(f"{theme_key}_hl")
                if hl_theme:
                    dpg.bind_item_theme(self.node_ids[key], hl_theme)
                    self._highlighted.add(key)

        # Highlight adjacent links
        hl_keys = self._highlighted
        link_hl = self.themes.get('link_hl')
        if link_hl:
            for link_id, (src_node, dst_node) in self._link_endpoints.items():
                if src_node in hl_keys or dst_node in hl_keys:
                    dpg.bind_item_theme(link_id, link_hl)
                    self._highlighted_links.add(link_id)

    def clear_highlight(self):
        """Restore all highlighted nodes and links to their original themes."""
        for key in list(self._highlighted):
            if key in self.node_ids and key in self._node_theme_keys:
                theme_key = self._node_theme_keys[key]
                original = self.themes.get(theme_key)
                if original:
                    dpg.bind_item_theme(self.node_ids[key], original)
        self._highlighted.clear()

        for link_id in self._highlighted_links:
            if dpg.does_item_exist(link_id):
                # Restore original link theme (or clear if none)
                orig_key = self._link_theme_keys.get(link_id)
                if orig_key:
                    dpg.bind_item_theme(link_id, self.themes.get(orig_key))
                else:
                    dpg.bind_item_theme(link_id, 0)
        self._highlighted_links.clear()
