"""
C-accelerated SAM8905 interpreter via ctypes.

Provides SAM8905InterpreterC as a drop-in replacement for SAM8905Interpreter
when snapshot capture is not needed (control runner path).

Build the shared library first:
    gcc -shared -fPIC -O2 -std=c99 -o libsam8905_interp.so sam8905_interp_c.c -lm
"""

import ctypes
from ctypes import c_int32, byref, POINTER
from pathlib import Path
from typing import Optional, List, Tuple

MASK19 = 0x7FFFF
DRAM_SIZE = 256
ARAM_SIZE = 256


class SAM8905StateC(ctypes.Structure):
    """C-compatible SAM8905 state structure.

    Field layout must exactly match SAM8905State in sam8905_interp_c.c.
    Provides direct indexed access to dram[] and aram[] arrays —
    modifications are immediately visible to the C code.
    """
    _fields_ = [
        ('a', c_int32),
        ('b', c_int32),
        ('x', c_int32),
        ('y', c_int32),
        ('phi', c_int32),
        ('wf', c_int32),
        ('mul_result', c_int32),

        ('carry', c_int32),
        ('clear_rqst', c_int32),
        ('int_mod', c_int32),

        ('mix_l', c_int32),
        ('mix_r', c_int32),

        ('l_acc', c_int32),
        ('r_acc', c_int32),

        ('control_reg', c_int32),

        ('dram', c_int32 * DRAM_SIZE),
        ('aram', c_int32 * ARAM_SIZE),
    ]


def _load_lib() -> ctypes.CDLL:
    """Load the shared library, searching common locations."""
    lib_name = 'libsam8905_interp.so'
    # Try directory of this file first
    here = Path(__file__).parent
    candidates = [
        here / lib_name,
        here / 'firmware' / lib_name,
    ]
    for path in candidates:
        if path.exists():
            lib = ctypes.CDLL(str(path))
            # Set function signatures
            lib.sam8905_init.argtypes = [POINTER(SAM8905StateC)]
            lib.sam8905_init.restype = None

            lib.sam8905_execute_frame.argtypes = [
                POINTER(SAM8905StateC), POINTER(c_int32), POINTER(c_int32)]
            lib.sam8905_execute_frame.restype = None

            lib.sam8905_run_n_frames.argtypes = [
                POINTER(SAM8905StateC), c_int32, POINTER(c_int32)]
            lib.sam8905_run_n_frames.restype = None

            lib.sam8905_execute_frame_wacc.argtypes = [
                POINTER(SAM8905StateC), POINTER(c_int32), POINTER(c_int32),
                POINTER(c_int32), c_int32]
            lib.sam8905_execute_frame_wacc.restype = None

            lib.sam8905_execute_slot.argtypes = [
                POINTER(SAM8905StateC), c_int32,
                POINTER(c_int32), POINTER(c_int32),
                POINTER(c_int32), c_int32]
            lib.sam8905_execute_slot.restype = None

            return lib

    raise OSError(
        f"Cannot find {lib_name}. Build it with:\n"
        f"  cd {here} && gcc -shared -fPIC -O2 -std=c99 "
        f"-o libsam8905_interp.so sam8905_interp_c.c -lm")


class SAM8905InterpreterC:
    """C-accelerated SAM8905 interpreter.

    Drop-in replacement for SAM8905Interpreter for the control runner path.
    Does NOT support snapshot capture or waveform_read/write callbacks.

    The state.dram[] and state.aram[] arrays are ctypes arrays — modifications
    from Python (e.g. SAMControl.update modifying D-RAM) are directly visible
    to the C execute_frame code with zero copy overhead.
    """

    def __init__(self):
        self._lib = _load_lib()
        self.state = SAM8905StateC()
        self._lib.sam8905_init(byref(self.state))

    def reset(self):
        """Reset all state to zero."""
        self._lib.sam8905_init(byref(self.state))

    def load_aram(self, aram: List[int], offset: int = 0):
        """Load A-RAM program words."""
        for i, inst in enumerate(aram):
            if offset + i < ARAM_SIZE:
                self.state.aram[offset + i] = inst & 0x7FFF

    def load_dram(self, slot: int, words: List[int]):
        """Load D-RAM for a specific slot (16 words)."""
        base = slot * 16
        for i, word in enumerate(words):
            if i < 16:
                self.state.dram[base + i] = word & MASK19

    # Pre-allocated WACC capture buffer (30 PCs * 2 channels)
    _WACC_MAX_PC = 30
    _wacc_buf_type = c_int32 * (_WACC_MAX_PC * 2)

    def execute_frame(self, active_slots: Optional[List[int]] = None) -> Tuple[int, int]:
        """Execute one sample frame, return (left, right) samples.

        Note: active_slots parameter is ignored — C version always iterates
        all 16 slots and checks IDLE bit. This matches the control runner
        usage where all slots are checked.
        """
        l = c_int32()
        r = c_int32()
        self._lib.sam8905_execute_frame(byref(self.state), byref(l), byref(r))
        return l.value, r.value

    def execute_frame_wacc(self, active_slots: Optional[List[int]] = None
                           ) -> Tuple[int, int, List[Tuple[int, int, int]]]:
        """Execute one frame, return (left, right, wacc_contributions).

        wacc_contributions is a list of (pc, l_contrib, r_contrib) for each
        PC where WACC fired with non-zero contribution.
        """
        l = c_int32()
        r = c_int32()
        wacc_buf = self._wacc_buf_type()
        self._lib.sam8905_execute_frame_wacc(
            byref(self.state), byref(l), byref(r),
            wacc_buf, self._WACC_MAX_PC)

        contribs = []
        for pc in range(self._WACC_MAX_PC):
            wl = wacc_buf[pc * 2]
            wr = wacc_buf[pc * 2 + 1]
            if wl or wr:
                contribs.append((pc, wl, wr))
        return l.value, r.value, contribs

    def execute_slot(self, slot_idx: int
                     ) -> Tuple[int, int, List[Tuple[int, int, int]]]:
        """Execute one slot's algorithm, return (slot_l, slot_r, wacc_contribs).

        Caller must zero state.l_acc/r_acc before the first slot, then call
        slots in order so register state carries over like real hardware.

        slot_l/slot_r: raw accumulator delta (not >>9).
        wacc_contribs: [(pc, l_contrib, r_contrib), ...] for PCs where WACC fired.
        """
        sl = c_int32()
        sr = c_int32()
        wacc_buf = self._wacc_buf_type()
        self._lib.sam8905_execute_slot(
            byref(self.state), slot_idx,
            byref(sl), byref(sr),
            wacc_buf, self._WACC_MAX_PC)

        contribs = []
        for pc in range(self._WACC_MAX_PC):
            wl = wacc_buf[pc * 2]
            wr = wacc_buf[pc * 2 + 1]
            if wl or wr:
                contribs.append((pc, wl, wr))
        return sl.value, sr.value, contribs

    def run(self, num_frames: int, active_slots: Optional[List[int]] = None):
        """Run N frames and return output array.

        Returns numpy array of shape (num_frames, 2) with L/R samples.
        """
        import numpy as np
        output = np.zeros(num_frames * 2, dtype=np.int32)
        self._lib.sam8905_run_n_frames(
            byref(self.state), num_frames,
            output.ctypes.data_as(POINTER(c_int32)))
        return output.reshape(num_frames, 2)
