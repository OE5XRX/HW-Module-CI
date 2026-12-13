"""Tests for the MPN fallback of the BOM → InvenTree matching.

BOM lines without an LCSC / Mouser SKU (parts bought from suppliers without
an API, e.g. AliExpress) are matched to an *existing* InvenTree Part via the
ManufacturerPart MPN from the optional KiCad fields ``MPN`` / ``MANUFACTURER``.
Never auto-created; any miss keeps the sync fail-closed.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bom_export  # noqa: E402
from bom_export import ErrorCollector, load_bom, match_supplier_parts  # noqa: E402
from inventree_sync import client  # noqa: E402
from inventree_sync.client import find_parts_by_mpn  # noqa: E402
from inventree_sync.dry_run import DryRunReporter  # noqa: E402
from inventree_sync.models import BomEntry  # noqa: E402
from inventree_sync.part_manager import ensure_parts_exist  # noqa: E402
from inventree_sync.variants_bom import bom_key, split_variant_boms  # noqa: E402

OLD_HEADER = ("Row,Description,Part,References,Value,Footprint,Quantity Per PCB,"
              "Status,Datasheet,LCSC,MOUSER")


def E(ref, value="SA818", lcsc=(), mouser=(), mpn="", manufacturer="", qty=1):
    return BomEntry(reference=ref, qty=qty, kicad_part="X", kicad_value=value,
                    kicad_footprint="FP", lcsc=list(lcsc), mouser=list(mouser),
                    mpn=mpn, manufacturer=manufacturer)


def part(pk):
    return SimpleNamespace(pk=pk, name=f"part-{pk}")


# ---------------------------------------------------------------------------
# load_bom
# ---------------------------------------------------------------------------

def test_load_bom_reads_mpn_and_manufacturer(tmp_path):
    csv_file = tmp_path / "bom.csv"
    csv_file.write_text(
        OLD_HEADER + ",MPN,MANUFACTURER\n"
        '1,d,X,"U101",SA818,FP,1, ,~,"","", SA818S-V ,G-NiceRF\n'
        '2,d,X,"R1",10k,FP,1, ,~,"C17414","",,\n')
    u101, r1 = load_bom(str(csv_file))
    assert (u101.mpn, u101.manufacturer, u101.lcsc) == ("SA818S-V", "G-NiceRF", [])
    assert (r1.mpn, r1.manufacturer, r1.lcsc) == ("", "", ["C17414"])


def test_load_bom_mpn_header_case_insensitive(tmp_path):
    """KiBot names the column after the KiCad field, in its spelling."""
    csv_file = tmp_path / "bom.csv"
    csv_file.write_text(OLD_HEADER + ",Mpn,Manufacturer\n"
                        '1,d,X,"U101",SA818,FP,1, ,~,"","",SA818S-U,G-NiceRF\n')
    (u101,) = load_bom(str(csv_file))
    assert (u101.mpn, u101.manufacturer) == ("SA818S-U", "G-NiceRF")


def test_load_bom_old_csv_without_mpn_column(tmp_path):
    csv_file = tmp_path / "bom.csv"
    csv_file.write_text(OLD_HEADER + '\n1,d,X,"R1",10k,FP,1, ,~,"C17414",""\n')
    (r1,) = load_bom(str(csv_file))
    assert (r1.mpn, r1.manufacturer, r1.lcsc) == ("", "", ["C17414"])


# ---------------------------------------------------------------------------
# find_parts_by_mpn
# ---------------------------------------------------------------------------

def mfr_part(pk, mpn, part_pk, manufacturer_pk=1):
    return SimpleNamespace(pk=pk, MPN=mpn, part=part_pk, manufacturer=manufacturer_pk)


@pytest.fixture
def mp_api(monkeypatch):
    """Patch ManufacturerPart / Part / manufacturer names in client."""
    state = SimpleNamespace(mps=[], names={1: "G-NiceRF", 2: "Other Corp"}, calls=[],
                            honour_filters=False)

    def mp_list(api, **kwargs):
        state.calls.append(kwargs)
        if state.honour_filters:  # like InvenTree: MPN= exact, search= icontains
            if "MPN" in kwargs:
                return [m for m in state.mps if m.MPN == kwargs["MPN"]]
            if "search" in kwargs:
                return [m for m in state.mps
                        if kwargs["search"].casefold() in m.MPN.casefold()]
        return list(state.mps)

    MP = MagicMock()
    MP.list.side_effect = mp_list
    monkeypatch.setattr(client, "ManufacturerPart", MP)
    monkeypatch.setattr(client, "Part", lambda api, pk: part(pk))
    monkeypatch.setattr(client, "_resolve_manufacturer_name",
                        lambda api, pk: state.names.get(pk, ""))
    return state


def test_find_parts_by_mpn_post_filters_and_dedupes(mp_api):
    mp_api.mps = [
        mfr_part(1, "SA818S-V", 10),
        mfr_part(2, "sa818s-v", 10),      # same Part, other spelling
        mfr_part(3, "SA818S-U", 11),      # server ignored the MPN filter
    ]
    assert [p.pk for p in find_parts_by_mpn(MagicMock(), " SA818S-V ")] == [10]
    assert mp_api.calls[0]["search"] == "SA818S-V"
    assert mp_api.calls[0]["raise_error"] is True


def test_find_parts_by_mpn_case_and_whitespace_with_real_filtering(mp_api):
    """The server's MPN= filter is exact; other spellings must still match."""
    mp_api.honour_filters = True
    mp_api.mps = [mfr_part(1, " sa818s-v", 10), mfr_part(2, "SA818S-V2", 11)]
    assert [p.pk for p in find_parts_by_mpn(MagicMock(), "SA818S-V")] == [10]


