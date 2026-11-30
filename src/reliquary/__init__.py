"""Reliquary: a verified undo layer for AI coding agents.

This module is imported on every shell tool call by the hook, so it must
stay import-light: constants only, no imports.
"""

__version__ = "0.1.0"

TESTED_ON = "Tested on kiro-cli 3.8.0 (V3) on Linux only"
