"""Tests for bom_export.py's variant mode (template + variant parts).

A small in-memory fake of the InvenTree objects used by bom_export
(Part.create, find_part_by_name_and_revision, BomItem.list/create) lets
main() run end-to-end against a tmp_path output folder laid out like the
export-production action produces it in variant mode.
"""
from __future__ import annotations

import sys
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bom_export  # noqa: E402
from bom_export import (  # noqa: E402
    VariantSyncError,
    create_template_part,
    create_variant_part,
    main,
    populate_bom,
    variant_part_name,
)
from inventree_sync.variants_bom import bom_key, split_references  # noqa: E402
from variants import file_stem  # noqa: E402

CSV_HEADER = (
    "Row,Description,Part,References,Value,Footprint,Quantity Per PCB,"
    "Status,Datasheet,LCSC,MOUSER,SnapEDA_Link\n"
)

# (reference, value, qty, lcsc, mouser)
COMMON = [
    ("C1", "100n", 1, "C1525", ""),
    ("R1", "10k", 1, "C17414", ""),
]
FM_BOMS = {
    "2m": COMMON + [
        ("U101", "SA818V", 1, "C3001504", ""),
        ("FL101", "LFCN-180", 1, "", "139-LFCN-180"),
    ],
    "70cm": COMMON + [
        ("U101", "SA818U", 1, "C3001505", ""),
        ("FL101", "LFCN-490", 1, "", "139-LFCN-490"),
    ],
}

SVG_TEMPLATE = (
    '<?xml version="1.0" standalone="no"?>\n'
    '<svg xmlns:svg="http://www.w3.org/2000/svg">\n'
    "<title>SVG Image created as FMTransceiver-F_Paste.svg date {date} </title>\n"
    "{body}\n</svg>\n"
)
PASTE = '<path d="M 1 1 L 2 2"/>'


def _csv(rows) -> str:
    lines = [CSV_HEADER]
    for i, (ref, value, qty, lcsc, mouser) in enumerate(rows, 1):
        lines.append(
            f'{i},desc,X,"{ref}",{value},FP,{qty}, ,~,"{lcsc}","{mouser}",\n')
    return "".join(lines)


def make_output(tmp_path: Path, project: str, boms: dict, stencils: dict | None = None) -> Path:
    """Build <out>/<v>/<stem>-… for every variant in *boms*."""
    out = tmp_path / "output"
    for i, (v, rows) in enumerate(boms.items()):
        d = out / v
        (d / "JLCPCB").mkdir(parents=True)
        stem = file_stem(project, v)
        (d / f"{stem}-bom.csv").write_text(_csv(rows))
        for suffix in ("3D_top-with.png", "3D_top-without.png", "stencil_top.png",
                       "3D.step", "3D_top.png", "3D_bottom.png", "schematic.pdf",
                       "bom.html", "ibom.html"):
            (d / f"{stem}-{suffix}").write_text(f"{v}-{suffix}")
        body = (stencils or {}).get(v, PASTE)
        (d / f"{stem}-stencil_top.svg").write_text(
            SVG_TEMPLATE.format(date=f"2026-12-10T10:0{i}:00", body=body))
    return out


class FakeInvenTree:
    """Minimal stateful stand-in for the InvenTree server."""

    def __init__(self) -> None:
        self.parts: list[MagicMock] = []
        self.bom: list[dict] = []
        self.part_creates: list[dict] = []
        self.bom_creates: list[dict] = []
        self.bom_saves: list[tuple] = []
        self.fail_part_list = False
        self.fail_bom_list = False
        self.fail_bom_list_for: set = set()
        self.fail_creates_after = None
        self.ignore_filters = False
        self.bom_deletes: list[tuple] = []
        self.component_parts: dict[str, MagicMock] = {}
        self.ensure_calls: list[list] = []
        self.min_stock_calls: list[tuple[list, int]] = []
        self.cost_calls: list[tuple] = []
        self.attach_calls: list[tuple] = []
        self.related: list[tuple] = []
        self._pk = 1000

    def _new_pk(self) -> int:
        self._pk += 1
        return self._pk

    def add_part(self, **data) -> MagicMock:
        p = MagicMock()
        p.pk = self._new_pk()
        p.name = data["name"]
        p.revision = data.get("revision")
        p.is_template = data.get("is_template", False)
        p.variant_of = data.get("variant_of")
        p.uploadImage = MagicMock(return_value=True)
        self.parts.append(p)
        return p

    # -- patched API surface -------------------------------------------------
    def part_create(self, api, data):
        self.part_creates.append(dict(data))
        return self.add_part(**data)

    def part_list(self, api, variant_of=None, **kwargs):
        if self.fail_part_list:  # like inventree 0.23.1 list()
            if kwargs.get("raise_error"):
                raise requests.exceptions.HTTPError("503 Service Unavailable")
            return []
        if self.ignore_filters:
            return list(self.parts)
        return [p for p in self.parts
                if variant_of is not None and p.variant_of == variant_of]

    def find(self, api, name, revision):
        for p in self.parts:
            if p.name == name and p.revision == revision:
                return p
        return None

    def bom_list(self, api, part, **kwargs):
        if self.fail_bom_list or part in self.fail_bom_list_for:  # like inventree 0.23.1 list()
            if kwargs.get("raise_error"):
                raise requests.exceptions.HTTPError("502 Bad Gateway")
            return []
        # Like InvenTree: a variant's BOM list also contains the inherited
        # lines of its template (their "part" is the template).
        parts = {part}
        owner = next((p for p in self.parts if p.pk == part), None)
        template_pk = getattr(owner, "variant_of", None) if owner is not None else None
        result = []
        for b in self.bom:
            if b["part"] in parts or (b["part"] == template_pk and b.get("inherited")):
                result.append(self._bom_obj(b))
        return result

    def _bom_obj(self, b):
        def save(data):
            self.bom_saves.append((b["sub_part"], b["reference"], dict(data)))
            b.update(data)

        def delete():
            self.bom_deletes.append((b["part"], b["sub_part"], b["reference"]))
            # by identity: duplicates are equal dicts
            self.bom[:] = [x for x in self.bom if x is not b]

        return SimpleNamespace(
            pk=id(b), part=b["part"], sub_part=b["sub_part"], reference=b["reference"],
            quantity=b["quantity"], inherited=b.get("inherited", False),
            save=save, delete=delete)

    def bom_create(self, api, data):
        if self.fail_creates_after is not None and len(self.bom_creates) >= self.fail_creates_after:
            raise requests.exceptions.HTTPError("500 Internal Server Error")
        self.bom_creates.append(dict(data))
        self.bom.append(dict(data))

    def ensure_parts_exist(self, api, entries, category_map=None, reporter=None):
        self.ensure_calls.append(list(entries))
        for e in entries:
            if reporter is not None:
                reporter.record("CREATE", "Parts", e.reference)
                continue
            if not (e.lcsc or e.mouser):
                continue  # like ensure_parts_exist: no SKU, no Part
            key = (e.lcsc + e.mouser)[0]
            if key not in self.component_parts:
                cp = MagicMock()
                cp.pk = self._new_pk()
                cp.name = key
                self.component_parts[key] = cp
            e.inventree_part.append(self.component_parts[key])

    def items_for(self, part) -> list[dict]:
        return [b for b in self.bom if b["part"] == part.pk]

    def by_name(self, name) -> MagicMock:
        matches = [p for p in self.parts if p.name == name]
        assert len(matches) == 1, f"{name}: {len(matches)} parts"
        return matches[0]


