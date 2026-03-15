#!/usr/bin/env python3
"""
SAM8905 Algorithm Analysis Module

Provides back-tracking dataflow analysis for SAM8905 A-RAM algorithms.
Used to analyze signal flow, identify oscillators, filter states, and
modulation chains.

Key concepts:
- Final destinations (outputs): WACC (audio out), WSP (routing/output)
- Intermediate storage: WM (writes to D-RAM, persists to next iteration)
- Oscillators: D-RAM addresses with WPHI flag (phase accumulators)
- Iteration feedback: Addresses read before write (use previous cycle's value)
"""

from typing import Dict, List, Set, Tuple, Optional, Any
from .aram_decoder import decode_instruction, DecodedInstruction


def backtrack_dataflow(words: List[int]) -> Dict[str, Any]:
    """
    Back-tracking dataflow analysis for SAM8905 algorithms.

    Traces signal flow by tracking register sources through execution,
    identifying oscillators, waveform reads, and output contributions.

    Args:
        words: List of 32 15-bit A-RAM instruction words

    Returns:
        dict with:
        - 'dependencies': Per-instruction dependency info
        - 'outputs': List of (pc, type, sources) for output instructions
        - 'dram_writes': {addr: (pc, sources)} for last write to each D-RAM
        - 'oscillators': Set of D-RAM addresses that are phase accumulators
        - 'wf_reads': Set of D-RAM addresses used for waveform lookup
    """
    reg_source = {'A': None, 'B': None, 'X': None, 'Y': None}

    dependencies = {}
    outputs = []
    dram_writes = {}
    oscillators = set()
    wf_reads = set()

    for pc, raw in enumerate(words):
        if raw == 0x7FFF:
            continue

        inst = decode_instruction(raw)

        deps = {
            'pc': pc,
            'raw': raw,
            'inst': inst,
            'A_from': reg_source['A'],
            'B_from': reg_source['B'],
            'X_from': reg_source['X'],
        }

        is_rm = (inst.emitter == 'RM')
        is_radd = (inst.emitter == 'RADD')
        is_rp = (inst.emitter == 'RP')
        is_rsp = (inst.emitter == 'RSP')

        # Track oscillators: ANY instruction with WPHI indicates phase accumulator
        if inst.wphi:
            if is_rm or (is_radd and inst.wm):
                oscillators.add(inst.mad)

        # Track waveform reads
        if inst.wwf and is_rm:
            wf_reads.add(inst.mad)

        # Process register loads
        if is_rm:
            source = ('DRAM', inst.mad)
            if inst.wa:
                reg_source['A'] = source
            if inst.wb:
                reg_source['B'] = source
            if inst.wwf:
                reg_source['X'] = ('WF', inst.mad)
            if inst.wxy:
                reg_source['Y'] = source

        elif is_rp:
            source = ('PHI', None)
            if inst.wa:
                reg_source['A'] = source
            if inst.wb:
                reg_source['B'] = source
            if inst.wxy:
                reg_source['Y'] = ('PHI', None)

        elif is_rsp:
            source = ('SP', None)
            if inst.wa:
                reg_source['A'] = source
            if inst.wb:
                reg_source['B'] = source

        elif is_radd:
            result_sources = {
                'A': deps['A_from'],
                'B': deps['B_from'],
                'X': deps['X_from'],
            }
            deps['radd_sources'] = result_sources

            result_targets = []

            if inst.wm:
                result_targets.append(('DRAM', inst.mad))
                dram_writes[inst.mad] = (pc, result_sources)

            if inst.wphi:
                result_targets.append(('PHI', inst.mad if inst.wm else None))

            # FINAL DESTINATIONS (outputs)
            if inst.wacc:
                result_targets.append(('ACC', None))
                outputs.append((pc, 'WACC', result_sources))

            if inst.wsp:
                result_targets.append(('SP', None))
                outputs.append((pc, 'WSP', result_sources))

            if inst.wxy:
                reg_source['Y'] = ('RADD', pc)

            deps['result_targets'] = result_targets

        dependencies[pc] = deps

    return {
        'dependencies': dependencies,
        'outputs': outputs,
        'dram_writes': dram_writes,
        'oscillators': oscillators,
        'wf_reads': wf_reads,
    }


