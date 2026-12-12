"""Tests for scripts/shared_stencil.py."""
from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared_stencil import (  # noqa: E402
    StencilError,
    gerber_objects,
    share_stencil,
    svg_objects,
)

SCRIPT = Path(__file__).resolve().parents[1] / "shared_stencil.py"

P = "DeviceTester"

PAD_A = '<path style="fill:#000000; stroke:none;" d="M 1,1 2,1 2,2 1,2 Z"/>'
PAD_B = '<path style="fill:#000000; stroke:none;" d="M 5,5 6,5 6,6 5,6 Z"/>'
PAD_C = '<path style="fill:#000000; stroke:none;" d="M 9,9 9.5,9 9.5,9.5 9,9.5 Z"/>'


def svg(*elements: str, date: str = "2026-12-10T10:00:00") -> str:
    return (
        '<?xml version="1.0" standalone="no"?>\n'
        f"<title>SVG Image created as x-F_Paste.svg date {date} </title>\n"
        '<g style="fill:#000000;">\n' + "\n".join(elements) + "\n</g>\n</svg>\n"
    )


GERBER_HEAD = (
    "G04 #@! TF.CreationDate,{date}*\n"
    "%FSLAX46Y46*%\n"
    "G04 Created by KiCad date {date}*\n"
    "%MOMM*%\n%LPD*%\nG01*\n"
    "G04 APERTURE LIST*\n"
)
FLASH_A = ("R,1.240000X0.600000", "X172679000Y-93116000D03*")
FLASH_B = ("R,0.300000X1.240000", "X172679000Y-91166000D03*")
REGION = "G36*\nX1000Y-1000D02*\nX2000Y-1000D01*\nX2000Y-2000D01*\nX1000Y-1000D01*\nG37*\n"


def gerber(*flashes: tuple[str, str], region: bool = False,
           date: str = "2026-12-10T10:00:00+00:00") -> str:
    """A KiCad-style paste gerber; aperture numbers depend on the flash set,
    like KiCad (only used apertures are defined, numbered from D10)."""
    defs = list(dict.fromkeys(d for d, _ in flashes))
    out = GERBER_HEAD.format(date=date)
    out += "".join(f"%ADD{10 + i}{d}*%\n" for i, d in enumerate(defs))
    out += "G04 APERTURE END LIST*\n"
    for d, coord in flashes:
        out += f"D{10 + defs.index(d)}*\n{coord}\n"
    if region:
        out += REGION
    return out + "M02*\n"


# ---------------------------------------------------------------------------
# Object extraction
# ---------------------------------------------------------------------------

def test_svg_objects_ignore_timestamp_and_order():
    a = svg(PAD_A, PAD_B, date="2026-12-10T10:00:00")
    b = svg(PAD_B, PAD_A, date="2026-12-12T07:05:10")
    assert svg_objects(a) == svg_objects(b) == {PAD_A, PAD_B}


def test_gerber_objects_independent_of_aperture_numbering():
    # Without FLASH_A, KiCad numbers FLASH_B's aperture D10 instead of D11.
    both = gerber_objects(gerber(FLASH_A, FLASH_B))
    only_b = gerber_objects(gerber(FLASH_B))
    assert only_b < both
    assert len(both) == 2


def test_gerber_objects_ignore_timestamps():
    assert gerber_objects(gerber(FLASH_A, date="2026-12-10T10:00:00+00:00")) == \
        gerber_objects(gerber(FLASH_A, date="2026-12-12T07:05:10+00:00"))


def test_gerber_region_is_one_object():
    objs = gerber_objects(gerber(FLASH_A, region=True))
    assert len(objs) == 2
    assert gerber_objects(gerber(FLASH_A)) < objs


def _macro_gerber(outline: str) -> str:
    return (GERBER_HEAD.format(date="x")
            + "%AMFreePoly0*\n4,1,4," + outline + ",0.000000*\n%\n"
            + "%ADD10FreePoly0,0.000000*%\nD10*\nX1000Y-1000D03*\nM02*\n")


def test_gerber_macro_body_is_part_of_the_aperture():
    small = "0,0,1,0,1,1,0,1,0,0"
    big = "0,0,2,0,2,2,0,2,0,0"
    assert gerber_objects(_macro_gerber(small)) == gerber_objects(_macro_gerber(small))
    assert gerber_objects(_macro_gerber(small)) != gerber_objects(_macro_gerber(big))
    assert len(gerber_objects(_macro_gerber(big))) == 1