def run_main(monkeypatch, fake: FakeInvenTree, argv: list[str], project_file: Path | None = None,
             match=None):
    monkeypatch.setattr(sys, "argv", ["bom_export.py", *argv])
    with ExitStack() as st:
        st.enter_context(patch("bom_export.InvenTreeAPI"))
        st.enter_context(patch("bom_export.load_category_map", return_value={}))
        st.enter_context(patch("bom_export.ensure_parts_exist", side_effect=fake.ensure_parts_exist))
        st.enter_context(patch("bom_export.match_supplier_parts", side_effect=match))
        st.enter_context(patch("bom_export.get_category_by_name",
                               side_effect=lambda api, n: SimpleNamespace(pk=hash(n) % 100)))
        st.enter_context(patch("bom_export.find_part_by_name_and_revision", side_effect=fake.find))
        PART = st.enter_context(patch("bom_export.Part"))
        PART.create.side_effect = fake.part_create
        PART.list.side_effect = fake.part_list
        BI = st.enter_context(patch("bom_export.BomItem"))
        BI.list.side_effect = fake.bom_list
        BI.create.side_effect = fake.bom_create
        st.enter_context(patch("bom_export.ensure_related_parts",
                               side_effect=lambda api, a, b: fake.related.append((a.name, b.name))))
        st.enter_context(patch("bom_export.generate_cost_report",
                               side_effect=lambda api, a, e: fake.cost_calls.append((a.name, list(e)))))
        st.enter_context(patch("bom_export.attach_kibot_outputs",
                               side_effect=lambda *a: fake.attach_calls.append(a)))
        st.enter_context(patch("bom_export._update_min_stock",
                               side_effect=lambda e, n: fake.min_stock_calls.append((list(e), n))))
        st.enter_context(patch("bom_export.get_or_create_supplier", return_value=None))
        main()


def variant_argv(out: Path, variants: str, name="FMTransceiver", extra=()):
    return ["--name", name, "--version", "1.0", "--variants", variants,
            "--output_dir", str(out), "--no-pcb-supplier", *extra]


@pytest.fixture
def fm(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no FMTransceiver.kicad_pro here
    return make_output(tmp_path, "FMTransceiver", FM_BOMS)


# ---------------------------------------------------------------------------
# Naming / helpers
# ---------------------------------------------------------------------------

def test_default_variant_name():
    assert variant_part_name("DeviceTester", "default") == "DeviceTester Module (default)"
    assert variant_part_name("FMTransceiver", "2m") == "FMTransceiver 2m Module"


def test_populate_bom_without_pcb_and_inherited():
    api = MagicMock()
    fake = FakeInvenTree()
    asm = fake.add_part(name="A", revision="1")
    sub = MagicMock(pk=7)
    entry = SimpleNamespace(reference="R1", qty=2, inventree_part=[sub])
    with patch("bom_export.BomItem") as BI:
        BI.list.side_effect = fake.bom_list
        BI.create.side_effect = fake.bom_create
        populate_bom(api, asm, None, [entry], inherited=True)
        populate_bom(api, asm, None, [entry], inherited=True)  # idempotent
    assert fake.bom_creates == [{
        "part": asm.pk, "sub_part": 7, "reference": "R1", "quantity": 2,
        "inherited": True,
    }]


# ---------------------------------------------------------------------------
# Part creation
# ---------------------------------------------------------------------------

def test_existing_non_template_module_fails_in_create_template_part():
    fake = FakeInvenTree()
    fake.add_part(name="FMTransceiver Module", revision="1.0", is_template=False)
    with patch("bom_export.find_part_by_name_and_revision", side_effect=fake.find), \
         patch("bom_export.Part") as PART:
        with pytest.raises(VariantSyncError, match="not a template"):
            create_template_part(MagicMock(), SimpleNamespace(pk=1),
                                 "FMTransceiver", "1.0", None)
    PART.create.assert_not_called()


def test_existing_variant_with_wrong_template_fails():
    fake = FakeInvenTree()
    template = fake.add_part(name="FMTransceiver Module", revision="1.0", is_template=True)
    fake.add_part(name="FMTransceiver 2m Module", revision="1.0", variant_of=template.pk + 99)
    with patch("bom_export.find_part_by_name_and_revision", side_effect=fake.find), \
         patch("bom_export.Part") as PART:
        with pytest.raises(VariantSyncError, match="variant_of"):
            create_variant_part(MagicMock(), SimpleNamespace(pk=1), template,
                                "FMTransceiver", "2m", "1.0", None)
    PART.create.assert_not_called()


def test_create_variant_part_reuses_matching_existing():
    fake = FakeInvenTree()
    template = fake.add_part(name="FMTransceiver Module", revision="1.0", is_template=True)
    existing = fake.add_part(name="FMTransceiver 2m Module", revision="1.0", variant_of=template.pk)
    with patch("bom_export.find_part_by_name_and_revision", side_effect=fake.find), \
         patch("bom_export.Part") as PART:
        got = create_variant_part(MagicMock(), SimpleNamespace(pk=1), template,
                                  "FMTransceiver", "2m", "1.0", None)
    assert got is existing
    PART.create.assert_not_called()


# ---------------------------------------------------------------------------
# main() in variant mode
# ---------------------------------------------------------------------------

def test_template_and_variants_created(fm, monkeypatch):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))

    names = Counter(c["name"] for c in fake.part_creates)
    assert names == Counter({
        "FMTransceiver PCB": 1,
        "FMTransceiver Module": 1,
        "FMTransceiver 2m Module": 1,
        "FMTransceiver 70cm Module": 1,
        "FMTransceiver SMT Stencil": 1,
    })
    create = {c["name"]: c for c in fake.part_creates}
    tpl = create["FMTransceiver Module"]
    assert tpl["is_template"] is True and tpl["assembly"] is True and tpl["component"] is True
    template = fake.by_name("FMTransceiver Module")
    pcb = fake.by_name("FMTransceiver PCB")
    for v in ("2m", "70cm"):
        c = create[f"FMTransceiver {v} Module"]
        assert c["variant_of"] == template.pk
        assert c["assembly"] and c["trackable"] and c["component"]

    # Template BOM: PCB + common (C1, R1), all inherited
    t_items = fake.items_for(template)
    assert sorted(i["reference"] for i in t_items) == ["", "C1", "R1"]
    assert any(i["sub_part"] == pcb.pk for i in t_items)
    assert all(i["inherited"] is True for i in t_items)

    # Variant BOMs: diff only, not inherited, no PCB
    for v in ("2m", "70cm"):
        vp = fake.by_name(f"FMTransceiver {v} Module")
        items = fake.items_for(vp)
        assert sorted(i["reference"] for i in items) == ["FL101", "U101"]
        assert all(i.get("inherited", False) is False for i in items)
        assert not any(i["sub_part"] == pcb.pk for i in items)

    # Union matched once, deduplicated: C1, R1 + 2x(U101, FL101)
    assert len(fake.ensure_calls) == 1
    assert len(fake.ensure_calls[0]) == 6

    # Images: PCB from first variant's without.png, variants their own with.png
    pcb.uploadImage.assert_called_once_with(str(fm / "2m" / "FMTransceiver-2m-3D_top-without.png"))
    template.uploadImage.assert_called_once_with(str(fm / "2m" / "FMTransceiver-2m-3D_top-with.png"))
    fake.by_name("FMTransceiver 70cm Module").uploadImage.assert_called_once_with(
        str(fm / "70cm" / "FMTransceiver-70cm-3D_top-with.png"))

    # Cost report per variant with the FULL variant BOM; min stock in ONE
    # call over all variants, one entry per Part (C1, R1, 2x U101, 2x FL101)
    assert [(n, len(e)) for n, e in fake.cost_calls] == [
        ("FMTransceiver 2m Module", 4), ("FMTransceiver 70cm Module", 4)]
    assert [(len(e), n) for e, n in fake.min_stock_calls] == [(6, 10)]

    # Attachments: PCB only from first folder, each variant its own folder
    assert len(fake.attach_calls) == 2
    (_, pcb0, asm0, st0, dir0), (_, pcb1, asm1, st1, dir1) = fake.attach_calls
    assert pcb0 is pcb and pcb1 is None
    assert asm0.name == "FMTransceiver 2m Module" and Path(dir0) == fm / "2m"
    assert asm1.name == "FMTransceiver 70cm Module" and Path(dir1) == fm / "70cm"
    # Shared stencil gets its files once (from the first folder)
    assert st0.name == "FMTransceiver SMT Stencil" and st1 is None