def trace_contributors(analysis: Dict, source: Optional[Tuple],
                       visited: Optional[Set] = None, depth: int = 0) -> Set[Tuple]:
    """
    Recursively trace what D-RAM addresses contribute to a source.

    Args:
        analysis: Result from backtrack_dataflow()
        source: Source tuple like ('DRAM', addr) or ('PHI', None)
        visited: Set of already-visited sources (for cycle detection)
        depth: Current recursion depth

    Returns:
        Set of (addr_or_name, role) tuples describing contributors
    """
    if visited is None:
        visited = set()

    if depth > 20 or source is None:
        return set()

    contributors = set()
    src_type, src_val = source

    if src_type == 'DRAM':
        contributors.add((src_val, 'direct'))

        if src_val in analysis['dram_writes']:
            pc, radd_sources = analysis['dram_writes'][src_val]
            key = ('DRAM', src_val)
            if key not in visited:
                visited.add(key)
                for reg, reg_src in radd_sources.items():
                    if reg_src:
                        contributors.update(trace_contributors(analysis, reg_src, visited, depth+1))

    elif src_type == 'WF':
        contributors.add((src_val, 'wf_index'))

    elif src_type == 'PHI':
        contributors.add(('PHI', 'phase'))

    elif src_type == 'SP':
        contributors.add(('SP', 'special'))

    elif src_type == 'RADD':
        if src_val in analysis['dependencies']:
            deps = analysis['dependencies'][src_val]
            if 'radd_sources' in deps:
                for reg, reg_src in deps['radd_sources'].items():
                    if reg_src:
                        contributors.update(trace_contributors(analysis, reg_src, visited, depth+1))

    return contributors


def analyze_persistence(words: List[int]) -> Dict[str, Any]:
    """
    Track what persists between iterations and what's available for slot chaining.

    Args:
        words: List of 32 15-bit A-RAM instruction words

    Returns:
        dict with:
        - 'last_wm': {addr: (pc, sources)} - last write to each D-RAM address
        - 'final_regs': {'A': source, 'B': source, ...} - final register state
        - 'iteration_feedback': {addr: 'uses_previous'|'intra_iteration'}
        - 'all_wm': {addr: [(pc, sources), ...]} - all writes
        - 'all_reads': {addr: [pc, ...]} - all reads
    """
    reg_source = {'A': None, 'B': None, 'X': None, 'Y': None}
    all_wm = {}
    all_reads = {}

    for pc, raw in enumerate(words):
        if raw == 0x7FFF:
            continue

        inst = decode_instruction(raw)

        is_rm = (inst.emitter == 'RM')
        is_radd = (inst.emitter == 'RADD')
        is_rp = (inst.emitter == 'RP')
        is_rsp = (inst.emitter == 'RSP')

        # Track reads
        if is_rm:
            addr = inst.mad
            if addr not in all_reads:
                all_reads[addr] = []
            all_reads[addr].append(pc)

            source = ('DRAM', addr)
            if inst.wa:
                reg_source['A'] = source
            if inst.wb:
                reg_source['B'] = source
            if inst.wwf:
                reg_source['X'] = ('WF', addr)
            if inst.wxy:
                reg_source['Y'] = source

        elif is_rp:
            source = ('PHI', None)
            if inst.wa:
                reg_source['A'] = source
            if inst.wb:
                reg_source['B'] = source

        elif is_rsp:
            source = ('SP', None)
            if inst.wa:
                reg_source['A'] = source
            if inst.wb:
                reg_source['B'] = source

        elif is_radd:
            if inst.wm:
                addr = inst.mad
                sources = {
                    'A': reg_source['A'],
                    'B': reg_source['B'],
                    'X': reg_source['X'],
                }
                if addr not in all_wm:
                    all_wm[addr] = []
                all_wm[addr].append((pc, sources))

            if inst.wxy:
                reg_source['Y'] = ('RADD', pc)

    # Last WM per address
    last_wm = {}
    for addr, writes in all_wm.items():
        last_wm[addr] = writes[-1]

    # Identify iteration feedback
    iteration_feedback = {}
    for addr in last_wm:
        if addr in all_reads:
            write_pcs = [pc for pc, _ in all_wm[addr]]
            read_pcs = all_reads[addr]

            first_write = min(write_pcs)
            first_read = min(read_pcs) if read_pcs else 999

            if first_read < first_write:
                iteration_feedback[addr] = 'uses_previous'
            else:
                iteration_feedback[addr] = 'intra_iteration'

    return {
        'last_wm': last_wm,
        'final_regs': reg_source.copy(),
        'iteration_feedback': iteration_feedback,
        'all_wm': all_wm,
        'all_reads': all_reads,
    }


