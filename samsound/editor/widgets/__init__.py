"""
SAM8905 Program Editor Widgets

Reusable UI components for DRAM handlers, modulators, and envelopes.
Can be embedded in list views, node editors, or standalone panels.
"""

from .handlers import (
    PitchHandlerWidget,
    AmplitudeHandlerWidget,
    XferHandlerWidget,
    XferWrapHandlerWidget,
    OutputHandlerWidget,
    SlotNopHandlerWidget,
    create_handler_widget,
)
from .modulators import ModulatorTableWidget, EnvelopeTableWidget
from .dram_word import DramWordWidget

__all__ = [
    "PitchHandlerWidget",
    "AmplitudeHandlerWidget",
    "XferHandlerWidget",
    "XferWrapHandlerWidget",
    "OutputHandlerWidget",
    "SlotNopHandlerWidget",
    "create_handler_widget",
    "ModulatorTableWidget",
    "EnvelopeTableWidget",
    "DramWordWidget",
]