def _per_reference(lines) -> Counter:
    """``(sub_part, reference, qty)`` BomItems -> multiset of
    ``(sub_part, single reference, qty per reference)``."""
    units = Counter()
    for sub, ref, qty in lines:
        refs = split_references(ref)
        if refs and qty % len(refs) == 0 and not any("-" in r for r in refs):
            for r in refs:
                units[(sub, r, qty // len(refs))] += 1
        else:  # like variants_bom._units: compared as a whole line
            units[(sub, ref, qty)] += 1
    return units


def _assert_inherited_plus_own(fake, name, boms):
    """Per variant: the template's lines + the variant's own lines are
    exactly its KiCad BOM, compared per reference (not per row)."""
    template = fake.by_name(f"{name} Module")
    pcb = fake.by_name(f"{name} PCB")
    inherited = [(i["sub_part"], i["reference"], i["quantity"])
                 for i in fake.items_for(template) if i["sub_part"] != pcb.pk]
    assert all(i.get("inherited") for i in fake.items_for(template))
    for v, rows in boms.items():
        own = [(i["sub_part"], i["reference"], i["quantity"])
               for i in fake.items_for(fake.by_name(variant_part_name(name, v)))]
        expected = [(fake.component_parts[lcsc or mouser].pk, ref, qty)
                    for ref, _val, qty, lcsc, mouser in rows if lcsc or mouser]
        assert _per_reference(inherited + own) == _per_reference(expected), v


def test_inherited_plus_own_reconstruct_each_variant(tmp_path, monkeypatch):
    """Review Focus 1 at integration level: regrouped C1,C2 line."""
    monkeypatch.chdir(tmp_path)
    boms = {
        "a": [("C1,C2", "100n", 2, "C1525", ""), ("R1", "10k", 1, "C17414", "")],
        "b": [("C1", "100n", 1, "C1525", ""), ("C2", "1u", 1, "C15849", ""),
              ("R1", "10k", 1, "C17414", "")],
    }
    out = make_output(tmp_path, "Mod", boms)
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(out, "a,b", name="Mod"))
    _assert_inherited_plus_own(fake, "Mod", boms)
    # C1 is common although a groups it with C2
    template = fake.by_name("Mod Module")
    assert ("C1525", "C1") in _lines(fake, template)


def test_rerun_is_idempotent(fm, monkeypatch):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    parts_before = len(fake.part_creates)
    bom_before = len(fake.bom_creates)
    assert parts_before and bom_before

    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert len(fake.part_creates) == parts_before
    assert len(fake.bom_creates) == bom_before
    assert fake.bom_saves == [] and fake.bom_deletes == []


def test_existing_non_template_module_fails(fm, monkeypatch, capsys):
    fake = FakeInvenTree()
    fake.add_part(name="FMTransceiver Module", revision="1.0", is_template=False)
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    # GitHub annotation must start the line (not "ERROR: ::error::")
    assert any(l.startswith("::error::") and "not a template" in l for l in err.splitlines())
    created = [c["name"] for c in fake.part_creates]
    assert not any("2m" in n or "70cm" in n for n in created)
    assert "FMTransceiver PCB" not in created
    assert fake.bom_creates == []
    assert fake.ensure_calls == []  # aborted before any component Part sync


def test_one_shared_stencil(fm, monkeypatch):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    stencils = [c["name"] for c in fake.part_creates if "Stencil" in c["name"]]
    assert stencils == ["FMTransceiver SMT Stencil"]
    stencil = fake.by_name("FMTransceiver SMT Stencil")
    stencil.uploadImage.assert_called_once_with(
        str(fm / "2m" / "FMTransceiver-2m-stencil_top.png"))
    assert fake.related == [("FMTransceiver PCB", "FMTransceiver SMT Stencil")]


def test_one_stencil_even_if_variant_svgs_differ(tmp_path, monkeypatch):
    """The export makes every variant's stencil the base design's; the sync
    no longer compares paste layers and never creates per-variant stencils."""
    monkeypatch.chdir(tmp_path)
    boms = {
        "default": [("C1", "100n", 1, "C1525", ""), ("J201", "USB-C", 1, "C165948", "")],
        "Slot": [("C1", "100n", 1, "C1525", "")],
    }
    out = make_output(tmp_path, "DeviceTester", boms,
                      stencils={"default": PASTE + PASTE, "Slot": PASTE})
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(out, "default,Slot", name="DeviceTester"))

    stencils = [c["name"] for c in fake.part_creates if "Stencil" in c["name"]]
    assert stencils == ["DeviceTester SMT Stencil"]
    assert fake.related == [("DeviceTester PCB", "DeviceTester SMT Stencil")]
    # Stencil files attached once, from the first folder
    by_asm = {a[2].name: (a[3].name if a[3] is not None else None)
              for a in fake.attach_calls}
    assert by_asm == {
        "DeviceTester Module (default)": "DeviceTester SMT Stencil",
        "DeviceTester Slot Module": None,
    }
    # Slot has an empty diff → no own BomItems
    assert fake.items_for(fake.by_name("DeviceTester Slot Module")) == []