def test_renumbered_macro_with_same_shape_matches():
    shape = "0,0,1,0,1,1,0,1,0,0"
    renamed = _macro_gerber(shape).replace("FreePoly0", "FreePoly1")
    assert gerber_objects(renamed) == gerber_objects(_macro_gerber(shape))


def _arc_gerber(mode_lines: str) -> str:
    return (GERBER_HEAD.format(date="x") + "%ADD10C,0.100000*%\nD10*\nG75*\n"
            + "X0Y0D02*\n" + mode_lines + "M02*\n")


def test_arc_direction_is_part_of_a_draw():
    cw = gerber_objects(_arc_gerber("G02*\nX2000Y0I1000J0D01*\n"))
    ccw = gerber_objects(_arc_gerber("G03*\nX2000Y0I1000J0D01*\n"))
    inline_ccw = gerber_objects(_arc_gerber("G03X2000Y0I1000J0D01*\n"))
    line = gerber_objects(_arc_gerber("G01*\nX2000Y0D01*\n"))
    assert cw != ccw
    assert ccw == inline_ccw
    assert len(cw) == len(line) == 1 and cw != line


def test_region_keeps_interpolation_mode_in_effect_at_g36():
    body = "G36*\nX0Y0D02*\nX2000Y0I1000J0D01*\nX0Y0D01*\nG37*\n"
    cw = gerber_objects(_arc_gerber("G02*\n" + body))
    ccw = gerber_objects(_arc_gerber("G03*\n" + body))
    assert cw != ccw
    # A mode set inside a region carries on after G37
    after = gerber_objects(_arc_gerber(
        "G36*\nG03*\nX0Y0D02*\nX1Y1D01*\nG37*\nX2000Y0I1000J0D01*\n"))
    assert any(o[0] == "arc" and o[3] == "G03" for o in after)


def test_single_line_macro_does_not_swallow_following_lines():
    text = (GERBER_HEAD.format(date="x") + "%AMDot*1,1,0.5,0,0*%\n"
            "%ADD10Dot*%\nD10*\nX1Y-1D03*\n%ADD11C,0.1*%\nD11*\nX2Y-2D03*\nM02*\n")
    objs = gerber_objects(text)
    assert len(objs) == 2
    assert any("1,1,0.5" in o[2][1] for o in objs)


# ---------------------------------------------------------------------------
# Modal gerber state: X/Y, format and unit are resolved before comparing
# ---------------------------------------------------------------------------

def _g(body: str, fs: str = "%FSLAX46Y46*%", mo: str = "%MOMM*%") -> str:
    return (f"{fs}\n{mo}\n%LPD*%\nG01*\n%ADD10C,0.500000*%\n"
            f"%ADD11R,1.000000X0.500000*%\nD10*\n{body}M02*\n")


def test_copilot_modal_coordinate_example():
    """X0Y0D02 + X1000000D03 flashes at (1 mm, 0); after X0Y2000000D02 the
    same text flashes at (1 mm, 2 mm). They must not compare equal."""
    at_origin = gerber_objects(_g("X0Y0D02*\nX1000000D03*\n"))
    two_mm_up = gerber_objects(_g("X0Y2000000D02*\nX1000000D03*\n"))
    assert at_origin != two_mm_up
    assert at_origin == gerber_objects(_g("X1000000Y0D03*\n"))
    assert two_mm_up == gerber_objects(_g("X1000000Y2000000D03*\n"))


# Semantically equal rewrites: must compare EQUAL to the reference.
_REFERENCE = ("X1000000Y2000000D03*\n"
              "X0Y0D02*\nX3000000Y0D01*\n"
              "G75*\nG02*\nX5000000Y0I1000000J0D01*\nG01*\n"
              "G36*\nX0Y-1000000D02*\nX1000000Y-1000000D01*\n"
              "X1000000Y-2000000D01*\nX0Y-1000000D01*\nG37*\n")
