"""Tests for scripts/variants.py."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from variants import (  # noqa: E402
    VariantError,
    file_stem,
    load_project_variants,
    parse_variants,
    rename_outputs,
)

SCRIPT = Path(__file__).resolve().parents[1] / "variants.py"


def test_empty_means_no_variants():
    assert parse_variants("", ["Slot"]) == []
    assert parse_variants("  ", ["Slot"]) == []

def test_order_and_whitespace_kept_clean():
    assert parse_variants(" 2m , 70cm ", ["2m", "70cm"]) == ["2m", "70cm"]

def test_default_is_always_allowed():
    assert parse_variants("default,Slot", ["Slot"]) == ["default", "Slot"]

@pytest.mark.parametrize("raw, named", [
    ("70m", "70m"),        # Tippfehler, nicht im Projekt
    ("2m,2m", "2m"),       # Duplikat
    ("v1x", "v1x"),        # kollidiert mit Archiv-Ordnern
    ("a/b", "a/b"),
    ("a b", "a b"),
])
def test_rejects(raw, named):   # Review Focus 5
    with pytest.raises(VariantError, match=re.escape(named)):
        parse_variants(raw, ["2m", "70cm", "v1x", "a/b", "a b"])

def test_load_project_variants(tmp_path):
    p = tmp_path / "X.kicad_pro"
    p.write_text(json.dumps({"schematic": {"variants": [{"name": "Slot", "description": "d"}]}}))
    assert load_project_variants(p) == ["Slot"]

def test_load_project_without_variants(tmp_path):
    p = tmp_path / "X.kicad_pro"; p.write_text("{}")
    assert load_project_variants(p) == []

def test_file_stem():
    assert file_stem("DeviceTester", "default") == "DeviceTester"
    assert file_stem("FMTransceiver", "2m") == "FMTransceiver-2m"


# ---------------------------------------------------------------------------
# Additional coverage beyond the plan's block
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["2m,,70cm", "2m,", ",2m", "2m, ,70cm"])
def test_rejects_empty_entries(raw):
    with pytest.raises(VariantError, match="empty"):
        parse_variants(raw, ["2m", "70cm"])


@pytest.mark.parametrize("name", [
    "a;b", "a$b", "a:b", "a\"b", "a'b", "a*b", "a\\b", ".hidden", "-x", "ä",
    "_proto",  # Jekyll would drop a _-prefixed folder from the website
])
def test_rejects_unsafe_characters(name):
    with pytest.raises(VariantError, match=re.escape(name)):
        parse_variants(name, [name])


def test_accepts_safe_characters():
    names = ["2m", "70cm", "Slot_A", "rev.b", "a+b", "x-y"]
    assert parse_variants(",".join(names), names) == names


def test_tab_inside_name_rejected():
    with pytest.raises(VariantError, match=re.escape("a\tb")):
        parse_variants("a\tb", ["a\tb"])


def test_check_order_v_prefix_before_existence():
    # "v2" is not in the project either, but the v-prefix error wins.
    with pytest.raises(VariantError, match="v\\[0-9\\]|archive|v<digit>"):
        parse_variants("v2", [])



def test_default_not_required_in_project():
    assert parse_variants("default", []) == ["default"]


def test_load_project_real_kicad10_shape(tmp_path):
    p = tmp_path / "FMTransceiver.kicad_pro"
    p.write_text(json.dumps({
        "meta": {"filename": "FMTransceiver.kicad_pro", "version": 3},
        "schematic": {
            "drawing": {},
            "variants": [{"name": "2m"}, {"name": "70cm", "description": "UHF"}],
        },
    }))
    assert load_project_variants(p) == ["2m", "70cm"]


def test_load_project_skips_entries_without_name(tmp_path):
    p = tmp_path / "X.kicad_pro"
    p.write_text(json.dumps({"schematic": {"variants": [{"description": "x"}, {"name": "A"}, {"name": ""}]}}))
    assert load_project_variants(p) == ["A"]


def _run_cli(tmp_path, raw, variants=("2m", "70cm")):
    p = tmp_path / "FMTransceiver.kicad_pro"
    p.write_text(json.dumps({"schematic": {"variants": [{"name": v} for v in variants]}}))
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--project", str(p), "--variants", raw],
        capture_output=True, text=True, check=False,
    )


def test_cli_success_prints_one_per_line(tmp_path):
    r = _run_cli(tmp_path, " 70cm , default,2m")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["70cm", "default", "2m"]


def test_cli_failure_exit_1_with_name_on_stderr(tmp_path):
    r = _run_cli(tmp_path, "2m,70m")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "70m" in r.stderr
    assert r.stderr.startswith("::error::")


def test_cli_empty_variants_prints_nothing(tmp_path):
    r = _run_cli(tmp_path, "   ")
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


# ---------------------------------------------------------------------------
# rename_outputs (export-production action, per-variant file names)
# ---------------------------------------------------------------------------

KIBOT_FILES = [
    "FMTransceiver-bom.csv", "FMTransceiver-3D_top-with.png",
    "FMTransceiver-3D.step", "FMTransceiver-stencil_top.svg",
    "JLCPCB/FMTransceiver_bom_jlc.csv", "JLCPCB/FMTransceiver_cpl_jlc.csv",
    "JLCPCB/FMTransceiver-_JLCPCB_compress.zip",
]


def _tree(root, files):
    for f in files:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text(f)


def _files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_rename_outputs_inserts_variant(tmp_path):
    _tree(tmp_path, KIBOT_FILES + ["FMTransceiverX.txt", "other.txt"])
    rename_outputs(tmp_path, "FMTransceiver", "2m")
    assert _files(tmp_path) == sorted([
        "FMTransceiver-2m-bom.csv", "FMTransceiver-2m-3D_top-with.png",
        "FMTransceiver-2m-3D.step", "FMTransceiver-2m-stencil_top.svg",
        "JLCPCB/FMTransceiver-2m_bom_jlc.csv", "JLCPCB/FMTransceiver-2m_cpl_jlc.csv",
        "JLCPCB/FMTransceiver-2m-_JLCPCB_compress.zip",
        "FMTransceiverX.txt", "other.txt",   # not KiBot outputs of <P>
    ])
    assert (tmp_path / "FMTransceiver-2m-bom.csv").read_text() == "FMTransceiver-bom.csv"


def test_rename_outputs_default_untouched(tmp_path):
    _tree(tmp_path, KIBOT_FILES)
    assert rename_outputs(tmp_path, "FMTransceiver", "default") == []
    assert _files(tmp_path) == sorted(KIBOT_FILES)


def test_cli_rename(tmp_path):
    _tree(tmp_path / "out", ["P-bom.csv"])
    r = subprocess.run([sys.executable, str(SCRIPT), "--project", "P.kicad_pro",
                        "--rename-dir", str(tmp_path / "out"), "--variant", "Slot"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert _files(tmp_path / "out") == ["P-Slot-bom.csv"]


def test_cli_error_escapes_newline(tmp_path):
    p = tmp_path / "X.kicad_pro"
    p.write_text("{}")
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", str(p),
         "--variants", "a\n::warning::injected"],
        capture_output=True, text=True)
    assert r.returncode == 1
    assert len(r.stderr.strip().splitlines()) == 1
    assert r.stderr.startswith("::error::") and "%0A" in r.stderr