def _device_tester(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    boms = {
        "default": [("C1", "100n", 1, "C1525", ""), ("J201", "USB-C", 1, "C165948", "")],
        "Slot": [("C1", "100n", 1, "C1525", "")],
    }
    return make_output(tmp_path, "DeviceTester", boms)


def test_legacy_per_variant_stencils_warned_not_deleted(tmp_path, monkeypatch, caplog):
    out = _device_tester(tmp_path, monkeypatch)
    fake = FakeInvenTree()
    old_default = fake.add_part(name="DeviceTester SMT Stencil (default)", revision="1.0")
    old_slot = fake.add_part(name="DeviceTester Slot SMT Stencil", revision="1.0")
    other_rev = fake.add_part(name="DeviceTester Slot SMT Stencil", revision="0.9")

    with caplog.at_level("WARNING", logger="bom_export"):
        run_main(monkeypatch, fake, variant_argv(out, "default,Slot", name="DeviceTester"))

    stencils = [c["name"] for c in fake.part_creates if "Stencil" in c["name"]]
    assert stencils == ["DeviceTester SMT Stencil"]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"
                and "Stencil" in r.getMessage()]
    assert len(warnings) == 1
    msg = warnings[0]
    assert f"DeviceTester SMT Stencil (default) rev 1.0 (pk={old_default.pk})" in msg
    assert f"DeviceTester Slot SMT Stencil rev 1.0 (pk={old_slot.pk})" in msg
    assert f"pk={other_rev.pk}" not in msg
    for p in (old_default, old_slot, other_rev):
        p.delete.assert_not_called()
        p.save.assert_not_called()
    # Not linked to the PCB, no attachments
    assert fake.related == [("DeviceTester PCB", "DeviceTester SMT Stencil")]
    assert all(a[3] is None or a[3].name == "DeviceTester SMT Stencil"
               for a in fake.attach_calls)


def test_shared_stencil_rerun_idempotent_with_legacy(tmp_path, monkeypatch, caplog):
    out = _device_tester(tmp_path, monkeypatch)
    fake = FakeInvenTree()
    fake.add_part(name="DeviceTester Slot SMT Stencil", revision="1.0")
    run_main(monkeypatch, fake, variant_argv(out, "default,Slot", name="DeviceTester"))
    creates = len(fake.part_creates)
    with caplog.at_level("WARNING", logger="bom_export"):
        run_main(monkeypatch, fake, variant_argv(out, "default,Slot", name="DeviceTester"))
    assert len(fake.part_creates) == creates
    assert [p.name for p in fake.parts].count("DeviceTester SMT Stencil") == 1
    # Still reported on every run until cleaned up by hand
    assert any("DeviceTester Slot SMT Stencil" in r.getMessage()
               for r in caplog.records if r.levelname == "WARNING")


def test_no_legacy_warning_without_legacy_stencils(fm, monkeypatch, caplog):
    fake = FakeInvenTree()
    with caplog.at_level("WARNING", logger="bom_export"):
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert not any("Stencil" in r.getMessage()
                   for r in caplog.records if r.levelname == "WARNING")


def test_dry_run_reports_legacy_stencils(tmp_path, monkeypatch, capsys):
    out = _device_tester(tmp_path, monkeypatch)
    fake = FakeInvenTree()
    old = fake.add_part(name="DeviceTester Slot SMT Stencil", revision="1.0")
    run_main(monkeypatch, fake, variant_argv(out, "default,Slot", name="DeviceTester",
                                             extra=("--dry-run",)))
    report = capsys.readouterr().out
    assert "DeviceTester SMT Stencil rev 1.0" in report
    line = next(l for l in report.splitlines() if "DeviceTester Slot SMT Stencil" in l)
    assert "SKIP" in line and f"pk={old.pk}" in line
    assert fake.part_creates == []


def test_unknown_variant_rejected_against_project_file(fm, monkeypatch, capsys):
    (Path.cwd() / "FMTransceiver.kicad_pro").write_text(
        '{"schematic": {"variants": [{"name": "2m"}, {"name": "70cm"}]}}')
    fake = FakeInvenTree()
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70m"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    # GitHub annotation must start the line (not "ERROR: ::error::")
    assert any(l.startswith("::error::") and "70m" in l for l in err.splitlines())
    assert fake.part_creates == []


def test_missing_variant_csv_fails(fm, monkeypatch, capsys):
    (fm / "70cm" / "FMTransceiver-70cm-bom.csv").unlink()
    fake = FakeInvenTree()
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    # GitHub annotation must start the line (not "ERROR: ::error::")
    assert any(l.startswith("::error::") and "FMTransceiver-70cm-bom.csv" in l for l in err.splitlines())
    assert fake.part_creates == []


def test_variants_requires_output_dir(fm, monkeypatch):
    fake = FakeInvenTree()
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, ["--name", "FMTransceiver", "--version", "1.0",
                                     "--variants", "2m,70cm"])
    assert exc.value.code == 2


def test_dry_run_variants(fm, monkeypatch, capsys):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm", extra=("--dry-run",)))
    assert fake.part_creates == []
    assert fake.bom_creates == []
    report = capsys.readouterr().out
    for target in ("FMTransceiver Module rev 1.0",
                   "FMTransceiver 2m Module rev 1.0",
                   "FMTransceiver 70cm Module rev 1.0",
                   "FMTransceiver PCB rev 1.0",
                   "FMTransceiver SMT Stencil rev 1.0"):
        assert target in report


def test_dry_run_variants_flags_non_template_module(fm, monkeypatch, capsys):
    fake = FakeInvenTree()
    fake.add_part(name="FMTransceiver Module", revision="1.0", is_template=False)
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm", extra=("--dry-run",)))
    assert exc.value.code == 1
    assert "not a template" in capsys.readouterr().out
    assert fake.part_creates == []


# ---------------------------------------------------------------------------
# Old path unchanged
# ---------------------------------------------------------------------------

def test_no_variants_path_unchanged(tmp_path, monkeypatch):
    csv_file = tmp_path / "P-bom.csv"
    csv_file.write_text(_csv(COMMON))
    img = tmp_path / "img.png"
    img.write_text("x")
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, [
        "--csv_file", str(csv_file), "--name", "P", "--version", "1.0",
        "--pcb_image", str(img), "--assembly_image", str(img),
        "--stencil_image", str(img), "--output_dir", str(tmp_path),
        "--no-pcb-supplier",
    ])
    assert fake.part_creates == [
        {"category": fake.part_creates[0]["category"], "name": "P PCB",
         "revision": "1.0", "component": True},
        {"category": fake.part_creates[1]["category"], "name": "P Module",
         "revision": "1.0", "component": True, "assembly": True, "trackable": True},
        {"category": fake.part_creates[2]["category"], "name": "P SMT Stencil",
         "revision": "1.0", "component": True},
    ]
    module = fake.by_name("P Module")
    pcb = fake.by_name("P PCB")
    # Legacy payloads are unchanged: no "inherited" key at all
    assert fake.bom_creates == [
        {"part": module.pk, "sub_part": pcb.pk, "reference": "", "quantity": 1},
        {"part": module.pk, "sub_part": fake.component_parts["C1525"].pk,
         "reference": "C1", "quantity": 1},
        {"part": module.pk, "sub_part": fake.component_parts["C17414"].pk,
         "reference": "R1", "quantity": 1},
    ]
    assert len(fake.attach_calls) == 1
    assert fake.attach_calls[0][1:] == (pcb, module, fake.by_name("P SMT Stencil"), str(tmp_path))


