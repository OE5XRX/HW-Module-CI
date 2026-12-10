"""
variants_bom.py - Split per-variant BOMs into a common part and per-variant diffs.

With KiCad design variants, one module is synced to InvenTree as a template
part (the common BOM) plus one variant part per design variant. InvenTree's
BOM inheritance only *adds* lines: a variant inherits every (inheritable) BOM
line of its template and can add its own, but it cannot remove or override an
inherited line. Therefore the template may only carry lines that are present,
identical, in *every* variant (the intersection). Everything else - a line
missing in some variant (DNP), a differing value/supplier number, or a
different quantity/grouping - goes to the individual variants.

Lines are compared by ``bom_key`` and treated as a multiset: if a key occurs
twice in every variant it is common twice. Inherited + own lines reproduce
each variant's BOM exactly (same keys, same multiplicities).
"""

from __future__ import annotations

from collections import Counter

from .models import BomEntry


def bom_key(e: BomEntry) -> tuple:
    """Hashable identity of a BOM line used for the variant comparison."""
    return (
        e.reference,
        e.kicad_value,
        e.kicad_footprint,
        tuple(e.lcsc),
        tuple(e.mouser),
        e.qty,
    )


def _take(entries: list[BomEntry], budget: Counter) -> tuple[list[BomEntry], list[BomEntry]]:
    """Partition *entries* in order: the first ``budget[key]`` occurrences of
    each key are taken, the rest is left. *budget* is consumed (copy first)."""
    taken: list[BomEntry] = []
    rest: list[BomEntry] = []
    for e in entries:
        k = bom_key(e)
        if budget[k] > 0:
            budget[k] -= 1
            taken.append(e)
        else:
            rest.append(e)
    return taken, rest


def split_variant_boms(
    boms: dict[str, list[BomEntry]],
) -> tuple[list[BomEntry], dict[str, list[BomEntry]]]:
    """Split ``{variant: entries}`` into ``(common, {variant: diff})``.

    ``common`` holds the original entries of the first variant whose key
    occurs in all variants (multiset minimum), in that variant's order.
    ``diffs[v]`` holds the remaining entries of variant ``v`` in its order.
    For every ``v``: ``common + diffs[v]`` equals ``boms[v]`` as a multiset of
    ``bom_key``. Input lists are not modified.

    Raises ``ValueError`` if *boms* is empty.
    """
    if not boms:
        raise ValueError("split_variant_boms: no variants given")

    counters = [Counter(map(bom_key, entries)) for entries in boms.values()]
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
