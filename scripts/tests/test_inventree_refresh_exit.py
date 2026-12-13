"""Exit-code / annotation contract of inventree_refresh.main()."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import inventree_refresh


def _stub(monkeypatch, parts, outcomes):
    monkeypatch.setenv("INVENTREE_API_HOST", "https://inv.example")
    monkeypatch.setattr(inventree_refresh, "InvenTreeAPI", lambda: object())
    monkeypatch.setattr(inventree_refresh, "collect_parts_to_refresh", lambda api: parts)
    monkeypatch.setattr(inventree_refresh, "LCSCFetcher", lambda: None)
    monkeypatch.setattr(inventree_refresh, "MouserFetcher", lambda: None)
    it = iter(outcomes)

    def fake_refresh(*a, **k):
        o = next(it)
        if isinstance(o, Exception):
            raise o
        return o

    monkeypatch.setattr(inventree_refresh, "refresh_part", fake_refresh)


PARTS = {1: {"lcsc": [], "mouser": []}, 2: {"lcsc": [], "mouser": []}}


def test_all_errors_exit_1_with_error_annotation(monkeypatch, capsys):
    _stub(monkeypatch, PARTS, [RuntimeError("x"), RuntimeError("y")])
    assert inventree_refresh.main() == 1
    assert "::error title=InvenTree refresh failed::2 part(s) failed" in capsys.readouterr().err


def test_partial_errors_exit_0_with_warning(monkeypatch, capsys):
    _stub(monkeypatch, PARTS, [True, RuntimeError("y")])
    assert inventree_refresh.main() == 0
    assert "::warning title=InvenTree refresh partially failed::1 of 2" in capsys.readouterr().err


def test_missing_host_annotated(monkeypatch, capsys):
    monkeypatch.delenv("INVENTREE_API_HOST", raising=False)
    assert inventree_refresh.main() == 2
    assert "::error title=InvenTree refresh misconfigured" in capsys.readouterr().err


def test_crash_annotated_by_type_only(monkeypatch, capsys):
    monkeypatch.setenv("INVENTREE_API_HOST", "https://inv.example")

    def boom():
        raise ConnectionError("https://inv.example/api secret")

    monkeypatch.setattr(inventree_refresh, "InvenTreeAPI", boom)
    with pytest.raises(ConnectionError):
        inventree_refresh.main()
    err = capsys.readouterr().err
    assert "ConnectionError" in err and "inv.example" not in err