def test_no_variants_still_requires_csv(monkeypatch, tmp_path):
    fake = FakeInvenTree()
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, ["--name", "P", "--version", "1.0"])
    assert exc.value.code == 2


def test_empty_variants_uses_legacy_path(tmp_path, monkeypatch):
    """--variants "" (workflow input unset) behaves like no --variants."""
    csv_file = tmp_path / "P-bom.csv"
    csv_file.write_text(_csv(COMMON))
    img = tmp_path / "img.png"
    img.write_text("x")
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, [
        "--csv_file", str(csv_file), "--name", "P", "--version", "1.0",
        "--pcb_image", str(img), "--assembly_image", str(img),
        "--variants", "", "--no-pcb-supplier",
    ])
    assert [c["name"] for c in fake.part_creates] == ["P PCB", "P Module", "P SMT Stencil"]


def test_bom_key_import_sanity():
    # bom_export re-uses the shared key; guard against accidental divergence
    assert bom_export.bom_key is bom_key


def test_attach_kibot_outputs_skips_none_targets(tmp_path):
    """Variant mode passes pcb/stencil=None for all but the first folder."""
    from inventree_sync.attachments import attach_kibot_outputs

    for name in ("P-3D.step", "P-3D_top.png", "P-stencil_top.svg",
                 "P-schematic.pdf", "P-bom.csv"):
        (tmp_path / name).write_text("x")
    assembly = MagicMock(pk=2)
    assembly.getAttachments.return_value = []
    attach_kibot_outputs(MagicMock(), None, assembly, None, tmp_path)
    uploaded = sorted(Path(c.args[0]).name for c in assembly.uploadAttachment.call_args_list)
    assert uploaded == ["P-bom.csv", "P-schematic.pdf"]


def test_min_stock_max_wins_across_regrouped_variants():
    """Same InvenTree Part on differently grouped lines (separate Part
    objects after matching): the highest need over all variants is saved,
    and a later variant never overwrites it with a lower value."""
    from bom_export import _max_need_entries, _update_min_stock
    from inventree_sync.models import BomEntry

    saved: list[tuple[str, int]] = []

    def part(label):
        p = MagicMock(pk=42, minimum_stock=0)
        p.save.side_effect = lambda d: saved.append((label, d["minimum_stock"]))
        return p

    default_part, slot_part = part("default"), part("Slot")
    boms = {
        "default": [BomEntry("R201 R202 R301 R302", 4, "R", "5k1", "R_0805",
                             inventree_part=[default_part])],
        "Slot": [BomEntry("R301 R302", 2, "R", "5k1", "R_0805",
                          inventree_part=[slot_part])],
    }
    _update_min_stock(_max_need_entries(boms), 10)
    assert saved == [("default", 40)]


def test_invalid_variants_annotation_escaped(fm, monkeypatch, capsys):
    (Path.cwd() / "FMTransceiver.kicad_pro").write_text(
        '{"schematic": {"variants": [{"name": "2m"}]}}')
    with pytest.raises(SystemExit):
        run_main(monkeypatch, FakeInvenTree(), variant_argv(fm, "2m,7%0\n::warning::x"))
    err = [l for l in capsys.readouterr().err.splitlines() if l.startswith("::")]
    assert len(err) == 1 and err[0].startswith("::error::")
    assert "%0A" in err[0] and "%25" in err[0]


def _lines(fake, part):
    """Own BomItems of *part* as {(sub_part_name, reference): inherited}."""
    names = {p.pk: p.name for p in [*fake.parts, *fake.component_parts.values()]}
    return {(names[b["sub_part"]], b["reference"]): bool(b.get("inherited", False))
            for b in fake.items_for(part)}


def test_legacy_module_set_to_template_is_reconciled(fm, monkeypatch):
    """Recovery path of the VariantSyncError message: a legacy non-variant
    'FMTransceiver Module' (non-inherited PCB + 2m BOM) is set to Template
    by hand. The next sync must mark the PCB + common lines inherited and
    drop the variant-specific ones, so both variants inherit correctly."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))  # creates parts
    template = fake.by_name("FMTransceiver Module")
    pcb = fake.by_name("FMTransceiver PCB")
    # Rewrite the template BOM into the legacy shape: everything of 2m,
    # nothing inherited, plus a stale line and a duplicate.
    sa818v = fake.component_parts["C3001504"]
    fake.bom = [b for b in fake.bom if b["part"] != template.pk]
    for sub, ref in [(pcb.pk, ""), (fake.component_parts["C1525"].pk, "C1"),
                     (fake.component_parts["C17414"].pk, "R1"), (sa818v.pk, "U101"),
                     (fake.component_parts["C1525"].pk, "C1")]:
        fake.bom.append({"part": template.pk, "sub_part": sub, "reference": ref, "quantity": 1})
    fake.bom_saves.clear()
    fake.bom_deletes.clear()

    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert _lines(fake, template) == {
        ("FMTransceiver PCB", ""): True, ("C1525", "C1"): True, ("C17414", "R1"): True}
    assert sorted(d[2] for d in fake.bom_deletes) == ["C1", "U101"]  # duplicate + stale
    # Each variant: inherited lines + own lines == its full BOM
    for v, own in (("2m", {"C3001504", "139-LFCN-180"}), ("70cm", {"C3001505", "139-LFCN-490"})):
        vp = fake.by_name(f"FMTransceiver {v} Module")
        assert {k[0] for k, inh in _lines(fake, vp).items()} == own
        assert not any(_lines(fake, vp).values())


def test_variant_added_at_same_revision_reconciles(fm, monkeypatch):
    """'2m' alone first (template = whole 2m BOM), then '2m,70cm' at the same
    revision: U101/FL101 of 2m must leave the template and move to the 2m
    variant, otherwise 70cm would inherit SA818V + LFCN-180."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m"))
    template = fake.by_name("FMTransceiver Module")
    v2m = fake.by_name("FMTransceiver 2m Module")
    assert {k[0] for k in _lines(fake, template)} == {
        "FMTransceiver PCB", "C1525", "C17414", "C3001504", "139-LFCN-180"}
    assert _lines(fake, v2m) == {}

    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert _lines(fake, template) == {
        ("FMTransceiver PCB", ""): True, ("C1525", "C1"): True, ("C17414", "R1"): True}
    assert {k[0] for k in _lines(fake, v2m)} == {"C3001504", "139-LFCN-180"}
    v70 = fake.by_name("FMTransceiver 70cm Module")
    assert {k[0] for k in _lines(fake, v70)} == {"C3001505", "139-LFCN-490"}

    # Idempotent from here on
    saves, deletes, creates = len(fake.bom_saves), len(fake.bom_deletes), len(fake.bom_creates)
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert (len(fake.bom_saves), len(fake.bom_deletes), len(fake.bom_creates)) == \
        (saves, deletes, creates)