_EQUIVALENT = {
    "modal X/Y on flash and draws": (
        "X1000000Y2000000D03*\n"
        "X0Y0D02*\nX3000000D01*\n"
        "G75*\nG02*\nX5000000I1000000J0D01*\nG01*\n"
        "G36*\nX0Y-1000000D02*\nX1000000D01*\n"
        "Y-2000000D01*\nX0Y-1000000D01*\nG37*\n"),
    "inline interpolation prefix": _REFERENCE.replace(
        "G02*\nX5000000Y0I1000000J0D01*\nG01*\n",
        "G02X5000000Y0I1000000J0D01*\nG01*\n"),
    "explicit J0 omitted": _REFERENCE.replace("I1000000J0D01", "I1000000D01"),
    "different object order": (
        "G36*\nX0Y-1000000D02*\nX1000000Y-1000000D01*\n"
        "X1000000Y-2000000D01*\nX0Y-1000000D01*\nG37*\n"
        "X0Y0D02*\nX3000000Y0D01*\n"
        "G75*\nG02*\nX5000000Y0I1000000J0D01*\nG01*\n"
        "X1000000Y2000000D03*\n"),
}

# Mutations: each changes the drawn geometry and must compare DIFFERENT.
_MUTATIONS = {
    "flash moved in Y": _REFERENCE.replace("X1000000Y2000000D03", "X1000000Y2100000D03"),
    "flash moved via modal Y": _REFERENCE.replace(
        "X1000000Y2000000D03*\n", "X0Y100000D02*\nX1000000D03*\n"),
    "line start moved": _REFERENCE.replace("X0Y0D02*\nX3000000Y0D01", "X0Y500000D02*\nX3000000Y0D01"),
    "line end moved": _REFERENCE.replace("X3000000Y0D01", "X3000000Y100000D01"),
    "arc direction flipped": _REFERENCE.replace("G02*\nX5000000", "G03*\nX5000000"),
    "arc centre offset changed": _REFERENCE.replace("I1000000J0", "I1000000J100000"),
    "arc single quadrant": _REFERENCE.replace("G75*", "G74*"),
    "region vertex moved": _REFERENCE.replace("X1000000Y-2000000D01", "X1100000Y-2000000D01"),
    "region vertex moved via modal X": _REFERENCE.replace(
        "X1000000Y-2000000D01", "Y-2000000D01*\nX1100000D01"),
    "flash aperture changed": _REFERENCE.replace(
        "X1000000Y2000000D03*\n", "D11*\nX1000000Y2000000D03*\nD10*\n"),
    "polarity clear": _REFERENCE.replace(
        "X1000000Y2000000D03*\n", "%LPC*%\nX1000000Y2000000D03*\n%LPD*%\n"),
}


@pytest.mark.parametrize("name", sorted(_EQUIVALENT))
def test_equivalent_rewrite_compares_equal(name):
    assert gerber_objects(_g(_EQUIVALENT[name])) == gerber_objects(_g(_REFERENCE))


@pytest.mark.parametrize("name", sorted(_MUTATIONS))
def test_geometry_mutation_is_detected(name):
    mutated = _MUTATIONS[name]
    assert mutated != _REFERENCE, "mutation did not apply"
    assert gerber_objects(_g(mutated)) != gerber_objects(_g(_REFERENCE))


def test_unit_and_format_are_normalised():
    mm6 = gerber_objects(_g("X25400000Y0D03*\n"))
    mm5 = gerber_objects(_g("X2540000Y0D03*\n", fs="%FSLAX45Y45*%"))
    inch = gerber_objects(_g("X1000000Y0D03*\n", fs="%FSLAX46Y46*%", mo="%MOIN*%"))
    assert mm6 == mm5
    # Same coordinate, but the aperture is in inch in one file: different
    assert {o[3:] for o in mm6} == {o[3:] for o in inch}


@pytest.mark.parametrize("body, fs, mo, match", [
    ("X1Y1D03*\n", "%FSLIX46Y46*%", "%MOMM*%", "incremental"),
    ("X1Y1D03*\n", "%FSTAX46Y46*%", "%MOMM*%", "trailing"),
    ("X1Y1D03*\n", "", "%MOMM*%", "before %FS"),
    ("X1Y1D03*\n", "%FSLAX46Y46*%", "", "before %MO"),
    ("X1Y1*\n", "%FSLAX46Y46*%", "%MOMM*%", "unsupported"),
    ("%SRX2Y2I1J1*%\nX1Y1D03*\n%SR*%\n", "%FSLAX46Y46*%", "%MOMM*%", "unsupported"),
    ("G91*\nX1Y1D03*\n", "%FSLAX46Y46*%", "%MOMM*%", "unsupported"),
    ("D01*\n", "%FSLAX46Y46*%", "%MOMM*%", "no current point"),
    ("X1Y1D01*\n", "%FSLAX46Y46*%", "%MOMM*%", "current point"),
    ("G36*\nX1Y1D02*\nX2Y2D03*\nG37*\n", "%FSLAX46Y46*%", "%MOMM*%", "inside a region"),
    ("D99*\nX1Y1D03*\n", "%FSLAX46Y46*%", "%MOMM*%", "undefined aperture"),
])
def test_unsafe_gerber_is_rejected(body, fs, mo, match):
    text = (f"{fs}\n{mo}\n%LPD*%\nG01*\n%ADD10C,0.5*%\nD10*\n{body}M02*\n"
            .replace("\n\n", "\n"))
    with pytest.raises(StencilError, match=match):
        gerber_objects(text, source="x.gtp")


