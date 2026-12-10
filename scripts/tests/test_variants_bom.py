"""Tests for scripts/inventree_sync/variants_bom.py."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from inventree_sync.models import BomEntry  # noqa: E402
from inventree_sync.variants_bom import bom_key, split_variant_boms  # noqa: E402


def E(ref, value, qty=1, lcsc=(), mouser=()):
    return BomEntry(
        reference=ref,
        qty=qty,
        kicad_part="X",
        kicad_value=value,
        kicad_footprint="FP",
        lcsc=list(lcsc),
        mouser=list(mouser),
    )


def _assert_reconstructs(boms, c, d):
    assert set(d) == set(boms)
    for v, entries in boms.items():
        assert sorted(map(bom_key, c + d[v])) == sorted(map(bom_key, entries))


# --- plan test block ---------------------------------------------------------

def test_fm_split():
    common = [E("C1", "100n"), E("R1", "10k")]
    boms = {"2m":  common + [E("U101", "SA818V", lcsc=("C3001504",)), E("FL101", "LFCN-180", mouser=("139-LFCN-180",))],
            "70cm": common + [E("U101", "SA818U", lcsc=("CX",)),      E("FL101", "LFCN-490", mouser=("139-LFCN-490",))]}
    c, d = split_variant_boms(boms)
    assert [e.reference for e in c] == ["C1", "R1"]
    assert [e.kicad_value for e in d["2m"]] == ["SA818V", "LFCN-180"]


def test_slot_dnp_split():
    base = [E("C1", "100n")]; extra = [E("J201", "USB-C"), E("D201", "LED")]
    c, d = split_variant_boms({"default": base + extra, "Slot": base})
    assert [e.reference for e in c] == ["C1"]
    assert [e.reference for e in d["default"]] == ["J201", "D201"]
    assert d["Slot"] == []


def test_qty_difference_goes_to_variants():
    c, d = split_variant_boms({"a": [E("C1,C2", "100n", qty=2)], "b": [E("C1", "100n", qty=1)]})
    assert c == [] and len(d["a"]) == 1 and len(d["b"]) == 1


def test_regrouping_reconstructs_each_variant():   # Review Focus 1
    boms = {"a": [E("C1,C2", "100n", qty=2)], "b": [E("C1", "100n"), E("C2", "1u")]}
    c, d = split_variant_boms(boms)
    for v, entries in boms.items():
        assert sorted(map(bom_key, c + d[v])) == sorted(map(bom_key, entries))


def test_single_variant_everything_common():
    c, d = split_variant_boms({"only": [E("R1", "1k")]})
    assert len(c) == 1 and d == {"only": []}


# --- additional tests ---------------------------------------------------------

def test_bom_key_converts_lists_to_tuples():
    k = bom_key(E("U1", "SA818", qty=1, lcsc=("C1",), mouser=("M1", "M2")))
    assert k == ("U1", "SA818", "FP", ("C1",), ("M1", "M2"), 1)
    hash(k)  # must be hashable for Counter


def test_duplicate_keys_are_multiset():
    # Same key twice in a, three times in b -> common twice, b keeps one extra.
    boms = {"a": [E("R1", "1k"), E("R1", "1k")],
            "b": [E("R1", "1k"), E("C9", "1u"), E("R1", "1k"), E("R1", "1k")]}
    c, d = split_variant_boms(boms)
    assert [e.reference for e in c] == ["R1", "R1"]
    assert d["a"] == []
    assert [e.reference for e in d["b"]] == ["C9", "R1"]
    _assert_reconstructs(boms, c, d)


def test_common_entries_are_original_objects_from_first_variant():
    a0, b0 = E("C1", "100n"), E("C1", "100n")
    c, d = split_variant_boms({"a": [a0], "b": [b0]})
    assert c[0] is a0


def test_empty_dict_raises():
    with pytest.raises(ValueError):
        split_variant_boms({})


@pytest.mark.parametrize("boms", [
    {"a": [], "b": [E("R1", "1k")]},
    {"a": [E("R1", "1k"), E("R2", "2k")], "b": [E("R2", "2k"), E("R1", "1k")]},
    {"a": [E("U1", "X", lcsc=("C1",))], "b": [E("U1", "X", lcsc=("C2",))],
     "c": [E("U1", "X", lcsc=("C1",)), E("U1", "X", lcsc=("C1",))]},
    {"x": [E("R1", "1k"), E("R1", "1k"), E("C1", "1u")],
     "y": [E("R1", "1k"), E("C1", "1u"), E("C1", "1u")],
     "z": [E("C1", "1u"), E("R1", "1k"), E("R1", "1k"), E("C1", "1u")]},
    {"a": [E("J1", "USB", mouser=("M1",)), E("C1,C2", "100n", qty=2)],
     "b": [E("J1", "USB", mouser=("M2",)), E("C1,C2", "100n", qty=2)],
     "c": [E("C1,C2", "100n", qty=2)]},
])
def test_reconstruction_guarantee(boms):
    snapshot = copy.deepcopy(boms)
    c, d = split_variant_boms(boms)
    _assert_reconstructs(boms, c, d)
    # every common key really is present in every variant (min multiplicity)
    for v in boms:
        remaining = list(map(bom_key, boms[v]))
        for k in map(bom_key, c):
            remaining.remove(k)
    assert boms == snapshot


def test_inputs_not_mutated():
    a = [E("C1", "100n"), E("U1", "A")]
    b = [E("C1", "100n"), E("U1", "B")]
    boms = {"a": a, "b": b}
    snapshot = copy.deepcopy(boms)
    ids = {v: [id(e) for e in lst] for v, lst in boms.items()}
    c, d = split_variant_boms(boms)
    assert boms == snapshot
    assert {v: [id(e) for e in lst] for v, lst in boms.items()} == ids
    assert c is not a and d["a"] is not a and d["b"] is not b