def test_variant_removed_at_same_revision_aborts(fm, monkeypatch, capsys):
    """'2m,70cm' then '2m' at the same revision: the 70cm Part would keep
    inheriting the grown common lines (SA818V + its own SA818U). Abort
    before touching any BomItem."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    snapshot = [dict(b) for b in fake.bom]
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert any(l.startswith("::error::") and "FMTransceiver 70cm Module" in l
               for l in err.splitlines())
    assert fake.bom == snapshot


def test_matching_errors_skip_bom_reconcile(fm, monkeypatch):
    """A Part that could not be resolved (transient API error) must not make
    reconcile_bom delete its existing line."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    snapshot = [dict(b) for b in fake.bom]

    def failing_match(api, entries, collector=None, reporter=None):
        for e in entries:
            if e.reference == "C1":
                e.inventree_part = []
                collector.add("Parts", "C1", "SupplierPart lookup failed")

    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"), match=failing_match)
    assert exc.value.code == 1
    assert fake.bom == snapshot and fake.bom_deletes == []


def test_reconcile_never_touches_inherited_template_lines(monkeypatch):
    """A variant's BOM list includes its template's inherited lines; the
    variant reconcile must not delete them."""

    fake = FakeInvenTree()
    template = fake.add_part(name="T", is_template=True)
    variant = fake.add_part(name="V", variant_of=template.pk)
    fake.bom.append({"part": template.pk, "sub_part": 1, "reference": "C1",
                     "quantity": 1, "inherited": True})
    with patch("bom_export.BomItem") as BI:
        BI.list.side_effect = fake.bom_list
        BI.create.side_effect = fake.bom_create
        reconcile_bom(MagicMock(), variant, None, [], inherited=False)
    assert fake.bom_deletes == [] and len(fake.bom) == 1


def test_reconcile_fixes_quantity(monkeypatch):

    fake = FakeInvenTree()
    asm = fake.add_part(name="A")
    fake.bom.append({"part": asm.pk, "sub_part": 7, "reference": "R1", "quantity": 1})
    entry = SimpleNamespace(reference="R1", qty=3, inventree_part=[MagicMock(pk=7)])
    with patch("bom_export.BomItem") as BI:
        BI.list.side_effect = fake.bom_list
        BI.create.side_effect = fake.bom_create
        reconcile_bom(MagicMock(), asm, None, [entry], inherited=False)
    assert fake.bom_saves == [(7, "R1", {"quantity": 3})] and fake.bom_creates == []



def test_dry_run_flags_orphan_variant(fm, monkeypatch, capsys):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    creates = len(fake.part_creates)
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m", extra=("--dry-run",)))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "FMTransceiver 70cm Module" in out and "not in --variants" in out
    assert len(fake.part_creates) == creates



def test_variant_list_error_aborts_before_changes(fm, monkeypatch, capsys):
    """inventree's list() returns [] on HTTP errors unless raise_error=True;
    a failed variant lookup must abort, not look like 'no orphans'."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    snapshot, creates = [dict(b) for b in fake.bom], len(fake.part_creates)
    fake.fail_part_list = True
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m"))
    assert exc.value.code == 1
    assert "Could not list the variants" in capsys.readouterr().err
    assert fake.bom == snapshot and len(fake.part_creates) == creates


def test_orphan_check_runs_before_new_variant_is_created(tmp_path, monkeypatch):
    """Drop 70cm and add 23cm at the same revision: abort without creating
    a stray '23cm' Part."""
    monkeypatch.chdir(tmp_path)
    boms = dict(FM_BOMS)
    boms["23cm"] = COMMON + [("U101", "SA868", 1, "C999", "")]
    out = make_output(tmp_path, "FMTransceiver", boms)
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(out, "2m,70cm"))
    with pytest.raises(SystemExit):
        run_main(monkeypatch, fake, variant_argv(out, "2m,23cm"))
    assert not any("23cm" in c["name"] for c in fake.part_creates)


def test_orphan_check_post_filters_variant_of(fm, monkeypatch):
    """A server that ignores the variant_of filter must not cause a false
    abort (all Parts returned)."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    fake.ignore_filters = True
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))  # no SystemExit


def test_bom_list_error_does_not_duplicate_lines(fm, monkeypatch):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    snapshot = [dict(b) for b in fake.bom]
    fake.fail_bom_list = True
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert exc.value.code == 1
    assert fake.bom == snapshot


@pytest.mark.parametrize("content, ok", [
    ("", False),                                   # zero-byte (failed export)
    ("Row,Description\n1,x\n", False),             # header-less / foreign CSV
    (_csv([]), True),                              # header-only: all parts DNP
])
def test_variant_bom_csv_validated(fm, monkeypatch, capsys, content, ok):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    snapshot = [dict(b) for b in fake.bom]
    (fm / "70cm" / "FMTransceiver-70cm-bom.csv").write_text(content)
    if ok:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
        # All parts DNP in 70cm: nothing is common any more, so the template
        # keeps only the PCB and 70cm owns no lines.
        assert {k[0] for k in _lines(fake, fake.by_name("FMTransceiver Module"))} == \
            {"FMTransceiver PCB"}
        assert _lines(fake, fake.by_name("FMTransceiver 70cm Module")) == {}
        assert fake.bom != snapshot
        return
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert exc.value.code == 1
    assert "not a KiBot BOM CSV" in capsys.readouterr().err
    assert fake.bom == snapshot


def _legacy_argv(tmp_path, csv_file, extra=()):
    img = tmp_path / "img.png"
    img.write_text("x")
    return ["--csv_file", str(csv_file), "--name", "FMTransceiver", "--version", "1.0",
            "--pcb_image", str(img), "--assembly_image", str(img),
            "--output_dir", str(tmp_path), "--no-pcb-supplier", *extra]


def test_legacy_sync_rejects_existing_template(fm, tmp_path, monkeypatch, capsys):
    """Dropping --variants after a variant sync at the same revision must not
    turn the template into a 'buildable' legacy assembly."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    snapshot = [dict(b) for b in fake.bom]
    csv_file = fm / "2m" / "FMTransceiver-2m-bom.csv"
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, _legacy_argv(tmp_path, csv_file))
    assert exc.value.code == 1
    assert "variant template" in capsys.readouterr().err
    assert fake.bom == snapshot


def test_legacy_dry_run_flags_existing_template(fm, tmp_path, monkeypatch):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    csv_file = fm / "2m" / "FMTransceiver-2m-bom.csv"
    reporters = []

    class Recording(bom_export.DryRunReporter):
        def __init__(self):
            super().__init__()
            reporters.append(self)

    monkeypatch.setattr(bom_export, "DryRunReporter", Recording)
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, _legacy_argv(tmp_path, csv_file, ("--dry-run",)))
    assert exc.value.code == 1
    fails = [r for r in reporters[0].records if r.action == "FAIL"]
    assert [r.category for r in fails] == ["Assembly"]
    assert "variant template" in fails[0].detail


def test_reconcile_sums_repeated_rows():

    fake = FakeInvenTree()
    asm = fake.add_part(name="A")
    part = MagicMock(pk=7)
    rows = [SimpleNamespace(reference="R1", qty=1, inventree_part=[part]) for _ in range(2)]
    with patch("bom_export.BomItem") as BI:
        BI.list.side_effect = fake.bom_list
        BI.create.side_effect = fake.bom_create
        reconcile_bom(MagicMock(), asm, None, rows, inherited=False)
    assert [(b["reference"], b["quantity"]) for b in fake.bom_creates] == [("R1", 2)]



def reconcile_bom(api, assembly, pcb, entries, *, inherited):
    """Single-Part plan + apply (production reconciles all Parts together)."""
    bom_export.apply_bom_plans(
        api, [bom_export.plan_bom(api, assembly, pcb, entries, inherited=inherited)])


def _effective(fake, part):
    """(sub_part, reference) lines a Part really has: own + inherited from
    its template, as InvenTree would build it."""
    rows = [(b["sub_part"], b["reference"]) for b in fake.bom if b["part"] == part.pk]
    if getattr(part, "variant_of", None):
        rows += [(b["sub_part"], b["reference"]) for b in fake.bom
                 if b["part"] == part.variant_of and b.get("inherited")]
    return rows


def test_orphan_check_compares_revision(fm, monkeypatch, capsys):
    """A child with an expected name but another revision is never
    reconciled by this sync, so it must abort it."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    template = fake.by_name("FMTransceiver Module")
    fake.add_part(name="FMTransceiver 2m Module", revision="0.9", variant_of=template.pk)
    snapshot = [dict(b) for b in fake.bom]
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert any(l.startswith("::error::") and "FMTransceiver 2m Module rev 0.9" in l
               for l in err.splitlines())
    assert fake.bom == snapshot