def trace_instruction_flow(words: List[int]) -> Dict[str, Any]:
    """
    Trace-based dataflow analysis mirroring the SAM8905 interpreter execution model.

    Walks instructions in program order, tracking register provenance (which PC
    last wrote each register/state). This captures the full signal pipeline
    including PHI/WF → WXY waveform lookup, MUL/MIX → WACC accumulation,
    and A/B → RADD addition.

    Receiver processing order within one instruction (matching hardware):
    WA(7) → WB(6) → WM(5) → WPHI(4) → WXY(3) → clearB(2) → WWF(1) → WACC(0)

    Args:
        words: List of 32 (or more) 15-bit A-RAM instruction words

    Returns:
        dict with:
        - 'flows': {pc: flow_dict} per active instruction
        - 'oscillators': set of D-RAM addresses with WPHI (phase accumulators)
        - 'wf_reads': set of D-RAM addresses used for WWF
        - 'dram_reads': {addr: [pc, ...]} all D-RAM read accesses
        - 'dram_writes': {addr: pc} last WM write per address
    """
    # Register provenance: which PC last wrote each register/state
    phi_writer = None   # PC that last set PHI (via WPHI)
    wf_writer = None    # PC that last set WF (via WWF or WPHI+WSP)
    mul_writer = None   # PC that last did WXY (produced mul_result)
    mix_writer = None   # PC that last did WXY+WSP (set mix attenuation)
    a_writer = None     # PC that last set A (via WA)
    b_writer = None     # PC that last set B (via WB or clearB)

    flows = {}
    oscillators = set()
    wf_reads = set()
    dram_reads = {}
    dram_writes = {}

    for pc, raw in enumerate(words):
        if raw == 0x7FFF:
            continue

        inst = decode_instruction(raw)

        flow = {
            'pc': pc,
            'raw': raw,
            'inst': inst,
            'bus': None,          # Emitter: what goes on the bus
            'wxy': None,          # WXY operation info (if active)
            'wacc': None,         # WACC operation info (if active)
            'produces': set(),    # Register outputs: PHI, WF, MUL, MIX, A, B
            'wm_addr': None,      # D-RAM write address (if WM active)
        }

        # === EMITTER: what goes on the bus ===
        if inst.emitter == 'RM':
            flow['bus'] = ('DRAM', inst.mad)
            dram_reads.setdefault(inst.mad, []).append(pc)
        elif inst.emitter == 'RADD':
            flow['bus'] = ('RADD', a_writer, b_writer)
        elif inst.emitter == 'RP':
            flow['bus'] = ('RP', mul_writer)
        elif inst.emitter == 'RSP':
            flow['bus'] = ('RSP', None)

        # === RECEIVERS (processed in bit order matching interpreter) ===

        # WA (bit 7) - loads A from bus
        if inst.wa:
            flow['produces'].add('A')
            a_writer = pc

        # WB (bit 6) - loads B from bus
        if inst.wb:
            flow['produces'].add('B')
            b_writer = pc

        # WM (bit 5) - writes bus to D-RAM
        if inst.wm:
            flow['wm_addr'] = inst.mad
            dram_writes[inst.mad] = pc

        # WPHI (bit 4) - sets PHI from bus, WSP forces WF=0x100
        if inst.wphi:
            flow['produces'].add('PHI')
            phi_writer = pc
            if inst.wsp:
                flow['produces'].add('WF')
                wf_writer = pc
            # Track oscillators: WPHI on RM or RADD+WM
            if inst.emitter == 'RM' or (inst.emitter == 'RADD' and inst.wm):
                oscillators.add(inst.mad)

        # WXY (bit 3) - reads waveform, multiplies
        # X = waveform(WF, PHI, MAD), Y = bus[18:7], mul = X*Y
        # Note: WPHI was already processed, so phi_writer may be current pc
        if inst.wxy:
            flow['wxy'] = {
                'phi_source': phi_writer,
                'wf_source': wf_writer,
                'sets_mix': inst.wsp,
            }
            flow['produces'].add('MUL')
            mul_writer = pc
            if inst.wsp:
                flow['produces'].add('MIX')
                mix_writer = pc

        # clearB (bit 2) - clears B register
        if inst.clear_b:
            flow['produces'].add('B')
            b_writer = pc

        # WWF (bit 1) - sets WF from bus
        # Note: processed AFTER WXY, so this WF is for the NEXT WXY
        if inst.wwf:
            flow['produces'].add('WF')
            wf_writer = pc
            if inst.emitter == 'RM':
                wf_reads.add(inst.mad)

        # WACC (bit 0) - accumulates mul_result * mix_attenuation
        # Note: processed AFTER WXY, so if WXY is on same instruction,
        # mul_writer is already updated to current pc
        if inst.wacc:
            flow['wacc'] = {
                'mul_source': mul_writer,
                'mix_source': mix_writer,
            }

        flows[pc] = flow

    return {
        'flows': flows,
        'oscillators': oscillators,
        'wf_reads': wf_reads,
        'dram_reads': dram_reads,
        'dram_writes': dram_writes,
    }