def test_unsafe_variant_gerber_fails_before_any_write(device_tester):
    base, output, _, _ = device_tester
    zip_path = output / "Slot" / "JLCPCB" / f"{P}-Slot-_JLCPCB_compress.zip"
    zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr(f"{P}-F_Paste.gtp", gerber(FLASH_A).replace("%FSLAX46Y46*%", "%FSLIX46Y46*%"))
        z.writestr(f"{P}-B_Paste.gbp", gerber())
    default_svg = output / "default" / f"{P}-stencil_top.svg"
    before = default_svg.read_text()
    with pytest.raises(StencilError, match=r"Slot.*F_Paste\.gtp.*incremental"):
        share_stencil(P, base, output, ["default", "Slot"])
    assert default_svg.read_text() == before


# ---------------------------------------------------------------------------
# share_stencil
# ---------------------------------------------------------------------------

def make_base(root: Path, paste_svg: str, f_paste: str, b_paste: str | None = None) -> Path:
    base = root / "_stencil"
    (base / "JLCPCB").mkdir(parents=True)
    (base / f"{P}-stencil_top.svg").write_text(paste_svg)
    (base / "JLCPCB" / f"{P}-F_Paste.gtp").write_text(f_paste)
    (base / "JLCPCB" / f"{P}-B_Paste.gbp").write_text(b_paste or gerber())
    return base


def make_variant(output: Path, variant: str, paste_svg: str, f_paste: str,
                 b_paste: str | None = None) -> Path:
    stem = P if variant == "default" else f"{P}-{variant}"
    d = output / variant
    (d / "JLCPCB").mkdir(parents=True)
    (d / f"{stem}-stencil_top.svg").write_text(paste_svg)
    (d / f"{stem}-bom.csv").write_text(f"bom of {variant}\n")
    with zipfile.ZipFile(d / "JLCPCB" / f"{stem}-_JLCPCB_compress.zip", "w") as z:
        z.writestr(f"{P}-F_Cu.gtl", f"copper of {variant}\n")
        z.writestr(f"{P}-F_Paste.gtp", f_paste)
        z.writestr(f"{P}-B_Paste.gbp", b_paste or gerber())
        z.writestr(f"{P}-PTH.drl", "drill\n")
    return d


def zip_members(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n).decode() for n in z.namelist()}


@pytest.fixture
def device_tester(tmp_path):
    """default fits everything; Slot drops PAD_B (KiBot removes DNP paste)."""
    base_svg = svg(PAD_A, PAD_B, date="2026-12-12T07:00:00")
    base_gtp = gerber(FLASH_A, FLASH_B, region=True, date="2026-12-12T07:00:00+00:00")
    base = make_base(tmp_path, base_svg, base_gtp)
    output = tmp_path / "output"
    make_variant(output, "default", svg(PAD_A, PAD_B), gerber(FLASH_A, FLASH_B, region=True))
    make_variant(output, "Slot", svg(PAD_A), gerber(FLASH_A))
    return base, output, base_svg, base_gtp


def test_every_variant_gets_the_base_stencil(device_tester):
    base, output, base_svg, base_gtp = device_tester
    share_stencil(P, base, output, ["default", "Slot"])

    for v, stem in (("default", P), ("Slot", f"{P}-Slot")):
        d = output / v
        assert (d / f"{stem}-stencil_top.svg").read_text() == base_svg
        members = zip_members(d / "JLCPCB" / f"{stem}-_JLCPCB_compress.zip")
        assert members[f"{P}-F_Paste.gtp"] == base_gtp
        assert members[f"{P}-B_Paste.gbp"] == gerber()
        # Everything else in the package stays variant-specific
        assert members[f"{P}-F_Cu.gtl"] == f"copper of {v}\n"
        assert members[f"{P}-PTH.drl"] == "drill\n"
        assert list(members) == [f"{P}-F_Cu.gtl", f"{P}-F_Paste.gtp",
                                 f"{P}-B_Paste.gbp", f"{P}-PTH.drl"]
        assert (d / f"{stem}-bom.csv").read_text() == f"bom of {v}\n"


