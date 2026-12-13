"""
variants_bom.py - Split per-variant BOMs into a common part and per-variant diffs.

With KiCad design variants, one module is synced to InvenTree as a template
part (the common BOM) plus one variant part per design variant. InvenTree's
BOM inheritance only *adds* lines: a variant inherits every (inheritable) BOM
line of its template and can add its own, but it cannot remove or override an
inherited line. Therefore the template may only carry parts that are present,
identical, in *every* variant (the intersection). Everything else - a part
missing in some variant (DNP), a differing value/supplier number/MPN or a
different quantity - goes to the individual variants.

The comparison is per part, not per KiBot row: KiBot groups equal parts in
one row ("C101 C201 C301"). If C201 is DNP in one variant, C101 and C301 are
still common. Each row is broken into one unit per reference (reference,
value, footprint, SKUs, MPN, quantity per reference); the units are compared as a
multiset and then grouped again by their source row ("C101 C301" on the
template, "C201" on the variant). Inherited + own lines reproduce each
variant's BOM exactly, per reference (see :func:`bom_units`).
"""

from __future__ import annotations

import dataclasses
import re
from collections import Counter

from .models import BomEntry

_REF_SEPARATOR = re.compile(r"[\s,]+")


def bom_key(e: BomEntry) -> tuple:
    """Hashable identity of a whole BOM row (used to resolve each distinct
    row once across all variants)."""
    return (
        e.reference,
        e.kicad_value,
        e.kicad_footprint,
        tuple(e.lcsc),
        tuple(e.mouser),
        e.mpn,
        e.manufacturer,
        e.qty,
    )


def split_references(reference: str) -> list[str]:
    """``"C101 C201"`` / ``"C1,C2"`` -> ``["C101", "C201"]`` / ``["C1", "C2"]``."""
    return [r for r in _REF_SEPARATOR.split(reference) if r]


def _units(e: BomEntry) -> list[tuple[tuple, str | None]]:
    """``(key, reference)`` per part of row *e*.

    A row whose quantity is a multiple of its references gives one unit per
    reference (``qty // n`` each).  A row without references, with a
    reference range (``R1-R3``, KiBot's ``use_alt``), or whose quantity
    cannot be divided evenly, cannot be split and is one unit (reference
    ``None``) compared as a whole.
    """
    refs = split_references(e.reference)
    props = (e.kicad_value, e.kicad_footprint, tuple(e.lcsc), tuple(e.mouser),
             e.mpn, e.manufacturer)
    if refs and e.qty % len(refs) == 0 and not any("-" in r for r in refs):
        per_ref = e.qty // len(refs)
        return [(("ref", ref, *props, per_ref), ref) for ref in refs]
    return [(("row", *bom_key(e)), None)]


def bom_units(entries: list[BomEntry]) -> Counter:
    """Multiset of the per-reference units of *entries*.  Two BOMs with
    equal ``bom_units`` contain the same parts at the same references.
    Grouping into rows does not matter for rows that can be split per
    reference; a row that cannot (see :func:`_units`) is one unit keyed on
    its whole reference string."""
    return Counter(key for e in entries for key, _ref in _units(e))


def _regroup(e: BomEntry, refs: list[str | None], n_units: int) -> BomEntry:
    """Row *e* restricted to *refs* (a subset of its units, in row order).
    All units: *e* itself; otherwise a copy with the reduced reference
    string (KiBot's space separator) and quantity."""
    if len(refs) == n_units:
        return e
    per_ref = e.qty // n_units
    return dataclasses.replace(
        e,
        reference=" ".join(refs),
        qty=per_ref * len(refs),
        lcsc=list(e.lcsc),
        mouser=list(e.mouser),
        inventree_part=list(e.inventree_part),
    )


def _take(entries: list[BomEntry], budget: Counter) -> tuple[list[BomEntry], list[BomEntry]]:
    """Partition the units of *entries* in order: the first ``budget[key]``
    units of each key are taken, the rest is left; both sides are grouped
    by source row again.  *budget* is consumed (copy first)."""
    taken: list[BomEntry] = []
    rest: list[BomEntry] = []
    for e in entries:
        units = _units(e)
        keep: list[str | None] = []
        leave: list[str | None] = []
        for key, ref in units:
            if budget[key] > 0:
                budget[key] -= 1
                keep.append(ref)
            else:
                leave.append(ref)
        if keep:
            taken.append(_regroup(e, keep, len(units)))
        if leave:
            rest.append(_regroup(e, leave, len(units)))
    return taken, rest


def split_variant_boms(
    boms: dict[str, list[BomEntry]],
) -> tuple[list[BomEntry], dict[str, list[BomEntry]]]:
    """Split ``{variant: entries}`` into ``(common, {variant: diff})``.

    ``common`` holds the parts of the first variant whose unit occurs in
    all variants (multiset minimum), grouped by that variant's rows and in
    its order.  ``diffs[v]`` holds the remaining parts of variant ``v``,
    grouped by its rows.  A row that is kept whole is the original entry;
    a split row is a copy.  For every ``v``:
    ``bom_units(common + diffs[v]) == bom_units(boms[v])``.  Input lists
    and entries are not modified.

    Raises ``ValueError`` if *boms* is empty.
    """
    if not boms:
        raise ValueError("split_variant_boms: no variants given")

    counters = [bom_units(entries) for entries in boms.values()]
    intersection = counters[0]
    for c in counters[1:]:
        intersection = intersection & c

    first = next(iter(boms))
    common: list[BomEntry] = []
    diffs: dict[str, list[BomEntry]] = {}
    for variant, entries in boms.items():
        taken, rest = _take(entries, Counter(intersection))
        if variant == first:
            common = taken
        diffs[variant] = rest
    return common, diffs