def classify_algorithm(words: List[int]) -> Tuple[str, int, int, List[str], Dict]:
    """
    Classify an algorithm based on back-tracking analysis.

    Args:
        words: List of 32 15-bit A-RAM instruction words

    Returns:
        Tuple of (category, n_osc, n_wf, topology_list, analysis_dict)

        Categories:
        - ORGAN: 5+ oscillators
        - FM4: 4 oscillators
        - FM3: 3 oscillators
        - FM2: 2 oscillators, no waveform
        - FM2+WF: 2 oscillators with waveform
        - FB: 1 oscillator (feedback)
        - SAMPLING: waveforms without oscillators
        - OTHER: unclassified
    """
    analysis = backtrack_dataflow(words)

    n_osc = len(analysis['oscillators'])
    n_wf = len(analysis['wf_reads'])

    # Build modulation chains
    mod_chains = {}
    for osc_addr in analysis['oscillators']:
        if osc_addr in analysis['dram_writes']:
            pc, sources = analysis['dram_writes'][osc_addr]
            mods = set()
            for reg, src in sources.items():
                if src and src[0] == 'DRAM' and src[1] != osc_addr:
                    mods.add(src[1])
            mod_chains[osc_addr] = mods

    # Build topology strings
    topology = []
    for osc, mods in sorted(mod_chains.items()):
        if mods:
            topology.append(f"D{osc}<-{','.join(f'D{m}' for m in sorted(mods))}")
        else:
            topology.append(f"D{osc}")

    # Classify
    if n_osc >= 5:
        cat = 'ORGAN'
    elif n_osc == 4:
        cat = 'FM4'
    elif n_osc == 3:
        cat = 'FM3'
    elif n_osc == 2:
        cat = 'FM2+WF' if n_wf > 0 else 'FM2'
    elif n_osc == 1:
        cat = 'FB'
    elif n_wf >= 2:
        cat = 'SAMPLING'
    else:
        cat = 'OTHER'

    return cat, n_osc, n_wf, topology, analysis


