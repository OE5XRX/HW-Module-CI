#!/usr/bin/env python3
"""
Run KiBot with a workaround for KiCad-10 design variants.

Runs *inside* the KiBot container and takes the same arguments as
``kibot``. Only used for per-variant exports. Without ``variants`` the
CI calls ``kibot`` directly, unchanged.

Why: KiBot 1.9.1 builds a stand-in schematic component for every
footprint that exists only in the PCB (every OE5XRX module has the OSHW
logo ``#SYM101``). That stand-in lacks two things that only matter once
a KiCad variant is active:

1. It has no ``variants`` attribute, so ``Optionable.get_kicad_variant``
   raises ``AttributeError`` on the first PCB output.
2. ``parent_sheet`` is ``None``, but the iBOM netlist writer only checks
   ``hasattr(c, 'parent_sheet')`` and then reads ``.fname``.

The patch gives the stand-in an empty variant table (a PCB-only part has
no per-variant overrides) and drops the ``None`` ``parent_sheet`` so the
netlist writer takes its "component from the PCB" branch. Remove this
wrapper once KiBot handles PCB-only parts with variants upstream. See
docs/superpowers/specs/2026-12-10-variants-spike.md.
"""
from __future__ import annotations

import sys

from kibot import kiplot

_orig_create_component_from_footprint = kiplot.create_component_from_footprint


def _create_component_from_footprint(*args, **kwargs):
    c = _orig_create_component_from_footprint(*args, **kwargs)
    if c is not None:
        c.variants = {}
        c.alt_variants = {}
        if getattr(c, "parent_sheet", False) is None:
            del c.parent_sheet
    return c


kiplot.create_component_from_footprint = _create_component_from_footprint

if __name__ == "__main__":
    from kibot.__main__ import main

    sys.argv[0] = "kibot"
    sys.exit(main())
