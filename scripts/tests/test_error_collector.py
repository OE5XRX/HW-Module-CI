"""Pure-Python unit tests for ErrorCollector (bom_export.py)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Bootstrap sys.path so `bom_export` resolves when pytest runs from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bom_export import ErrorCollector


def test_empty_collector_has_no_errors():
    c = ErrorCollector()
    assert c.has_errors() is False
    assert c.errors == []


def test_add_one_error():
    c = ErrorCollector()
    c.add("Parts", "R1", "no InvenTree match")
    assert c.has_errors() is True
    assert len(c.errors) == 1
    assert c.errors[0] == ("Parts", "R1", "no InvenTree match")


def test_multiple_errors_preserved_in_order():
    """Insertion order matters for the summary output — preserve it."""
    c = ErrorCollector()
    c.add("Parts", "R1", "first")
    c.add("Parts", "R2", "second")
    c.add("BomItem", "X", "third")
    assert [e[1] for e in c.errors] == ["R1", "R2", "X"]


def test_print_summary_no_errors_is_quiet(caplog):
    """Empty collector → print_summary emits nothing at ERROR level."""
    c = ErrorCollector()
    with caplog.at_level(logging.ERROR):
        c.print_summary()
    assert caplog.records == []


def test_print_summary_with_errors_logs_each(caplog):
    """Each error appears in the ERROR-level log output."""
    c = ErrorCollector()
    c.add("Parts", "R1", "no InvenTree match")
    c.add("Parts", "R2", "no supplier data")
    with caplog.at_level(logging.ERROR):
        c.print_summary()
    # Header + 2 errors + footer = at least 4 records.
    assert len(caplog.records) >= 4
    text = "\n".join(r.message for r in caplog.records)
    assert "Sync completed with 2 error(s)" in text
    assert "[Parts] R1" in text and "no InvenTree match" in text
    assert "[Parts] R2" in text and "no supplier data" in text


def test_print_summary_emits_annotation_and_step_summary(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    c = ErrorCollector()
    c.add("BomItems", "X Module", "BOM reconcile interrupted after 0 of 20 change(s)\nDELETE 403")
    c.print_summary()
    err = capsys.readouterr().err
    assert err.startswith("::error title=InvenTree sync failed")
    assert "\n" not in err.strip()  # newline in reason is escaped (%0A)
    assert "reconcile interrupted after 0 of 20" in err
    text = summary.read_text()
    assert "InvenTree sync failed: 1 error(s)" in text
    assert "[BomItems] X Module" in text


def test_print_summary_without_summary_env_still_annotates(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    c = ErrorCollector()
    c.add("Parts", "R1", "no match")
    c.print_summary()
    assert "::error title=" in capsys.readouterr().err


def _run_with(monkeypatch, fn):
    import bom_export
    monkeypatch.setattr(bom_export, "main", fn)
    monkeypatch.setattr(bom_export, "_failure_reported", False)
    return bom_export


def test_run_annotates_bare_sys_exit(monkeypatch, capsys):
    import pytest

    def boom():
        sys.exit(1)

    bom_export = _run_with(monkeypatch, boom)
    with pytest.raises(SystemExit) as ei:
        bom_export.run()
    assert ei.value.code == 1
    assert "::error title=InvenTree sync failed" in capsys.readouterr().err


def test_run_annotates_uncaught_exception_and_reraises(monkeypatch, capsys):
    import pytest

    def boom():
        raise RuntimeError("403 on DELETE")

    bom_export = _run_with(monkeypatch, boom)
    with pytest.raises(RuntimeError):
        bom_export.run()
    assert "RuntimeError: 403 on DELETE" in capsys.readouterr().err


def test_run_does_not_double_report_or_report_success(monkeypatch, capsys):
    import pytest

    def collected():
        c = ErrorCollector()
        c.add("Parts", "R1", "x")
        c.print_summary()
        sys.exit(1)

    bom_export = _run_with(monkeypatch, collected)
    with pytest.raises(SystemExit):
        bom_export.run()
    assert capsys.readouterr().err.count("::error title=") == 1

    bom_export = _run_with(monkeypatch, lambda: None)
    bom_export.run()
    assert capsys.readouterr().err == ""
