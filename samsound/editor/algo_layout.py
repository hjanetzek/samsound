"""
Graph layout engines for the SAM8905 algorithm node editor.

Provides a pluggable interface for computing node positions from
trace_instruction_flow() output. The layout engine only needs to
return a positions dict matching the AlgoNodeGraph format:

    {
        'sources':      {addr: [x, y], ...},
        'instructions': {pc: [x, y], ...},
        'destinations': {'WACC': [x, y], 'WM_3': [x, y], ...},
    }
"""

import json
from typing import Dict, List, Any, Tuple


def estimate_node_height(flow: Dict[str, Any]) -> int:
    """Estimate instruction node height in lines (title + pins + static)."""
    inst = flow['inst']
    lines = 1  # title bar

    # Input pins
    if inst.emitter == 'RM':
        lines += 1
    elif inst.emitter == 'RADD':
        lines += 2  # A + B
    elif inst.emitter == 'RP':
        lines += 1
    if flow['wxy']:
        lines += 2  # PHI + WF

    lines += 1  # static receiver text

    # Output pins
    lines += len(flow['produces'])
    if flow['wm_addr'] is not None:
        lines += 1

    return lines


def _build_edges(trace: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Extract graph edges from trace (same logic as _create_links)."""
    flows = trace['flows']
    edges = []

    for pc in sorted(flows.keys()):
        flow = flows[pc]
        bus = flow['bus']

        # Emitter links
        if bus[0] == 'DRAM':
            edges.append((f"src_{bus[1]}", f"inst_{pc}"))
        elif bus[0] == 'RADD':
            if bus[1] is not None:
                edges.append((f"inst_{bus[1]}", f"inst_{pc}"))
            if bus[2] is not None:
                edges.append((f"inst_{bus[2]}", f"inst_{pc}"))
        elif bus[0] == 'RP':
            if bus[1] is not None:
                edges.append((f"inst_{bus[1]}", f"inst_{pc}"))

        # WXY pipeline
        if flow['wxy']:
            wxy = flow['wxy']
            if wxy['phi_source'] is not None:
                edges.append((f"inst_{wxy['phi_source']}", f"inst_{pc}"))
            if wxy['wf_source'] is not None:
                edges.append((f"inst_{wxy['wf_source']}", f"inst_{pc}"))

        # WACC pipeline → separate accumulator node
        if flow['wacc']:
            wacc = flow['wacc']
            if wacc['mul_source'] is not None:
                edges.append((f"inst_{wacc['mul_source']}", f"wacc_{pc}"))
            if wacc['mix_source'] is not None:
                edges.append((f"inst_{wacc['mix_source']}", f"wacc_{pc}"))
            edges.append((f"wacc_{pc}", "dest_wacc"))

        # WM writeback
        if flow['wm_addr'] is not None:
            edges.append((f"inst_{pc}", f"dest_wm_{flow['wm_addr']}"))

    return edges


# =========================================================================
# Graphviz dot layout engine
# =========================================================================

def _parse_graphviz_positions(raw_json: bytes, scale: float) -> Dict[str, Any]:
    """Parse graphviz JSON output into positions dict."""
    layout = json.loads(raw_json)

    # Graphviz JSON: objects[].name, objects[].pos = "x,y" (in points)
    # Y axis is inverted (graphviz 0,0 is bottom-left, we want top-left)
    bb = layout.get('bb', '0,0,0,0').split(',')
    graph_height = float(bb[3]) if len(bb) >= 4 else 1000

    source_positions = {}
    inst_positions = {}
    wacc_positions = {}
    dest_positions = {}

    for obj in layout.get('objects', []):
        name = obj.get('name', '')
        pos_str = obj.get('pos', '')
        if not name or not pos_str:
            continue
        parts = pos_str.split(',')
        px = int(float(parts[0]) * scale)
        py = int((graph_height - float(parts[1])) * scale)
        pos = [px, py]

        if name.startswith('src_'):
            source_positions[int(name.split('_')[1])] = pos
        elif name.startswith('inst_'):
            inst_positions[int(name.split('_')[1])] = pos
        elif name.startswith('wacc_'):
            wacc_positions[int(name.split('_')[1])] = pos
        elif name == 'dest_wacc':
            dest_positions['WACC'] = pos
        elif name.startswith('dest_wm_'):
            dest_positions[f"WM_{name.split('_')[2]}"] = pos

    return {
        'sources': source_positions,
        'instructions': inst_positions,
        'wacc': wacc_positions,
        'destinations': dest_positions,
    }


def _build_graphviz_graph(trace: Dict[str, Any], compact: bool = False):
    """Build a graphviz Digraph from trace data.

    Args:
        trace: Output from trace_instruction_flow()
        compact: If True, source nodes float freely near their consumers.
                 If False, sources are grouped in a left column.
    """
    import graphviz

    flows = trace['flows']
    dram_reads = trace['dram_reads']
    dram_writes = trace['dram_writes']

    line_h = 0.35  # inches per line in a node

    g = graphviz.Digraph(format='json', engine='dot')
    g.attr(rankdir='LR', nodesep='0.4', ranksep='1.0', dpi='72')

    # --- Source nodes ---
    if compact:
        # Free-floating: dot places each source near its consumer
        for addr in sorted(dram_reads.keys()):
            g.node(f"src_{addr}", label=f"D[{addr}]",
                   shape='box', width='1.2', height=str(3 * line_h))
    else:
        # Grouped column
        with g.subgraph(name='cluster_sources') as s:
            s.attr(rank='same', style='invis')
            for addr in sorted(dram_reads.keys()):
                s.node(f"src_{addr}", label=f"D[{addr}]",
                       shape='box', width='1.4', height=str(3 * line_h))

    # --- Instruction nodes ---
    for pc in sorted(flows.keys()):
        flow = flows[pc]
        inst = flow['inst']
        n_lines = estimate_node_height(flow)
        h = n_lines * line_h
        w = 1.6 if inst.emitter in ('RADD', 'RP') else 1.4
        g.node(f"inst_{pc}", label=f"PC{pc:02d}:{inst.emitter}",
               shape='box', width=str(w), height=str(h))

    # --- Accumulator nodes (WACC, between instructions and destinations) ---
    wacc_pcs = sorted(pc for pc, f in flows.items() if f['wacc'])
    for pc in wacc_pcs:
        g.node(f"wacc_{pc}", label=f"ACC @PC{pc:02d}",
               shape='box', width='1.3', height=str(3 * line_h))

    # --- Destination nodes ---
    if compact:
        # Free-floating: dot places each destination near its producer
        if wacc_pcs:
            h = (len(wacc_pcs) + 2) * line_h
            g.node('dest_wacc', label='Audio Output',
                   shape='box', width='1.6', height=str(h))
        for addr in sorted(dram_writes.keys()):
            g.node(f"dest_wm_{addr}", label=f"WM D[{addr}]",
                   shape='box', width='1.4', height=str(2 * line_h))
    else:
        # Grouped column
        with g.subgraph(name='cluster_destinations') as s:
            s.attr(rank='same', style='invis')
            if wacc_pcs:
                h = (len(wacc_pcs) + 2) * line_h
                s.node('dest_wacc', label='Audio Output',
                       shape='box', width='1.6', height=str(h))
            for addr in sorted(dram_writes.keys()):
                s.node(f"dest_wm_{addr}", label=f"WM D[{addr}]",
                       shape='box', width='1.4', height=str(2 * line_h))

    # --- Invisible ordering edges: prefer instructions sorted by PC top-to-bottom.
    #     constraint=false prevents these from forcing separate ranks (columns).
    sorted_pcs = sorted(flows.keys())
    for i in range(len(sorted_pcs) - 1):
        g.edge(f"inst_{sorted_pcs[i]}", f"inst_{sorted_pcs[i+1]}",
               style='invis', constraint='false')

    # --- Edges ---
    edges = _build_edges(trace)
    seen = set()
    for src, dst in edges:
        if (src, dst) not in seen:
            seen.add((src, dst))
            g.edge(src, dst)

    return g


def layout_graphviz(trace: Dict[str, Any], scale: float = 2.0) -> Dict[str, Any]:
    """Layered left-to-right layout. Sources grouped in left column."""
    g = _build_graphviz_graph(trace, compact=False)
    return _parse_graphviz_positions(g.pipe(format='json'), scale)


def layout_graphviz_compact(trace: Dict[str, Any], scale: float = 2.0) -> Dict[str, Any]:
    """Compact layout. Source nodes placed near their consuming instructions."""
    g = _build_graphviz_graph(trace, compact=True)
    return _parse_graphviz_positions(g.pipe(format='json'), scale)


# =========================================================================
# Simple column layout (fallback, no external dependencies)
# =========================================================================

def layout_columns(trace: Dict[str, Any], scale: float = 2.0) -> Dict[str, Any]:
    """Simple 3-column layout with vertical overlap resolution. No dependencies.

    This is the original layout algorithm used before graphviz integration.
    """
    col_left_x = 50
    col_center_x = 350
    col_right_x = 650
    node_spacing_y = 70
    initial_y = 30

    def sc(v):
        return int(v * scale)

    def resolve_y(target_y, used_ys, min_gap):
        for _ in range(50):
            overlap = False
            for uy in used_ys:
                if abs(target_y - uy) < min_gap:
                    overlap = True
                    target_y = uy + min_gap
                    break
            if not overlap:
                return target_y
        return target_y

    flows = trace['flows']
    active_pcs = sorted(flows.keys())

    # Instruction positions (center)
    inst_positions = {}
    for i, pc in enumerate(active_pcs):
        inst_positions[pc] = [sc(col_center_x), sc(initial_y + i * node_spacing_y)]

    # Source positions (left)
    source_positions = {}
    dram_reads = trace['dram_reads']
    used_y = []
    for addr in sorted(dram_reads.keys()):
        first_read_pc = min(dram_reads[addr])
        if first_read_pc in inst_positions:
            target_y = inst_positions[first_read_pc][1]
        else:
            target_y = sc(initial_y + addr * node_spacing_y)
        target_y = resolve_y(target_y, used_y, sc(node_spacing_y))
        used_y.append(target_y)
        source_positions[addr] = [sc(col_left_x), target_y]

    # WACC accumulator positions (between center and right)
    col_wacc_x = 520
    wacc_positions = {}
    wacc_used_y = []
    wacc_pcs = sorted(pc for pc, f in flows.items() if f['wacc'])
    for pc in wacc_pcs:
        if pc in inst_positions:
            y = inst_positions[pc][1]
        else:
            y = sc(initial_y)
        y = resolve_y(y, wacc_used_y, sc(node_spacing_y))
        wacc_used_y.append(y)
        wacc_positions[pc] = [sc(col_wacc_x), y]

    # Destination positions (right)
    dest_positions = {}
    dest_used_y = []

    if wacc_pcs:
        first_wacc_pc = min(wacc_pcs)
        y = wacc_positions.get(first_wacc_pc, [0, sc(initial_y)])[1]
        y = resolve_y(y, dest_used_y, sc(node_spacing_y))
        dest_used_y.append(y)
        dest_positions['WACC'] = [sc(col_right_x), y]

    dram_writes = trace['dram_writes']
    for addr in sorted(dram_writes.keys()):
        write_pc = dram_writes[addr]
        if write_pc in inst_positions:
            y = inst_positions[write_pc][1]
        else:
            y = sc(initial_y + 200 + addr * node_spacing_y)
        y = resolve_y(y, dest_used_y, sc(node_spacing_y))
        dest_used_y.append(y)
        dest_positions[f"WM_{addr}"] = [sc(col_right_x), y]

    return {
        'sources': source_positions,
        'instructions': inst_positions,
        'wacc': wacc_positions,
        'destinations': dest_positions,
    }
