#!/usr/bin/env python3
"""
MIDI sender for SAM8905 program editor.

Sends soundbanks to MS4/Keyfox via SysEx and provides test note playback.

Requires: uv pip install python-rtmidi mido
"""

import time

# Try to import MIDI support
try:
    import mido
    mido.set_backend('mido.backends.rtmidi')
    MIDI_AVAILABLE = True
except ImportError:
    MIDI_AVAILABLE = False


def encode_nibbles(data: bytes) -> bytes:
    """Encode binary data as nibble pairs for SysEx transmission."""
    result = bytearray()
    for b in data:
        result.append(b & 0x0F)
        result.append((b >> 4) & 0x0F)
    return bytes(result)


def list_midi_ports() -> list:
    """List available MIDI output ports."""
    if not MIDI_AVAILABLE:
        return []
    return list(mido.get_output_names())


def find_default_port() -> str | None:
    """Find a suitable default MIDI port."""
    if not MIDI_AVAILABLE:
        return None
    ports = mido.get_output_names()
    # Prefer 'Through' port for MIDI routing
    for name in ports:
        if 'Through' in name:
            return name
    return ports[0] if ports else None


def send_soundbank(data: bytes, port_name: str | None = None,
                   program_number: int = 112) -> tuple[bool, str]:
    """
    Send soundbank via SysEx to device.

    Args:
        data: Raw soundbank binary data
        port_name: MIDI port name (None = auto-detect)
        program_number: Program number to select after upload (default 112)

    Returns:
        (success, message) tuple
    """
    if not MIDI_AVAILABLE:
        return False, "MIDI not available - install python-rtmidi and mido"

    if port_name is None:
        port_name = find_default_port()
    if port_name is None:
        return False, "No MIDI ports available"

    try:
        # Create SysEx data (without F0/F7 - mido adds them)
        sysex_data = bytearray()
        sysex_data.append(0x7D)  # Non-commercial manufacturer ID
        sysex_data.append(0x01)  # Upload command
        sysex_data.extend(encode_nibbles(data))

        with mido.open_output(port_name) as port:
            # Send SysEx
            msg = mido.Message('sysex', data=list(sysex_data))
            port.send(msg)

            time.sleep(0.3)

            # Program change
            port.send(mido.Message('program_change', channel=0, program=program_number))

        return True, f"Sent {len(data)} bytes to {port_name}, program {program_number}"

    except Exception as e:
        return False, f"Send failed: {e}"


def play_test_note(port_name: str | None = None, note: int = 60,
                   velocity: int = 100, duration: float = 1.0,
                   channel: int = 0) -> tuple[bool, str]:
    """
    Play a test note.

    Args:
        port_name: MIDI port name (None = auto-detect)
        note: MIDI note number (default 60 = C4)
        velocity: Note velocity (default 100)
        duration: Note duration in seconds (default 1.0)
        channel: MIDI channel (default 0)

    Returns:
        (success, message) tuple
    """
    if not MIDI_AVAILABLE:
        return False, "MIDI not available"

    if port_name is None:
        port_name = find_default_port()
    if port_name is None:
        return False, "No MIDI ports available"

    try:
        with mido.open_output(port_name) as port:
            port.send(mido.Message('note_on', channel=channel, note=note, velocity=velocity))
            time.sleep(duration)
            port.send(mido.Message('note_off', channel=channel, note=note, velocity=0))

        return True, f"Played note {note} on {port_name}"

    except Exception as e:
        return False, f"Play failed: {e}"


def send_program_change(port_name: str | None = None, program: int = 0,
                        channel: int = 0) -> tuple[bool, str]:
    """
    Send program change message.

    Args:
        port_name: MIDI port name (None = auto-detect)
        program: Program number (0-127)
        channel: MIDI channel (default 0)

    Returns:
        (success, message) tuple
    """
    if not MIDI_AVAILABLE:
        return False, "MIDI not available"

    if port_name is None:
        port_name = find_default_port()
    if port_name is None:
        return False, "No MIDI ports available"

    try:
        with mido.open_output(port_name) as port:
            port.send(mido.Message('program_change', channel=channel, program=program))

        return True, f"Program change {program} on {port_name}"

    except Exception as e:
        return False, f"Program change failed: {e}"
