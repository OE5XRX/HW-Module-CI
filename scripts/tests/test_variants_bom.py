"""Tests for scripts/inventree_sync/variants_bom.py."""
from __future__ import annotations

import copy
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from inventree_sync.models import BomEntry  # noqa: E402
from inventree_sync.variants_bom import (  # noqa: E402
    bom_key, bom_units, split_references, split_variant_boms,
)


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


def _parts(entries):
    """Independent oracle: multiset of (reference, value, footprint, SKUs, MPN,
    qty per reference); rows that cannot be split count as a whole."""
    out = Counter()
    for e in entries:
        refs = re.findall(r"[^\s,]+", e.reference)
        props = (e.kicad_value, e.kicad_footprint, tuple(e.lcsc), tuple(e.mouser),
                 e.mpn, e.manufacturer)
        if refs and e.qty % len(refs) == 0 and all("-" not in r for r in refs):
            for r in refs:
                out[(r, *props, e.qty // len(refs))] += 1
        else:
            out[(e.reference, *props, e.qty)] += 1
    return out


def _assert_reconstructs(boms, c, d):
    """Inherited + own == each variant's BOM, per reference (not per row)."""
    assert set(d) == set(boms)
    for v, entries in boms.items():
        assert _parts(c + d[v]) == _parts(entries)
        assert bom_units(c + d[v]) == bom_units(entries)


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


def test_group_row_split_per_reference():
    # C1 is in both variants, C2 only in a: C1 is common, not the whole row.
    c, d = split_variant_boms({"a": [E("C1,C2", "100n", qty=2)], "b": [E("C1", "100n", qty=1)]})
    assert [(e.reference, e.qty) for e in c] == [("C1", 1)]
    assert [(e.reference, e.qty) for e in d["a"]] == [("C2", 1)]
    assert d["b"] == []


def test_regrouping_reconstructs_each_variant():   # Review Focus 1
    boms = {"a": [E("C1,C2", "100n", qty=2)], "b": [E("C1", "100n"), E("C2", "1u")]}
    c, d = split_variant_boms(boms)
    _assert_reconstructs(boms, c, d)
    assert [(e.reference, e.qty) for e in c] == [("C1", 1)]


def test_single_variant_everything_common():
    c, d = split_variant_boms({"only": [E("R1", "1k")]})
    assert len(c) == 1 and d == {"only": []}


# --- additional tests ---------------------------------------------------------

def test_regrouping_different_grouping_is_common():
    # Same parts, grouped differently per variant: everything is common.
    boms = {"a": [E("C1 C2", "100n", qty=2)], "b": [E("C2", "100n"), E("C1", "100n")]}
    c, d = split_variant_boms(boms)
    assert [(e.reference, e.qty) for e in c] == [("C1 C2", 2)]
    assert d == {"a": [], "b": []}
    _assert_reconstructs(boms, c, d)


def test_partial_group_keeps_kibot_reference_format():
    a = E("C101 C201 C301", "100u", qty=3, lcsc=("C132558",))
    b = E("C101 C301", "100u", qty=2, lcsc=("C132558",))
    c, d = split_variant_boms({"default": [a], "Slot": [b]})
    assert [(e.reference, e.qty, e.lcsc) for e in c] == [("C101 C301", 2, ["C132558"])]
    assert [(e.reference, e.qty) for e in d["default"]] == [("C201", 1)]
    assert d["Slot"] == []
    # regrouped entries are new objects with the row's other fields
    assert c[0] is not a and c[0].kicad_part == a.kicad_part
    assert c[0].lcsc is not a.lcsc


def test_differing_value_per_reference_goes_to_variants():
    boms = {"a": [E("R1 R2", "1k", qty=2)], "b": [E("R1", "1k"), E("R2", "2k")]}
    c, d = split_variant_boms(boms)
    assert [e.reference for e in c] == ["R1"]
    assert [(e.reference, e.kicad_value) for e in d["a"]] == [("R2", "1k")]
    assert [(e.reference, e.kicad_value) for e in d["b"]] == [("R2", "2k")]
    _assert_reconstructs(boms, c, d)


def test_differing_sku_per_reference_goes_to_variants():
    boms = {"a": [E("U1 U2", "X", qty=2, lcsc=("C1",))],
            "b": [E("U1 U2", "X", qty=2, lcsc=("C2",))]}
    c, d = split_variant_boms(boms)
    assert c == []
    assert d["a"][0] is boms["a"][0] and d["b"][0] is boms["b"][0]


def test_parts_without_sku_are_split_per_reference():
    boms = {"a": [E("J1 J2", "Conn", qty=2)], "b": [E("J2", "Conn")]}
    c, d = split_variant_boms(boms)
    assert [e.reference for e in c] == ["J2"]
    assert [e.reference for e in d["a"]] == ["J1"]
    _assert_reconstructs(boms, c, d)


def test_quantity_per_reference():
    # 2 per reference (e.g. a part fitted twice per position).
    boms = {"a": [E("H1 H2", "Screw", qty=4)], "b": [E("H1", "Screw", qty=2)]}
    c, d = split_variant_boms(boms)
    assert [(e.reference, e.qty) for e in c] == [("H1", 2)]
    assert [(e.reference, e.qty) for e in d["a"]] == [("H2", 2)]
    _assert_reconstructs(boms, c, d)


def test_quantity_per_reference_must_match():
    # H1 once in a, twice in b: not the same part line.
    boms = {"a": [E("H1", "Screw", qty=1)], "b": [E("H1", "Screw", qty=2)]}
    c, d = split_variant_boms(boms)
    assert c == []
    _assert_reconstructs(boms, c, d)


@pytest.mark.parametrize("ref,qty", [("R1 R2", 3), ("", 2), ("  ", 1)])
def test_indivisible_rows_compared_as_whole(ref, qty):
    # qty not a multiple of the references, or no references: whole row.
    row = E(ref, "1k", qty=qty)
    c, d = split_variant_boms({"a": [row], "b": [E(ref, "1k", qty=qty)]})
    assert c == [row] and d == {"a": [], "b": []}
    c, d = split_variant_boms({"a": [row], "b": [E(ref, "1k", qty=qty + 1)]})
    assert c == [] and d["a"] == [row]


def test_reference_range_row_is_not_split():
    # KiBot's use_alt writes ranges ("R1-R3"); a range token is not one part.
    boms = {"a": [E("R1-R3 R4", "1k", qty=4)], "b": [E("R1-R3 R9", "1k", qty=4)]}
    c, d = split_variant_boms(boms)
    assert c == []
    assert d["a"] == boms["a"] and d["b"] == boms["b"]
    _assert_reconstructs(boms, c, d)


def test_duplicate_reference_is_multiset():
    # R1 twice in a (two rows), once in b: one R1 common, one left in a.
    boms = {"a": [E("R1", "1k"), E("R1 R2", "1k", qty=2)], "b": [E("R1 R2", "1k", qty=2)]}
    c, d = split_variant_boms(boms)
    assert [(e.reference, e.qty) for e in c] == [("R1", 1), ("R2", 1)]
    assert [(e.reference, e.qty) for e in d["a"]] == [("R1", 1)]
    assert d["b"] == []
    _assert_reconstructs(boms, c, d)


def test_duplicate_reference_within_one_row():
    boms = {"a": [E("R1 R1", "1k", qty=2)], "b": [E("R1", "1k")]}
    c, d = split_variant_boms(boms)
    assert [(e.reference, e.qty) for e in c] == [("R1", 1)]
    assert [(e.reference, e.qty) for e in d["a"]] == [("R1", 1)]
    _assert_reconstructs(boms, c, d)


@pytest.mark.parametrize("raw,refs", [
    ("C101 C201 C301", ["C101", "C201", "C301"]),
    ("C1,C2", ["C1", "C2"]),
    (" C1, C2  ", ["C1", "C2"]),
    ("", []),
])
def test_split_references(raw, refs):
    assert split_references(raw) == refs


def test_bom_units_reference_level():
    assert bom_units([E("C1 C2", "1u", qty=2)]) == bom_units([E("C2", "1u"), E("C1", "1u")])
    assert bom_units([E("C1 C2", "1u", qty=2)]) != bom_units([E("C1", "1u")])


def test_devicetester_v2_split():
    """Real DeviceTester v2.0 BOMs (default + Slot, KiBot grouping)."""
    def r(ref, value, lcsc="", mouser=""):
        n = len(ref.split())
        return E(ref, value, qty=n, lcsc=(lcsc,) if lcsc else (), mouser=(mouser,) if mouser else ())
    default = [
        r("C101 C201 C301", "100u / 25V", "C132558"), r("D101 D201 D301", "LED", "C84256"),
        r("J303", "Conn_01x02_Pin"), r("J202", "Conn_01x04", "C2691448"),
        r("J203", "Conn_02x10", mouser="798-PCN1020P254DS72"),
        r("J302", "Conn_02x10", mouser="798-PCN10C20S254DS72"),
        r("J101", "Screw_Terminal_01x02", "C5349557"), r("J201 J301", "USB_C", "C2988369"),
        r("R203 R303", "1k", "C17513"), r("R101", "2k2", "C17520"),
        r("R201 R202 R301 R302", "5k1", "C27834"),
    ]
    slot = [
        r("C101 C301", "100u / 25V", "C132558"), r("D101 D301", "LED", "C84256"),
        r("J303", "Conn_01x02_Pin"),
        r("J302", "Conn_02x10", mouser="798-PCN10C20S254DS72"),
        r("J101", "Screw_Terminal_01x02", "C5349557"), r("J301", "USB_C", "C2988369"),
        r("R303", "1k", "C17513"), r("R101", "2k2", "C17520"), r("R301 R302", "5k1", "C27834"),
    ]
    boms = {"default": default, "Slot": slot}
    c, d = split_variant_boms(boms)
    assert [e.reference for e in c] == [
        "C101 C301", "D101 D301", "J303", "J302", "J101", "J301", "R303", "R101", "R301 R302"]
    assert [e.reference for e in d["default"]] == [
        "C201", "D201", "J202", "J203", "J201", "R203", "R201 R202"]
    assert d["Slot"] == []
    _assert_reconstructs(boms, c, d)


def test_bom_key_converts_lists_to_tuples():
    k = bom_key(E("U1", "SA818", qty=1, lcsc=("C1",), mouser=("M1", "M2")))
    assert k == ("U1", "SA818", "FP", ("C1",), ("M1", "M2"), "", "", 1)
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
    {"a": [E("C1 C2 C3", "100n", qty=3), E("R1 R2", "1k", qty=3)],
     "b": [E("C3 C1", "100n", qty=2), E("C2", "1u"), E("R1 R2", "1k", qty=3)],
     "c": [E("C1", "100n"), E("C3", "100n"), E("R1", "1k"), E("", "Glue", qty=5)]},
])
def test_reconstruction_guarantee(boms):
    snapshot = copy.deepcopy(boms)
    c, d = split_variant_boms(boms)
    _assert_reconstructs(boms, c, d)
    # every common part really is present in every variant (min multiplicity)
    for v in boms:
        assert not bom_units(c) - bom_units(boms[v])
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