def format_source(src: Optional[Tuple]) -> str:
    """Format a source tuple for display."""
    if src is None:
        return '-'
    if src[0] == 'DRAM':
        return f"D{src[1]}"
    elif src[0] == 'PHI':
        return 'PHI'
    elif src[0] == 'WF':
        return f"WF[D{src[1]}]"
    elif src[0] == 'SP':
        return 'SP'
    elif src[0] == 'RADD':
        return f"RADD@{src[1]}"
    return '?'


def print_algorithm_topology(algo_addr: str, words: List[int],
                             programs: Optional[List[Dict]] = None):
    """
    Print detailed signal flow topology for an algorithm.

    Args:
        algo_addr: Algorithm address as hex string (e.g., '2D43')
        words: List of 32 15-bit A-RAM instruction words
        programs: Optional list of program dicts using this algorithm
    """
    analysis = backtrack_dataflow(words)

    prog_names = []
    if programs:
        prog_names = [p['name'] for p in programs[:4]]

    print(f"\n{'═' * 90}")
    print(f"Algorithm 0x{algo_addr} - {', '.join(prog_names) if prog_names else '(no programs)'}")
    print(f"{'═' * 90}")

    # Oscillators with modulation
    print(f"\n┌─ OSCILLATORS (phase accumulators):")
    oscillators = sorted(analysis['oscillators'])
    for osc in oscillators:
        if osc in analysis['dram_writes']:
            pc, sources = analysis['dram_writes'][osc]
            mods = []
            for reg, src in sources.items():
                if src and src[0] == 'DRAM' and src[1] != osc:
                    mods.append(f"D{src[1]}({reg})")
                elif src and src[0] == 'PHI':
                    mods.append(f"PHI({reg})")
            if mods:
                print(f"│  D{osc:2d} ← modulated by: {', '.join(mods)}")
            else:
                print(f"│  D{osc:2d} ← (self-feedback/constant)")
        else:
            print(f"│  D{osc:2d} ← (read-only parameter)")

    # Waveform reads
    wf_reads = sorted(analysis['wf_reads'])
    if wf_reads:
        print(f"│")
        print(f"├─ WAVEFORM READS:")
        for wf in wf_reads:
            print(f"│  D{wf:2d} → waveform lookup")

    # Outputs
    print(f"│")
    print(f"└─ OUTPUTS ({len(analysis['outputs'])} destination writes):")

    wacc_count = sum(1 for pc, t, s in analysis['outputs'] if t == 'WACC')
    wsp_count = sum(1 for pc, t, s in analysis['outputs'] if t == 'WSP')

    print(f"   WACC: {wacc_count} writes (audio output)")
    print(f"   WSP:  {wsp_count} writes (routing/output)")


def print_persistence_analysis(algo_addr: str, words: List[int],
                               programs: Optional[List[Dict]] = None):
    """
    Print detailed persistence analysis for an algorithm.

    Args:
        algo_addr: Algorithm address as hex string
        words: List of 32 15-bit A-RAM instruction words
        programs: Optional list of program dicts using this algorithm
    """
    analysis = analyze_persistence(words)
    df_analysis = backtrack_dataflow(words)

    prog_names = []
    if programs:
        prog_names = [p['name'] for p in programs[:3]]

    print(f"\n{'═' * 95}")
    print(f"Algorithm 0x{algo_addr} - {', '.join(prog_names) if prog_names else '(no programs)'}")
    print(f"{'═' * 95}")

    oscillators = sorted(df_analysis['oscillators'])
    print(f"\nOscillators: D{oscillators}")

    print(f"\n┌─ PERSISTENT STATE (last WM per D-RAM address):")

    for addr in sorted(analysis['last_wm'].keys()):
        pc, sources = analysis['last_wm'][addr]

        is_osc = addr in oscillators
        feedback_type = analysis['iteration_feedback'].get(addr, 'write_only')

        src_parts = []
        for reg, src in sources.items():
            if src:
                src_parts.append(f"{reg}={format_source(src)}")

        role = "OSC" if is_osc else "STATE"
        fb = "←prev" if feedback_type == 'uses_previous' else ""

        print(f"│  D{addr:2d} [{role:5s}] pc={pc:2d} {fb:6s} := {', '.join(src_parts)}")

    print(f"│")
    print(f"├─ FINAL REGISTERS (available for slot chaining):")
    for reg, src in analysis['final_regs'].items():
        print(f"│  {reg} = {format_source(src)}")

    prev_fb = [a for a, t in analysis['iteration_feedback'].items() if t == 'uses_previous']
    if prev_fb:
        print(f"│")
        print(f"└─ ITERATION FEEDBACK (reads previous cycle's value):")
        for addr in sorted(prev_fb):
            print(f"   D{addr} - read before write (uses n-1 value)")
    else:
        print(f"│")
        print(f"└─ No iteration feedback detected")