def test_find_parts_by_mpn_manufacturer_filter(mp_api):
    mp_api.mps = [mfr_part(1, "X1", 10, 1), mfr_part(2, "X1", 11, 2)]
    assert [p.pk for p in find_parts_by_mpn(MagicMock(), "X1")] == [10, 11]
    assert [p.pk for p in find_parts_by_mpn(MagicMock(), "X1", "g-nicerf")] == [10]
    assert find_parts_by_mpn(MagicMock(), "X1", "Nobody") == []


def test_find_parts_by_mpn_candidate_without_manufacturer(mp_api):
    mp_api.mps = [mfr_part(1, "X1", 10, None), mfr_part(2, "X1", 11, 1)]
    assert [p.pk for p in find_parts_by_mpn(MagicMock(), "X1", "G-NiceRF")] == [11]
    assert [p.pk for p in find_parts_by_mpn(MagicMock(), "X1")] == [10, 11]


def test_find_parts_by_mpn_unresolvable_manufacturer_raises(mp_api):
    mp_api.mps = [mfr_part(1, "X1", 10, 99)]
    with pytest.raises(RuntimeError, match="manufacturer"):
        find_parts_by_mpn(MagicMock(), "X1", "G-NiceRF")


def test_find_parts_by_mpn_lookup_error_propagates(mp_api, monkeypatch):
    client.ManufacturerPart.list.side_effect = requests.exceptions.HTTPError("502")
    with pytest.raises(requests.exceptions.RequestException):
        find_parts_by_mpn(MagicMock(), "X1")


def test_find_parts_by_mpn_empty_mpn(mp_api):
    assert find_parts_by_mpn(MagicMock(), "  ") == []
    assert mp_api.calls == []


# ---------------------------------------------------------------------------
# match_supplier_parts
# ---------------------------------------------------------------------------

def run_match(entries, by_mpn=None, sku_parts=(), reporter=None, collector=None):
    """match_supplier_parts with SupplierPart.list returning *sku_parts* and
    find_parts_by_mpn answering from *by_mpn* (``{mpn: [parts] | Exception}``)."""
    lookups = []

    def fake_find(api, mpn, manufacturer=""):
        lookups.append((mpn, manufacturer))
        result = (by_mpn or {}).get(mpn, [])
        if isinstance(result, Exception):
            raise result
        return result

    with patch("bom_export.SupplierPart") as SP, \
         patch("bom_export.Part", side_effect=lambda api, pk: part(pk)), \
         patch("bom_export.find_parts_by_mpn", side_effect=fake_find):
        SP.list.return_value = list(sku_parts)
        match_supplier_parts(MagicMock(), entries, reporter=reporter, collector=collector)
    return lookups


def test_mpn_single_match_is_used():
    u101 = E("U101", mpn="SA818S-V", manufacturer="G-NiceRF")
    collector = ErrorCollector()
    lookups = run_match([u101], {"SA818S-V": [part(42)]}, collector=collector)
    assert [p.pk for p in u101.inventree_part] == [42]
    assert lookups == [("SA818S-V", "G-NiceRF")]
    assert not collector.has_errors()