def test_no_warning_when_a_variant_uses_every_base_opening(device_tester):
    base, output, _, _ = device_tester
    assert share_stencil(P, base, output, ["default", "Slot"]) == []


def test_warns_about_base_openings_no_variant_uses(tmp_path):
    """FM-like: no 'default' in the list; PAD_C/FLASH_B fitted only in the base."""
    base = make_base(tmp_path, svg(PAD_A, PAD_C), gerber(FLASH_A, FLASH_B))
    output = tmp_path / "output"
    make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A))
    make_variant(output, "70cm", svg(PAD_A), gerber(FLASH_A))
    warnings = share_stencil(P, base, output, ["2m", "70cm"])
    assert len(warnings) == 2
    assert "stencil_top.svg has 1 drawing element(s)" in warnings[0]
    assert "get paste" not in warnings[0]
    assert "Those pads get paste" in warnings[1]
    assert f"{P}-F_Paste.gtp has 1 paste opening(s)" in warnings[1]
    assert all("2m, 70cm" in w for w in warnings)
    # Still a warning, not an error: the stencil is written
    assert (output / "70cm" / f"{P}-70cm-stencil_top.svg").read_text() == \
        (base / f"{P}-stencil_top.svg").read_text()


def test_cli_prints_warning_annotation(tmp_path):
    base = make_base(tmp_path, svg(PAD_A, PAD_C), gerber(FLASH_A))
    output = tmp_path / "output"
    make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A))
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", P, "--base-dir", str(base),
         "--output-dir", str(output), "2m"],
        capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert any(l.startswith("::warning::Shared stencil:") for l in res.stdout.splitlines())


def test_idempotent(device_tester):
    base, output, _, _ = device_tester
    share_stencil(P, base, output, ["default", "Slot"])
    before = {p: p.read_bytes() for p in output.rglob("*") if p.is_file()}
    share_stencil(P, base, output, ["default", "Slot"])
    assert {p: p.read_bytes() for p in output.rglob("*") if p.is_file()} == before


def test_variant_svg_pad_missing_from_base_fails(tmp_path):
    base = make_base(tmp_path, svg(PAD_A), gerber(FLASH_A))
    output = tmp_path / "output"
    make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A))
    seventy = make_variant(output, "70cm", svg(PAD_A, PAD_C), gerber(FLASH_A))
    original = (seventy / f"{P}-70cm-stencil_top.svg").read_text()

    with pytest.raises(StencilError, match=r"70cm.*stencil_top\.svg.*1 drawing element"):
        share_stencil(P, base, output, ["2m", "70cm"])
    # Checked before anything is replaced
    assert (seventy / f"{P}-70cm-stencil_top.svg").read_text() == original


def test_variant_gerber_pad_missing_from_base_fails(tmp_path):
    base = make_base(tmp_path, svg(PAD_A), gerber(FLASH_A))
    output = tmp_path / "output"
    make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A, FLASH_B))
    with pytest.raises(StencilError, match=r"2m.*F_Paste\.gtp"):
        share_stencil(P, base, output, ["2m"])


def test_variant_b_paste_pad_missing_from_base_fails(tmp_path):
    base = make_base(tmp_path, svg(PAD_A), gerber(FLASH_A), b_paste=gerber(FLASH_A))
    output = tmp_path / "output"
    make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A), b_paste=gerber(FLASH_B))
    with pytest.raises(StencilError, match=r"2m.*B_Paste\.gbp"):
        share_stencil(P, base, output, ["2m"])


def test_loose_paste_gerber_checked_and_replaced(device_tester):
    base, output, _, base_gtp = device_tester
    loose = output / "Slot" / "JLCPCB" / f"{P}-Slot-F_Paste.gtp"
    loose.write_text(gerber(FLASH_A))
    share_stencil(P, base, output, ["default", "Slot"])
    assert loose.read_text() == base_gtp