def test_all_boms_read_before_first_write(fm, monkeypatch):
    """'2m' then '2m,70cm': the template must lose U101/FL101. If reading
    the 70cm BOM fails, nothing may be written (not even the template)."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m"))
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))  # creates 70cm Part
    # Go back to the '2m'-only partition by hand, then fail 70cm's BOM read
    template = fake.by_name("FMTransceiver Module")
    v70 = fake.by_name("FMTransceiver 70cm Module")
    fake.bom = [b for b in fake.bom if b["part"] != template.pk]
    for sub, ref in [(fake.by_name("FMTransceiver PCB").pk, ""),
                     (fake.component_parts["C1525"].pk, "C1"),
                     (fake.component_parts["C17414"].pk, "R1"),
                     (fake.component_parts["C3001504"].pk, "U101")]:
        fake.bom.append({"part": template.pk, "sub_part": sub, "reference": ref,
                         "quantity": 1, "inherited": True})
    snapshot = [dict(b) for b in fake.bom]
    creates, saves, deletes = len(fake.bom_creates), len(fake.bom_saves), len(fake.bom_deletes)
    fake.fail_bom_list_for = {v70.pk}
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert exc.value.code == 1
    assert fake.bom == snapshot
    assert (len(fake.bom_creates), len(fake.bom_saves), len(fake.bom_deletes)) == \
        (creates, saves, deletes)


def test_interrupted_write_never_doubles_a_line_and_rerun_heals(fm, monkeypatch, caplog):
    """'2m,70cm' then '2m' alone is not allowed (orphan), so use the other
    direction: '2m' then '2m,70cm' moves U101/FL101 from the template to
    the 2m variant. Fail the second create: deletes ran first, so 2m's
    effective BOM may miss a line but never has one twice. A re-run heals."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m"))
    fake.fail_creates_after = len(fake.bom_creates) + 1  # 2nd create fails
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    assert exc.value.code == 1
    assert "interrupted" in caplog.text and "re-run it to complete" in caplog.text
    v2m = fake.by_name("FMTransceiver 2m Module")
    eff = _effective(fake, v2m)
    assert len(eff) == len(set(eff)), f"line counted twice: {eff}"

    fake.fail_creates_after = None
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    names = {p.pk: p.name for p in [*fake.parts, *fake.component_parts.values()]}
    assert sorted(names[s] for s, _ in _effective(fake, v2m)) == sorted(
        ["FMTransceiver PCB", "C1525", "C17414", "C3001504", "139-LFCN-180"])


def test_dry_run_flags_variant_with_other_revision(fm, monkeypatch):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    template = fake.by_name("FMTransceiver Module")
    fake.add_part(name="FMTransceiver 2m Module", revision="0.9", variant_of=template.pk)
    reporters = []

    class Recording(bom_export.DryRunReporter):
        def __init__(self):
            super().__init__()
            reporters.append(self)

    monkeypatch.setattr(bom_export, "DryRunReporter", Recording)
    with pytest.raises(SystemExit):
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm", extra=("--dry-run",)))
    fails = [r for r in reporters[0].records if r.action == "FAIL"]
    assert any("rev 0.9" in r.detail for r in fails)


def test_apply_bom_plans_orders_passes_across_parts():
    """All deletes (any Part) before lowering updates before raising updates
    before creates, regardless of plan order (template plan comes first)."""
    calls = []

    def item(label, **attrs):
        it = SimpleNamespace(sub_part=1, reference=label, **attrs)
        it.delete = lambda: calls.append(("delete", label))
        it.save = lambda data: calls.append(("save", label))
        return it

    template_plan = bom_export.BomPlan(SimpleNamespace(pk=1, name="T"))
    template_plan.updates.append((item("T-qty-up", quantity=1, inherited=True), {"quantity": 2}))
    template_plan.updates.append((item("T-inherit-on", quantity=1, inherited=False), {"inherited": True}))
    template_plan.creates.append({"reference": "T-new"})
    variant_plan = bom_export.BomPlan(SimpleNamespace(pk=2, name="V"))
    variant_plan.deletes.append((item("V-gone"), "not in the KiCad BOM"))
    variant_plan.updates.append((item("V-qty-down", quantity=2, inherited=False), {"quantity": 1}))

    with patch("bom_export.BomItem") as BI:
        BI.create.side_effect = lambda api, payload: calls.append(("create", payload["reference"]))
        bom_export.apply_bom_plans(MagicMock(), [template_plan, variant_plan])
    assert calls == [("delete", "V-gone"), ("save", "V-qty-down"),
                     ("save", "T-qty-up"), ("save", "T-inherit-on"), ("create", "T-new")]


def test_interrupted_move_variant_to_template_never_doubles(fm, monkeypatch):
    """70cm becomes equal to 2m, so U101/FL101 move from both variants to
    the template (deletes on the variants, creates on the template). A
    failing template create must not leave both the inherited line and a
    variant's own line; a re-run heals."""
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    (fm / "70cm" / "FMTransceiver-70cm-bom.csv").write_text(_csv(FM_BOMS["2m"]))
    fake.fail_creates_after = len(fake.bom_creates) + 1  # 2nd create fails
    with pytest.raises(SystemExit):
        run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    for v in ("2m", "70cm"):
        eff = _effective(fake, fake.by_name(f"FMTransceiver {v} Module"))
        assert len(eff) == len(set(eff)), f"{v}: line counted twice: {eff}"

    fake.fail_creates_after = None
    run_main(monkeypatch, fake, variant_argv(fm, "2m,70cm"))
    template = fake.by_name("FMTransceiver Module")
    assert {k[0] for k in _lines(fake, template)} == {
        "FMTransceiver PCB", "C1525", "C17414", "C3001504", "139-LFCN-180"}
    for v in ("2m", "70cm"):
        assert _lines(fake, fake.by_name(f"FMTransceiver {v} Module")) == {}