def test_mpn_no_match_is_error_with_guidance():
    u101 = E("U101", mpn="SA818S-U")
    collector = ErrorCollector()
    run_match([u101], {}, collector=collector)
    assert u101.inventree_part == []
    ((category, target, reason),) = collector.errors
    assert (category, target) == ("Parts", "U101")
    assert "SA818S-U" in reason and "ManufacturerPart" in reason
    assert "AliExpress" in reason


def test_mpn_multiple_matches_is_error():
    u101 = E("U101", mpn="SA818S-V")
    collector = ErrorCollector()
    run_match([u101], {"SA818S-V": [part(1), part(2)]}, collector=collector)
    assert u101.inventree_part == []
    ((_c, _t, reason),) = collector.errors
    assert "2 InvenTree parts" in reason and "pk=1, 2" in reason


def test_mpn_lookup_error_is_error_not_silent():
    u101 = E("U101", mpn="SA818S-V")
    collector = ErrorCollector()
    run_match([u101], {"SA818S-V": requests.exceptions.HTTPError("502 Bad Gateway")},
              collector=collector)
    assert u101.inventree_part == []
    ((_c, _t, reason),) = collector.errors
    assert "lookup failed" in reason and "502" in reason


def test_mpn_without_collector_exits():
    with pytest.raises(SystemExit) as exc:
        run_match([E("U101", mpn="SA818S-U")], {})
    assert exc.value.code == 1


def test_sku_takes_precedence_over_mpn():
    hit = E("U1", lcsc=["C1"], mpn="SA818S-V")
    miss = E("U2", lcsc=["C2"], mpn="SA818S-V")
    collector = ErrorCollector()
    lookups = run_match(
        [hit, miss], {"SA818S-V": [part(42)]},
        sku_parts=[SimpleNamespace(SKU="C1", part=7)], collector=collector)
    assert lookups == []  # MPN never consulted for entries with a SKU
    assert [p.pk for p in hit.inventree_part] == [7]
    assert miss.inventree_part == []
    ((_c, target, reason),) = collector.errors
    assert target == "U2" and "LCSC=['C2']" in reason


def test_same_mpn_looked_up_once():
    a, b = E("U1", mpn="X1"), E("U2", mpn="X1")
    lookups = run_match([a, b], {"X1": [part(5)]}, collector=ErrorCollector())
    assert lookups == [("X1", "")]
    assert [p.pk for p in a.inventree_part] == [p.pk for p in b.inventree_part] == [5]


def test_entries_without_sku_and_mpn_unchanged():
    dnp = E("TP1")
    collector = ErrorCollector()
    lookups = run_match([dnp], {}, collector=collector)
    assert lookups == [] and dnp.inventree_part == [] and not collector.has_errors()


# ---------------------------------------------------------------------------
# Dry-run
# ---------------------------------------------------------------------------

def test_dry_run_mpn_reuse_and_fail():
    found, missing = E("U101", mpn="SA818S-V"), E("U102", mpn="SA818S-U")
    reporter = DryRunReporter()
    ensure_parts_exist(MagicMock(), [found, missing], {}, reporter=reporter)
    run_match([found, missing], {"SA818S-V": [part(42)]}, reporter=reporter)
    records = [(r.action, r.target) for r in reporter.records if r.category == "Parts"]
    assert records == [("REUSE", "U101"), ("FAIL", "U102")]
    assert "pk=42" in reporter.records[0].detail
    assert "SA818S-U" in reporter.records[1].detail


def test_dry_run_mpn_fail_not_hidden_by_create_of_same_reference():
    """Variant union: U101 with a new LCSC SKU (CREATE) in one variant and
    MPN-only without a Part in another — the MPN miss must stay a FAIL."""
    new_sku, mpn_miss = E("U101", lcsc=["C999"]), E("U101", mpn="SA818S-U")
    reporter = DryRunReporter()
    reporter.record("CREATE", "Parts", "U101")  # as ensure_parts_exist would
    run_match([new_sku, mpn_miss], {}, reporter=reporter)
    actions = [(r.action, r.target) for r in reporter.records]
    assert actions == [("CREATE", "U101"), ("FAIL", "U101")]
    assert "SA818S-U" in reporter.records[1].detail
    assert reporter.has_failures()


