#!/usr/bin/env python3
"""
Soundbank builder for SAM8905 program editor.

Creates minimal self-contained soundbanks for uploading to device.
"""


# Add parent directory to path for imports

from ..program.parser import parse_program, get_word_be
from ..program.dram_stream import compile_dram_stream


def get_word_le(data: bytes, offset: int) -> int:
    return data[offset] | (data[offset + 1] << 8)


def put_word_be(data: bytearray, offset: int, value: int):
    data[offset] = (value >> 8) & 0xFF
    data[offset + 1] = value & 0xFF


def put_word_le(data: bytearray, offset: int, value: int):
    data[offset] = value & 0xFF
    data[offset + 1] = (value >> 8) & 0xFF


def build_soundbank(rom: bytes, prog_addr: int, base_addr: int = 0x2000,
                    num_programs: int = 16, program=None) -> bytes:
    """
    Create a minimal self-contained soundbank from a program.

    Args:
        rom: ROM data
        prog_addr: Address of program in ROM
        base_addr: Target base address in device RAM (default 0x2000)
        num_programs: Number of program table entries (default 16)
        program: Optional pre-parsed/modified Program object. If provided,
                 uses its handlers instead of parsing from ROM.

    Returns:
        Packed soundbank binary data

    Layout (relative to base_addr):
        +0x0000: Program pointer table (num_programs * 2 bytes)
        +0x0020: Algorithm data (64 bytes)
        +0x0060: Envelope data (variable)
        +0x00XX: Modulator data (12 bytes each)
        +0x00XX: Keyboard scaling tables (48 bytes each)
        +0x00XX: Program data (header + DRAM stream)
    """
    prog = program if program is not None else parse_program(rom, prog_addr)

    # Extract algorithm data (64 bytes)
    if prog.aram_ptr and prog.aram_ptr < len(rom):
        aram_data = rom[prog.aram_ptr:prog.aram_ptr + 64]
    else:
        aram_data = bytes([0xFF] * 64)

    # Extract envelope data
    envelope_data_list = []
    envelope_orig_addrs = []
    for env in prog.envelopes:
        if env.rom_addr:
            env_bytes = env.encode()
            envelope_data_list.append(env_bytes)
            envelope_orig_addrs.append(env.rom_addr)

    # Extract modulator data
    modulator_data_list = []
    modulator_orig_addrs = []
    modulator_env_indices = []
    for mod in prog.modulators:
        if mod.rom_addr:
            mod_bytes = bytearray(mod.encode())
            modulator_data_list.append(mod_bytes)
            modulator_orig_addrs.append(mod.rom_addr)
            # Find which envelope this modulator references
            env_idx = -1
            for i, orig_addr in enumerate(envelope_orig_addrs):
                if mod.env_ptr == orig_addr:
                    env_idx = i
                    break
            modulator_env_indices.append(env_idx)

    # Extract keyboard scaling tables (48 bytes each)
    kbd_scaling = prog.kbd_scaling
    kbd_tables = kbd_scaling.tables if kbd_scaling else []

    # Find program data extent
    pos = prog_addr + 15
    while pos + 2 <= len(rom):
        mod_ptr = get_word_le(rom, pos)
        pos += 2
        if mod_ptr == 0:
            break
    dram_start = pos

    # Compile DRAM handlers to binary (uses modified handlers if program was passed)
    dram_data = compile_dram_stream(prog.dram_handlers)

    header_data = bytearray(rom[prog_addr:prog_addr + 15])
    modlist_data = bytearray(rom[prog_addr + 15:dram_start])

    # Calculate layout
    ptr_table_size = num_programs * 2
    aram_offset = ptr_table_size
    envelope_offset = aram_offset + len(aram_data)
    total_envelope_size = sum(len(e) for e in envelope_data_list)
    modulator_offset = envelope_offset + total_envelope_size
    total_modulator_size = sum(len(m) for m in modulator_data_list)
    kbd_scaling_offset = modulator_offset + total_modulator_size
    total_kbd_scaling_size = sum(len(t) for t in kbd_tables)
    program_offset = kbd_scaling_offset + total_kbd_scaling_size
    program_size = len(header_data) + len(modlist_data) + len(dram_data)
    total_size = program_offset + program_size

    # Create output buffer
    output = bytearray(total_size)

    # Calculate absolute addresses
    aram_addr = base_addr + aram_offset
    kbd_scaling_addr = base_addr + kbd_scaling_offset
    program_addr_new = base_addr + program_offset

    # Build envelope address map
    envelope_new_addrs = []
    env_pos = envelope_offset
    for env_bytes in envelope_data_list:
        envelope_new_addrs.append(base_addr + env_pos)
        env_pos += len(env_bytes)

    # Build modulator address map
    modulator_new_addrs = []
    mod_pos = modulator_offset
    for mod_bytes in modulator_data_list:
        modulator_new_addrs.append(base_addr + mod_pos)
        mod_pos += len(mod_bytes)

    # 1. Write program pointer table
    for i in range(num_programs):
        put_word_be(output, i * 2, program_addr_new)

    # 2. Write algorithm data
    output[aram_offset:aram_offset + len(aram_data)] = aram_data

    # 3. Write envelope data
    env_pos = envelope_offset
    for env_bytes in envelope_data_list:
        output[env_pos:env_pos + len(env_bytes)] = env_bytes
        env_pos += len(env_bytes)

    # 4. Write modulator data (update envelope pointers)
    mod_pos = modulator_offset
    for i, mod_bytes in enumerate(modulator_data_list):
        env_idx = modulator_env_indices[i]
        if env_idx >= 0:
            new_env_addr = envelope_new_addrs[env_idx]
            put_word_le(mod_bytes, 0, new_env_addr)
        output[mod_pos:mod_pos + len(mod_bytes)] = mod_bytes
        mod_pos += len(mod_bytes)

    # 5. Write keyboard scaling tables
    kbd_pos = kbd_scaling_offset
    for table in kbd_tables:
        output[kbd_pos:kbd_pos + len(table)] = table
        kbd_pos += len(table)

    # 6. Write program data
    # Update aram_ptr in header (offset 10-11, LE)
    put_word_le(header_data, 10, aram_addr)

    # Update kbd_scaling_ptr in header (offset 13-14, LE)
    if kbd_tables:
        put_word_le(header_data, 13, kbd_scaling_addr)

    # Update modulator pointers in mod list
    for i, orig_addr in enumerate(modulator_orig_addrs):
        search_pos = 0
        while search_pos + 2 <= len(modlist_data):
            ptr = get_word_le(modlist_data, search_pos)
            if ptr == 0:
                break
            if ptr == orig_addr:
                put_word_le(modlist_data, search_pos, modulator_new_addrs[i])
            search_pos += 2

    # Write header + modlist + dram
    pos = program_offset
    output[pos:pos + len(header_data)] = header_data
    pos += len(header_data)
    output[pos:pos + len(modlist_data)] = modlist_data
    pos += len(modlist_data)
    output[pos:pos + len(dram_data)] = dram_data

    return bytes(output)


def get_soundbank_info(rom: bytes, prog_addr: int) -> dict:
    """Get info about a program for display purposes."""
    prog = parse_program(rom, prog_addr)
    return {
        'name': prog.name,
        'aram_ptr': prog.aram_ptr,
        'num_modulators': len(prog.modulators),
        'num_envelopes': len(prog.envelopes),
        'num_handlers': len(prog.dram_handlers),
        'flags': prog.flags,
        'slots': prog.flags & 0x0F,
    }