# ---------------------------------------------------------------------------
# Per-reference split: DeviceTester v2.0 (default + Slot)
# ---------------------------------------------------------------------------

def _dt(ref, value, lcsc="", mouser=""):
    return (ref, value, len(ref.split()), lcsc, mouser)


DT_BOMS = {
    "default": [
        _dt("C101 C201 C301", "100u", "C132558"), _dt("D101 D201 D301", "LED", "C84256"),
        _dt("J303", "Conn_01x02_Pin"), _dt("J202", "Conn_01x04", "C2691448"),
        _dt("J203", "Conn_02x10", mouser="798-PCN1020P254DS72"),
        _dt("J302", "Conn_02x10", mouser="798-PCN10C20S254DS72"),
        _dt("J101", "Screw_Terminal", "C5349557"), _dt("J201 J301", "USB_C", "C2988369"),
        _dt("R203 R303", "1k", "C17513"), _dt("R101", "2k2", "C17520"),
        _dt("R201 R202 R301 R302", "5k1", "C27834"),
    ],
    "Slot": [
        _dt("C101 C301", "100u", "C132558"), _dt("D101 D301", "LED", "C84256"),
        _dt("J303", "Conn_01x02_Pin"),
        _dt("J302", "Conn_02x10", mouser="798-PCN10C20S254DS72"),
        _dt("J101", "Screw_Terminal", "C5349557"), _dt("J301", "USB_C", "C2988369"),
        _dt("R303", "1k", "C17513"), _dt("R101", "2k2", "C17520"),
        _dt("R301 R302", "5k1", "C27834"),
    ],
}


@pytest.fixture
def dt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return make_output(tmp_path, "DeviceTester", DT_BOMS)


def _effective_units(fake, part) -> Counter:
    """Per-reference units of a Part's effective BOM (own + inherited)."""
    lines = [(b["sub_part"], b["reference"], b["quantity"]) for b in fake.bom
             if b["part"] == part.pk
             or (b["part"] == getattr(part, "variant_of", None) and b.get("inherited"))]
    return _per_reference(lines)


def _set_row_level_partition(fake):
    """Rewrite the BOMs into the coarse partition of the old row-level split
    (a KiBot row is common only if it is identical in every variant)."""
    template = fake.by_name("DeviceTester Module")
    pcb = fake.by_name("DeviceTester PCB")
    parts = {"default": fake.by_name("DeviceTester Module (default)"),
             "Slot": fake.by_name("DeviceTester Slot Module")}
    common = [r for r in DT_BOMS["default"] if r in DT_BOMS["Slot"]]
    fake.bom = [{"part": template.pk, "sub_part": pcb.pk, "reference": "",
                 "quantity": 1, "inherited": True}]

    def add(part, rows, inherited):
        for ref, _val, qty, lcsc, mouser in rows:
            if lcsc or mouser:
                fake.bom.append({"part": part.pk, "sub_part": fake.component_parts[lcsc or mouser].pk,
                                 "reference": ref, "quantity": qty, "inherited": inherited})

    add(template, common, True)
    for v, vpart in parts.items():
        add(vpart, [r for r in DT_BOMS[v] if r not in common], False)
    return template, parts


def test_devicetester_split_per_reference(dt, monkeypatch):
    fake = FakeInvenTree()
    run_main(monkeypatch, fake, variant_argv(dt, "default,Slot", name="DeviceTester"))
    template = fake.by_name("DeviceTester Module")
    refs = sorted(r for (_n, r) in _lines(fake, template) if r)
    assert refs == sorted(["C101 C301", "D101 D301", "J302", "J101", "J301",
                           "R303", "R101", "R301 R302"])  # J303 has no SKU
    assert sorted(r for (_n, r) in _lines(fake, fake.by_name("DeviceTester Module (default)"))) == \
        sorted(["C201", "D201", "J202", "J203", "J201", "R203", "R201 R202"])
    assert _lines(fake, fake.by_name("DeviceTester Slot Module")) == {}
    _assert_inherited_plus_own(fake, "DeviceTester", DT_BOMS)


def test_resync_moves_row_level_partition_to_per_reference(dt, monkeypatch):
    """DeviceTester rev 2.0 was synced with the old row-level split. A
    re-sync moves it to the per-reference split and is idempotent after."""
    fake = FakeInvenTree()
    argv = variant_argv(dt, "default,Slot", name="DeviceTester")
    run_main(monkeypatch, fake, argv)  # creates the Parts
    want = sorted((b["part"], b["sub_part"], b["reference"], b["quantity"],
                   bool(b.get("inherited"))) for b in fake.bom)
    template, parts = _set_row_level_partition(fake)
    # As seen in InvenTree for rev 2.0: 4 / 7 / 5 lines
    assert len(_lines(fake, template)) == 1 + 3  # PCB + J302, J101, R101
    assert len(_lines(fake, parts["default"])) == 7
    assert len(_lines(fake, parts["Slot"])) == 5
    fake.bom_creates.clear()
    fake.bom_deletes.clear()

    run_main(monkeypatch, fake, argv)
    got = sorted((b["part"], b["sub_part"], b["reference"], b["quantity"],
                  bool(b.get("inherited"))) for b in fake.bom)
    assert got == want
    _assert_inherited_plus_own(fake, "DeviceTester", DT_BOMS)
    # every grouped row of both variants left its old Part
    assert sorted(ref for _p, _s, ref in fake.bom_deletes) == sorted(
        ["C101 C201 C301", "D101 D201 D301", "J201 J301", "R203 R303", "R201 R202 R301 R302",
         "C101 C301", "D101 D301", "J301", "R303", "R301 R302"])

    counts = (len(fake.bom_creates), len(fake.bom_deletes), len(fake.bom_saves))
    run_main(monkeypatch, fake, argv)
    assert (len(fake.bom_creates), len(fake.bom_deletes), len(fake.bom_saves)) == counts


def test_interrupted_resync_never_doubles_a_reference(dt, monkeypatch):
    """The re-split deletes "C101 C201 C301" on the default variant and
    creates "C101 C301" on the template: (sub_part, reference) differ, so
    the per-reference view must be checked. Interrupted: parts may be
    missing, never counted twice; a re-run heals."""
    fake = FakeInvenTree()
    argv = variant_argv(dt, "default,Slot", name="DeviceTester")
    run_main(monkeypatch, fake, argv)
    for fail_after in range(0, 12, 3):
        _template, parts = _set_row_level_partition(fake)
        fake.fail_creates_after = len(fake.bom_creates) + fail_after
        with pytest.raises(SystemExit):
            run_main(monkeypatch, fake, argv)
        for v, vpart in parts.items():
            units = _effective_units(fake, vpart)
            assert all(n == 1 for n in units.values()), f"{v}: doubled {units}"
        # Re-run from exactly this interrupted state
        fake.fail_creates_after = None
        run_main(monkeypatch, fake, argv)
        _assert_inherited_plus_own(fake, "DeviceTester", DT_BOMS)
