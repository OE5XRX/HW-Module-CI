"""Pure-Python unit tests for ErrorCollector (bom_export.py)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Bootstrap sys.path so `bom_export` resolves when pytest runs from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import bom_export
from bom_export import ErrorCollector


@pytest.fixture(autouse=True)
def _reset_failure_flag(monkeypatch):
    monkeypatch.setattr(bom_export, "_failure_reported", False)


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


def test_title_special_chars_escaped(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    bom_export.report_failure("a,b: c%", ["x"])
    err = capsys.readouterr().err
    assert err.startswith("::error title=a%2Cb%3A c%25::x")


def test_host_token_and_url_scrubbed(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("INVENTREE_API_HOST", "https://inv.secret.example")
    monkeypatch.setenv("INVENTREE_API_TOKEN", "tok123")
    c = ErrorCollector()
    c.add("BomItems", "T", "403 for url: https://inv.secret.example/api/bom/409/ tok123")
    c.add("Parts", "U", "boom http://other.host:8080/x")
    c.print_summary()
    out = capsys.readouterr().err + summary.read_text()
    assert "secret.example" not in out and "tok123" not in out and "other.host" not in out
    assert "***/api/bom/409/" in out and "http://***/x" in out


def test_markdown_summary_flattens_newlines_and_backticks(tmp_path, monkeypatch):
    summary = tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    bom_export.report_failure("t", ["line1\nline2 `x` <b>"])
    assert "- `line1 line2 'x' <b>`\n" in summary.read_text()


def test_annotation_capped_summary_complete(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    bom_export.report_failure("t", [f"e{i}" for i in range(30)])
    err = capsys.readouterr().err
    assert "e19" in err and "e20" not in err and "and 10 more" in err
    assert "e29" in summary.read_text()


def test_unwritable_summary_does_not_raise(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", "/nonexistent-dir/x.md")
    bom_export.report_failure("t", ["x"])
    assert "::error" in capsys.readouterr().err


def test_run_string_exit_code_annotated(monkeypatch, capsys):
    def boom():
        sys.exit("fatal text")

    monkeypatch.setattr(bom_export, "main", boom)
    with pytest.raises(SystemExit):
        bom_export.run()
    assert "exit fatal text" in capsys.readouterr().err


def test_run_no_duplicate_after_pre_annotated_exit(monkeypatch, capsys):
    def early():
        bom_export.annotate_error("BOM for variant 'x' not found")
        sys.exit(1)

    monkeypatch.setattr(bom_export, "main", early)
    with pytest.raises(SystemExit):
        bom_export.run()
    assert capsys.readouterr().err.count("::error") == 1


def test_scrub_schemeless_host_in_connection_errors(monkeypatch):
    monkeypatch.setenv("INVENTREE_API_HOST", "https://inv.secret.example/")
    monkeypatch.delenv("INVENTREE_API_TOKEN", raising=False)
    msg = ("HTTPSConnectionPool(host='inv.secret.example', port=443): Max retries "
           "(Caused by NameResolutionError: Failed to resolve 'inv.secret.example')")
    out = bom_export._scrub(msg)
    assert "secret.example" not in out
    assert "port=443" in out


def test_scrub_unknown_host_pattern_without_env(monkeypatch):
    monkeypatch.delenv("INVENTREE_API_HOST", raising=False)
    monkeypatch.delenv("INVENTREE_API_TOKEN", raising=False)
    assert "other.example" not in bom_export._scrub("Pool(host='other.example', port=1)")


def test_scrub_mouser_key_and_apikey_query(monkeypatch):
    monkeypatch.setenv("MOUSER_API_KEY", "abcdef-123456")
    monkeypatch.delenv("INVENTREE_API_HOST", raising=False)
    monkeypatch.delenv("INVENTREE_API_TOKEN", raising=False)
    out = bom_export._scrub("GET /search?apiKey=zzz999&x=1 key abcdef-123456")
    assert "zzz999" not in out and "abcdef-123456" not in out and "x=1" in out


def test_scrub_ignores_short_secret(monkeypatch):
    monkeypatch.setenv("INVENTREE_API_TOKEN", "ab")
    monkeypatch.delenv("INVENTREE_API_HOST", raising=False)
    assert bom_export._scrub("table cab") == "table cab"


def test_run_includes_last_logged_error_on_bare_exit(monkeypatch, capsys):
    def boom():
        bom_export.log.error("InvenTree category %r not found. Create it first.", "PCB")
        sys.exit(1)

    monkeypatch.setattr(bom_export, "main", boom)
    with pytest.raises(SystemExit):
        bom_export.run()
    assert "category 'PCB' not found" in capsys.readouterr().err


def test_run_flushes_collected_errors_on_uncaught_exception(monkeypatch, capsys):
    def boom():
        ErrorCollector().add("Parts", "R1", "no match")
        c = bom_export._collectors[-1]
        c.add("Parts", "R2", "no match either")
        raise RuntimeError("boom")

    monkeypatch.setattr(bom_export, "main", boom)
    with pytest.raises(RuntimeError):
        bom_export.run()
    err = capsys.readouterr().err
    assert "RuntimeError: boom" in err and "[Parts] R1" in err and "[Parts] R2" in err


def test_run_resets_flag_between_invocations(monkeypatch, capsys):
    monkeypatch.setattr(bom_export, "_failure_reported", True)  # stale state

    def boom():
        sys.exit(1)

    monkeypatch.setattr(bom_export, "main", boom)
    with pytest.raises(SystemExit):
        bom_export.run()
    assert "::error" in capsys.readouterr().err


def test_run_does_not_relist_already_reported_collector_errors(monkeypatch, capsys):
    def boom():
        c = ErrorCollector()
        c.add("Parts", "R1", "no match")
        c.print_summary()
        raise RuntimeError("later")

    monkeypatch.setattr(bom_export, "main", boom)
    with pytest.raises(RuntimeError):
        bom_export.run()
    assert capsys.readouterr().err.count("[Parts] R1") == 1


def test_scrub_masks_every_url_host_by_design():
    # Deliberately broad: any URL host in an error text may be the secret one.
    assert bom_export._scrub("see https://docs.example.org/x") == "see https://***/x"