def test_loose_paste_gerber_with_extra_pad_fails(device_tester):
    base, output, _, _ = device_tester
    (base / "JLCPCB" / f"{P}-F_Paste.gtp").write_text(gerber(FLASH_A))
    loose = output / "Slot" / "JLCPCB" / f"{P}-Slot-F_Paste.gtp"
    loose.write_text(gerber(FLASH_A, FLASH_B))
    with pytest.raises(StencilError, match=r"Slot-F_Paste\.gtp"):
        share_stencil(P, base, output, ["Slot"])


def test_zip_paste_member_without_base_counterpart_fails(device_tester):
    base, output, _, _ = device_tester
    zip_path = output / "Slot" / "JLCPCB" / f"{P}-Slot-_JLCPCB_compress.zip"
    with zipfile.ZipFile(zip_path, "a") as z:
        z.writestr(f"{P}-B_Paste.gtp", gerber(FLASH_A))  # odd extension
    with pytest.raises(StencilError, match=r"B_Paste\.gtp has no base counterpart"):
        share_stencil(P, base, output, ["default", "Slot"])


def test_zip_without_paste_is_left_untouched(device_tester):
    base, output, _, _ = device_tester
    other = output / "Slot" / "extra.zip"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("readme.txt", "hi\n")
    before = other.read_bytes()
    share_stencil(P, base, output, ["default", "Slot"])
    assert other.read_bytes() == before


def test_corrupt_zip_is_a_stencil_error(device_tester):
    base, output, _, _ = device_tester
    (output / "Slot" / "JLCPCB" / f"{P}-Slot-_JLCPCB_compress.zip").write_bytes(b"not a zip")
    default_svg = output / "default" / f"{P}-stencil_top.svg"
    before = default_svg.read_text()
    with pytest.raises(StencilError, match="Cannot read"):
        share_stencil(P, base, output, ["default", "Slot"])
    # default was checked first but not written either
    assert default_svg.read_text() == before


def test_base_gerber_bytes_copied_verbatim(tmp_path):
    crlf = gerber(FLASH_A).replace("\n", "\r\n")
    base = make_base(tmp_path, svg(PAD_A), crlf)
    output = tmp_path / "output"
    d = make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A))
    share_stencil(P, base, output, ["2m"])
    with zipfile.ZipFile(d / "JLCPCB" / f"{P}-2m-_JLCPCB_compress.zip") as z:
        assert z.read(f"{P}-F_Paste.gtp") == crlf.encode()


def test_base_without_b_paste_fails(device_tester):
    base, output, _, _ = device_tester
    (base / "JLCPCB" / f"{P}-B_Paste.gbp").unlink()
    with pytest.raises(StencilError, match=r"lacks paste gerber\(s\) .*B_Paste\.gbp"):
        share_stencil(P, base, output, ["default", "Slot"])


def test_missing_base_file_fails(tmp_path):
    base = make_base(tmp_path, svg(PAD_A), gerber(FLASH_A))
    (base / f"{P}-stencil_top.svg").unlink()
    output = tmp_path / "output"
    make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A))
    with pytest.raises(StencilError, match="stencil_top.svg"):
        share_stencil(P, base, output, ["2m"])


def test_variant_without_paste_gerber_fails(tmp_path):
    base = make_base(tmp_path, svg(PAD_A), gerber(FLASH_A))
    output = tmp_path / "output"
    d = make_variant(output, "2m", svg(PAD_A), gerber(FLASH_A))
    zip_path = d / "JLCPCB" / f"{P}-2m-_JLCPCB_compress.zip"
    zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr(f"{P}-F_Cu.gtl", "copper\n")
    with pytest.raises(StencilError, match=r"2m.*F_Paste\.gtp"):
        share_stencil(P, base, output, ["2m"])


def test_cli_error_annotation(tmp_path):
    base = make_base(tmp_path, svg(PAD_A), gerber(FLASH_A))
    output = tmp_path / "output"
    make_variant(output, "2m", svg(PAD_A, PAD_C), gerber(FLASH_A))
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", P, "--base-dir", str(base),
         "--output-dir", str(output), "2m"],
        capture_output=True, text=True)
    assert res.returncode == 1
    lines = res.stderr.splitlines()
    assert len(lines) == 1 and lines[0].startswith("::error::")
    assert "70cm" not in lines[0] and "2m" in lines[0]


def test_cli_success(device_tester):
    base, output, base_svg, _ = device_tester
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", P, "--base-dir", str(base),
         "--output-dir", str(output), "default", "Slot"],
        capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert (output / "Slot" / f"{P}-Slot-stencil_top.svg").read_text() == base_svg