def test_dry_run_entry_without_sku_and_mpn_still_skip():
    reporter = DryRunReporter()
    ensure_parts_exist(MagicMock(), [E("TP1")], {}, reporter=reporter)
    assert [(r.action, r.detail) for r in reporter.records] == [("SKIP", "no SKU")]


def test_mpn_only_entry_never_fetched_or_created(monkeypatch):
    """No supplier fetch / Part.create for an MPN-only line (no API)."""
    import inventree_sync.part_manager as pm
    monkeypatch.setattr(pm, "LCSCFetcher", MagicMock())
    monkeypatch.setattr(pm, "MouserFetcher", MagicMock())
    monkeypatch.setattr(pm, "get_or_create_supplier", MagicMock())
    create = MagicMock()
    monkeypatch.setattr(pm, "create_part_in_inventree", create)
    find = MagicMock(return_value=None)
    monkeypatch.setattr(pm, "find_existing_part", find)
    u101 = E("U101", mpn="SA818S-V")
    ensure_parts_exist(MagicMock(), [u101], {})
    create.assert_not_called()
    find.assert_not_called()
    assert u101.inventree_part == []


# ---------------------------------------------------------------------------
# Variants
# ---------------------------------------------------------------------------

def test_bom_key_includes_mpn_and_manufacturer():
    assert bom_key(E("U101", mpn="SA818S-V")) != bom_key(E("U101", mpn="SA818S-U"))
    assert bom_key(E("U101", mpn="A", manufacturer="M1")) != bom_key(
        E("U101", mpn="A", manufacturer="M2"))
    assert bom_key(E("U101", mpn="A")) == bom_key(E("U101", mpn="A"))


def test_split_variants_different_mpn_is_a_diff():
    boms = {
        "2m": [E("C1", "100n", lcsc=["C1525"]), E("U101", mpn="SA818S-V")],
        "70cm": [E("C1", "100n", lcsc=["C1525"]), E("U101", mpn="SA818S-U")],
    }
    common, diffs = split_variant_boms(boms)
    assert [e.reference for e in common] == ["C1"]
    assert [(e.reference, e.mpn) for e in diffs["2m"]] == [("U101", "SA818S-V")]
    assert [(e.reference, e.mpn) for e in diffs["70cm"]] == [("U101", "SA818S-U")]


def test_split_variants_regrouped_row_keeps_mpn():
    boms = {
        "a": [E("U1 U2", mpn="X1", manufacturer="M", qty=2)],
        "b": [E("U1", mpn="X1", manufacturer="M")],
    }
    common, diffs = split_variant_boms(boms)
    assert [(e.reference, e.mpn, e.manufacturer) for e in common] == [("U1", "X1", "M")]
    assert [(e.reference, e.mpn, e.manufacturer) for e in diffs["a"]] == [("U2", "X1", "M")]


def test_split_variants_same_mpn_is_common():
    boms = {"2m": [E("U101", mpn="SA818S-V")], "70cm": [E("U101", mpn="SA818S-V")]}
    common, diffs = split_variant_boms(boms)
    assert [e.reference for e in common] == ["U101"]
    assert diffs == {"2m": [], "70cm": []}


def test_variant_entries_resolved_per_mpn():
    """_match_variant_entries resolves each variant's U101 to its own Part."""
    boms = {
        "2m": [E("C1", "100n", lcsc=["C1525"]), E("U101", mpn="SA818S-V")],
        "70cm": [E("C1", "100n", lcsc=["C1525"]), E("U101", mpn="SA818S-U")],
    }
    collector = ErrorCollector()
    with patch("bom_export.ensure_parts_exist"), \
         patch("bom_export.SupplierPart") as SP, \
         patch("bom_export.Part", side_effect=lambda api, pk: part(pk)), \
         patch("bom_export.find_parts_by_mpn",
               side_effect=lambda api, mpn, mfr="": {"SA818S-V": [part(2)],
                                                     "SA818S-U": [part(70)]}[mpn]):
        SP.list.return_value = [SimpleNamespace(SKU="C1525", part=1)]
        bom_export._match_variant_entries(MagicMock(), boms, {}, collector=collector)
    assert not collector.has_errors()
    assert [[p.pk for p in e.inventree_part] for e in boms["2m"]] == [[1], [2]]
    assert [[p.pk for p in e.inventree_part] for e in boms["70cm"]] == [[1], [70]]