def analyze_all_algorithms(algorithms: Dict[str, List[int]],
                          programs_by_algo: Optional[Dict] = None) -> Dict[str, Dict]:
    """
    Run full analysis on all algorithms.

    Args:
        algorithms: Dict of {addr_hex: [words]}
        programs_by_algo: Optional dict of {addr_hex: [program_dicts]}

    Returns:
        Dict of {addr_hex: analysis_result} with classification and analysis
    """
    results = {}

    for algo_addr, words in algorithms.items():
        cat, n_osc, n_wf, topology, df_analysis = classify_algorithm(words)
        persist = analyze_persistence(words)

        n_progs = 0
        if programs_by_algo and algo_addr in programs_by_algo:
            n_progs = len(programs_by_algo[algo_addr])

        # Non-oscillator persistent state
        state_addrs = [a for a in persist['last_wm'].keys()
                       if a not in df_analysis['oscillators']]

        results[algo_addr] = {
            'category': cat,
            'n_osc': n_osc,
            'n_wf': n_wf,
            'n_progs': n_progs,
            'topology': topology,
            'oscillators': sorted(df_analysis['oscillators']),
            'state_vars': sorted(state_addrs),
            'n_outputs': len(df_analysis['outputs']),
            'final_regs': persist['final_regs'],
            'iteration_feedback': [a for a, t in persist['iteration_feedback'].items()
                                   if t == 'uses_previous'],
            'dataflow': df_analysis,
            'persistence': persist,
        }

    return results


def print_analysis_summary(results: Dict[str, Dict], title: str = "Algorithm Analysis"):
    """
    Print summary table of all analyzed algorithms.

    Args:
        results: Output from analyze_all_algorithms()
        title: Title for the summary
    """
    print("=" * 110)
    print(title)
    print("=" * 110)
    print(f"\n{'#':<3} {'Addr':<7} {'Cat':<10} {'OSC':<4} {'WF':<3} {'Out':<4} {'Topology':<40} {'Progs'}")
    print("-" * 110)

    for i, (addr, info) in enumerate(results.items()):
        topo_str = ' | '.join(info['topology']) if info['topology'] else '(no modulation)'
        print(f"{i:<3} 0x{addr}  {info['category']:<10} {info['n_osc']:<4} {info['n_wf']:<3} "
              f"{info['n_outputs']:<4} {topo_str:<40} {info['n_progs']}")

    # Summary by category
    print(f"\n{'=' * 110}")
    print("SUMMARY BY CATEGORY")
    print("=" * 110)

    by_cat = {}
    for addr, info in results.items():
        cat = info['category']
        if cat not in by_cat:
            by_cat[cat] = []
        by_cat[cat].append((addr, info))

    for cat, items in sorted(by_cat.items()):
        total_progs = sum(info['n_progs'] for _, info in items)
        print(f"\n{cat}: {len(items)} algorithms, {total_progs} programs")
