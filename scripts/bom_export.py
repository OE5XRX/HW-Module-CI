#!/usr/bin/env python3
"""
bom_export.py – Export a KiCad BOM CSV to InvenTree.

Creates a PCB part and an assembly part in InvenTree, then populates the BOM
with all components from the CSV.  Any parts not yet present in InvenTree are
created automatically (via LCSC / Mouser) before the BOM is assembled.
Lines without any SKU but with an ``MPN`` field are matched to an existing
Part via its ManufacturerPart and never created (see README).

Variant mode (``--variants "2m,70cm" --output_dir output/``): one shared
``<P> PCB``, a template ``<P> Module`` carrying the BOM lines common to all
variants (``inherited=True``) and one ``<P> <variant> Module`` per variant
(``variant_of`` the template) carrying only its own lines.  The per-variant
inputs are read from ``<output_dir>/<variant>/<file_stem>-…``.

Required environment variables:
    INVENTREE_API_HOST     – InvenTree server URL
    INVENTREE_API_TOKEN    – API token  (or use USERNAME + PASSWORD instead)
    MOUSER_API_KEY         – Mouser API v2 key
"""

import argparse
import csv
import dataclasses
import logging
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse
from typing import Optional

import requests
from inventree.api import InvenTreeAPI
from inventree.company import Company, SupplierPart
from inventree.part import BomItem, Part, PartCategory

from inventree_sync import BomEntry, ensure_parts_exist
from inventree_sync.attachments import attach_kibot_outputs
from inventree_sync.categories import load_category_map
from inventree_sync.client import (
    ensure_related_parts, find_part_by_name_and_revision, find_parts_by_mpn, get_or_create_supplier,
)
from inventree_sync.cost_report import generate_cost_report
from inventree_sync.dry_run import DryRunReporter
from inventree_sync.variants_bom import bom_key, split_variant_boms
from variants import (
    DEFAULT, VariantError, escape_annotation, file_stem, load_project_variants, parse_variants,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger(__name__)

# Human-readable category names used for PCB and assembly parts.
PCB_CATEGORY_NAME      = "Printed-Circuit Boards"
ASSEMBLY_CATEGORY_NAME = "PCBA"
STENCIL_CATEGORY_NAME  = "SMT Stencil"

# Default fab supplier name. CLI --pcb-supplier overrides per-run; the
# Company is auto-created via get_or_create_supplier if missing.
DEFAULT_PCB_SUPPLIER_NAME = "JLCPCB"


# ---------------------------------------------------------------------------
# Error collector
# ---------------------------------------------------------------------------

_failure_reported = False
_collectors: list = []  # every ErrorCollector, so run() can flush them on a crash
_MAX_REPORTED = 20


def _scrub(text: str) -> str:
    """Remove the InvenTree host/token and any URL host from *text* before it
    reaches a public annotation or step summary (exception strings of
    ``requests``/``urllib3`` embed the URL or a scheme-less ``host='…'``)."""
    # Short values are skipped: replacing a 2-char "secret" would mangle text.
    secrets = [os.environ.get(v, "").strip() for v in ("INVENTREE_API_TOKEN", "MOUSER_API_KEY")]
    secrets = [v for v in secrets if len(v) >= 6]
    host = os.environ.get("INVENTREE_API_HOST", "").strip()
    if host:
        secrets += [host, urlparse(host if "//" in host else "//" + host).hostname or ""]
    # Longest first, so "https://h/" is masked as a whole before bare "h".
    for value in sorted(filter(None, secrets), key=len, reverse=True):
        text = text.replace(value, "***")
    text = re.sub(r"(https?://)[^/\s'\"]+", r"\1***", text)
    text = re.sub(r"(?i)(api[_-]?key=)[^&\s'\"]+", r"\1***", text)
    return re.sub(r"(host=)(['\"]?)[^'\"\s,)]+", r"\1\2***", text)


def annotate_error(message: str, title: str = "") -> None:
    """Print one ``::error::`` workflow command (scrubbed, escaped) and mark
    the failure as reported so ``run()`` does not add a generic duplicate."""
    global _failure_reported
    _failure_reported = True
    props = ""
    if title:
        props = " title=" + escape_annotation(title).replace(",", "%2C").replace(":", "%3A")
    print(f"::error{props}::" + escape_annotation(_scrub(message)), file=sys.stderr)


def report_failure(title: str, lines: list[str]) -> None:
    """Make a failed sync visible in the GitHub UI: one ``::error::``
    annotation plus a section in ``$GITHUB_STEP_SUMMARY`` (when set).

    Only the given (scrubbed) text is written — never environment, headers
    or the API host.  Outside GitHub Actions the annotation is plain stderr.
    """
    title = _scrub(title)
    lines = [_scrub(line) for line in lines]
    shown = lines[:_MAX_REPORTED]
    more = len(lines) - len(shown)
    detail = "; ".join(shown) + (f"; … and {more} more (see the step summary/log)" if more else "")
    annotate_error(detail, title=title)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"### :x: {title}\n\n")
            for line in lines:
                flat = " ".join(line.split()).replace("`", "'")
                fh.write(f"- `{flat}`\n")
            fh.write("\n")
    except OSError as exc:
        log.warning("Failed to write GITHUB_STEP_SUMMARY: %s", exc)


class ErrorCollector:
    """Collect non-fatal sync errors and emit a single summary at the end.

    Replaces the previous early-``sys.exit(1)`` in ``match_supplier_parts``:
    a single missing-SupplierPart in an 80-part BOM should not kill the whole
    sync, because the user needs to see *every* missing part to plan an
    InvenTree-side cleanup or supplier escalation.

    Usage::

        collector = ErrorCollector()
        match_supplier_parts(api, entries, collector=collector)
        # ... rest of the flow ...
        if collector.has_errors():
            collector.print_summary()
            sys.exit(1)
    """

    def __init__(self) -> None:
        # (category, target, reason) — order preserved for the summary print.
        self.errors: list[tuple[str, str, str]] = []
        _collectors.append(self)

    def add(self, category: str, target: str, reason: str) -> None:
        """Record one error. Never raises."""
        self.errors.append((category, target, reason))

    def has_errors(self) -> bool:
        return bool(self.errors)

    def print_summary(self) -> None:
        """Emit all collected errors at ERROR log level.

        No-op when there are no errors — keeps the success-path log clean.
        """
        if not self.errors:
            return
        log.error("=" * 60)
        log.error("Sync completed with %d error(s):", len(self.errors))
        for category, target, reason in self.errors:
            log.error("  [%s] %s — %s", category, target, reason)
        log.error("=" * 60)
        report_failure(
            f"InvenTree sync failed: {len(self.errors)} error(s)",
            [f"[{c}] {t} — {r}" for c, t, r in self.errors],
        )


# ---------------------------------------------------------------------------
# Category lookup
# ---------------------------------------------------------------------------

def get_category_by_name(api: InvenTreeAPI, name: str) -> PartCategory:
    """Return the PartCategory with the given name, or abort if not found."""
    matches = [c for c in PartCategory.list(api) if c.name == name]
    if not matches:
        log.error("InvenTree category %r not found. Create it first.", name)
        sys.exit(1)
    return matches[0]


# ---------------------------------------------------------------------------
# CSV loading
# ---------------------------------------------------------------------------

def _split_sku_field(field: str) -> list[str]:
    """Split a comma-separated SKU CSV cell into a clean list.

    Handles human-edited CSV quirks: leading/trailing whitespace per token,
    trailing commas producing empty tokens, etc. Returns only non-empty
    stripped SKUs.
    """
    return [s.strip() for s in field.split(",") if s.strip()]


def _optional_column(fieldnames, name: str) -> Optional[str]:
    """Header of the optional column *name* (case-insensitive: KiBot names
    it after the KiCad field, in the spelling used there), or None."""
    return next((f for f in fieldnames or []
                 if f and f.strip().casefold() == name.casefold()), None)


def load_bom(csv_path: str) -> list[BomEntry]:
    """Parse the KiCad BOM CSV and return a list of BomEntry objects.

    The ``MPN`` / ``MANUFACTURER`` columns are optional: KiBot only emits a
    column when at least one symbol has that field, and older modules have
    neither."""
    entries: list[BomEntry] = []
    with open(csv_path, newline="") as fh:
        reader = csv.DictReader(fh)
        mpn_col = _optional_column(reader.fieldnames, "MPN")
        mfr_col = _optional_column(reader.fieldnames, "MANUFACTURER")
        for row in reader:
            entries.append(BomEntry(
                reference=row["References"],
                qty=int(row["Quantity Per PCB"]),
                kicad_part=row["Part"].strip(),
                kicad_value=row["Value"].strip(),
                kicad_footprint=row["Footprint"].strip(),
                lcsc=_split_sku_field(row["LCSC"]),
                mouser=_split_sku_field(row["MOUSER"]),
                mpn=(row.get(mpn_col) or "").strip() if mpn_col else "",
                manufacturer=(row.get(mfr_col) or "").strip() if mfr_col else "",
            ))
    log.info("Loaded %d BOM entries from %s", len(entries), csv_path)
    return entries


# ---------------------------------------------------------------------------
# Part matching
# ---------------------------------------------------------------------------

def match_supplier_parts(
    api: InvenTreeAPI,
    entries: list[BomEntry],
    reporter: Optional["DryRunReporter"] = None,
    collector: Optional["ErrorCollector"] = None,
) -> None:
    """
    Match each BomEntry to its InvenTree Part via SupplierPart SKU lookup.
    Populates entry.inventree_part for every entry that has a supplier SKU.

    Uses a batch ``SKU__in=[...]`` filter (one API call covering every SKU
    referenced by the BOM) instead of fetching the full SupplierPart table.

    Falls back to per-SKU queries when:
      - The batch call raises an exception, OR
      - The batch call returns an empty list despite having SKUs to look
        up.  The latter case defends against InvenTree versions that
        respond to an unsupported ``__in`` filter with HTTP 400 (which
        the InvenTree Python client silently converts to an empty list).

    Entries without any SKU but with an MPN are then matched to an existing
    Part via its ManufacturerPart (:func:`_match_by_mpn`); a SKU always takes
    precedence, the MPN is never consulted for an entry that has one.

    Errors (no matching SupplierPart for an entry with SKUs, or no / an
    ambiguous MPN match):
      - With ``collector``: each entry is added to the collector; the
        function continues processing the rest. Caller is responsible for
        printing the summary and exiting non-zero.
      - Without ``collector``: legacy behavior preserved — log error and
        ``sys.exit(1)`` on the first miss (back-compat for any caller that
        hasn't been migrated yet).
    """
    # sorted for deterministic API call order — helpful for log diffing.
    all_skus = sorted({
        sku for entry in entries
        for sku in entry.lcsc + entry.mouser
        if sku
    })
    supplier_parts: list[SupplierPart] = []
    if all_skus:
        batch_failed = False
        try:
            supplier_parts = list(SupplierPart.list(api, SKU__in=all_skus))
        except Exception as exc:
            log.warning(
                "SKU__in batch query raised (%s); will fall back to per-SKU",
                exc)
            batch_failed = True

        if not supplier_parts:
            # Empty result: either filter unsupported (HTTP 400 swallowed by
            # the client → empty list, indistinguishable from "no matches"),
            # genuinely no SupplierParts on the server, or the batch raised
            # (warning already logged above). Probe per-SKU to recover.
            if not batch_failed:
                log.info(
                    "Batch SKU lookup returned no results; falling back to "
                    "per-SKU queries for %d SKU(s)", len(all_skus))
            for sku in all_skus:
                try:
                    supplier_parts.extend(SupplierPart.list(api, SKU=sku))
                except Exception as exc2:
                    log.debug("per-SKU lookup failed for %s: %s", sku, exc2)

    sku_to_part: dict[str, Part] = {
        sp.SKU: Part(api, pk=sp.part) for sp in supplier_parts
    }

    for entry in entries:
        if entry.inventree_part:
            continue  # already resolved by ensure_parts_exist
        for sku in entry.lcsc + entry.mouser:
            if part := sku_to_part.get(sku):
                entry.inventree_part.append(part)
                break

    failures = [
        (e, f"no InvenTree match (LCSC={e.lcsc}, Mouser={e.mouser})")
        for e in entries if not e.inventree_part and (e.lcsc or e.mouser)
    ]
    failures += _match_by_mpn(api, entries, reporter)
    if not failures:
        return

    # Dry-run guard: ensure_parts_exist already recorded CREATE for new
    # entries. Those have lcsc/mouser SKUs but `find_existing_part` missed
    # (truly new) → not yet in InvenTree → here they'd fall through into
    # `failures`. Don't double-report them as FAIL — they ARE the
    # CREATE entries from the prior step.
    already_creating: set[str] = set()
    if reporter is not None:
        already_creating = {
            r.target for r in reporter.records
            if r.category == "Parts" and r.action == "CREATE"
        }

    for entry, reason in failures:
        if reporter is not None:
            # Only SKU lines can be CREATEd; an MPN-only line with the same
            # reference (another variant) must still be reported.
            if entry.reference in already_creating and (entry.lcsc or entry.mouser):
                continue  # ensure_parts_exist already recorded this as CREATE
            reporter.record("FAIL", "Parts", entry.reference, reason)
        elif collector is not None:
            log.error("No InvenTree part for %s — %s", entry.reference, reason)
            collector.add("Parts", entry.reference, reason)
        else:
            log.error("No InvenTree part found for %s — %s", entry.reference, reason)
            sys.exit(1)
    # In dry-run mode, the print_report+exit happens up in main().
    # With collector, the summary+exit happens in main() too.


def _match_by_mpn(
    api: InvenTreeAPI,
    entries: list[BomEntry],
    reporter: Optional["DryRunReporter"] = None,
) -> list[tuple[BomEntry, str]]:
    """Resolve entries without any SKU but with an MPN to an *existing* Part.

    For suppliers without an API (AliExpress, …): the Part is looked up via
    its ManufacturerPart (MPN, optionally narrowed by MANUFACTURER) and is
    never created.  Exactly one Part → used (dry-run: REUSE); none, several
    or a failed lookup → returned as ``(entry, reason)`` for the caller's
    fail-closed error handling.  Each (MPN, manufacturer) is looked up once.
    """
    results: dict[tuple[str, str], list[Part] | Exception] = {}
    failures: list[tuple[BomEntry, str]] = []
    for entry in entries:
        if entry.inventree_part or entry.lcsc or entry.mouser or not entry.mpn:
            continue
        key = (entry.mpn, entry.manufacturer)
        if key not in results:
            try:
                results[key] = find_parts_by_mpn(api, entry.mpn, entry.manufacturer)
            except Exception as exc:
                results[key] = exc
        found = results[key]
        label = f"MPN={entry.mpn!r}" + (
            f" (manufacturer {entry.manufacturer!r})" if entry.manufacturer else "")
        if isinstance(found, Exception):
            failures.append((entry, f"{label}: ManufacturerPart lookup failed ({found})"))
        elif not found:
            failures.append((entry, (
                f"{label}: no InvenTree part with this ManufacturerPart. Parts "
                "without LCSC/Mouser SKU are never auto-created: create the Part "
                f"in InvenTree by hand with a ManufacturerPart MPN {entry.mpn!r} "
                "(optionally a SupplierPart, e.g. AliExpress), see the "
                "HW-Module-CI README")))
        elif len(found) > 1:
            pks = ", ".join(str(p.pk) for p in found)
            failures.append((entry, (
                f"{label}: {len(found)} InvenTree parts carry this ManufacturerPart "
                f"(pk={pks}); set the MANUFACTURER field or remove the duplicate")))
        else:
            entry.inventree_part.append(found[0])
            log.info("Matched %s via %s: pk=%s", entry.reference, label, found[0].pk)
            if reporter is not None:
                reporter.record("REUSE", "Parts", entry.reference,
                                f"{label} → existing pk={found[0].pk}")
    return failures


# ---------------------------------------------------------------------------
# PCB + assembly + stencil creation
# ---------------------------------------------------------------------------

def _ensure_fab_supplier_part(
    api: InvenTreeAPI,
    part: Part,
    supplier: Company,
    sku: str,
) -> None:
    """Idempotently link a Part to a fab Supplier with a derived SKU.

    Same defensive pattern as ``ensure_supplier_parts`` in
    ``inventree_sync/client.py``: list existing SupplierParts for
    ``(part, supplier)``, post-filter on SKU (the server-side filter
    has been observed unreliable on this InvenTree version), skip
    creation when a match already exists.

    Errors during list / create are logged and swallowed — fab-supplier
    linkage is best-effort metadata. The release artefacts (PCB Part,
    Assembly, BOM) are the primary outputs and must not fail because of
    a SupplierPart hiccup.
    """
    try:
        existing = SupplierPart.list(api, part=part.pk, supplier=supplier.pk)
    # Broad except is intentional — fab linkage is best-effort metadata
    # per docstring; release artefacts must not fail on this.
    except Exception as exc:
        log.warning(
            "SupplierPart lookup for part=%s supplier=%s failed: %s; "
            "skipping fab linkage.", part.pk, supplier.pk, exc)
        return
    for sp in existing:
        if str(getattr(sp, "SKU", "") or "") == sku:
            log.info(
                "SupplierPart for part=%s supplier=%s SKU=%r already "
                "exists (pk=%s); skipping.",
                part.pk, supplier.pk, sku, sp.pk)
            return
    try:
        SupplierPart.create(api, {
            "part": part.pk,
            "supplier": supplier.pk,
            "SKU": sku,
        })
        log.info(
            "Linked SupplierPart for part=%s (%s) -> %s SKU=%r",
            part.pk, part.name, supplier.name, sku)
    # Broad except is intentional — fab linkage is best-effort metadata
    # per docstring; release artefacts must not fail on this.
    except Exception as exc:
        log.warning(
            "SupplierPart create failed for part=%s supplier=%s SKU=%r: "
            "%s; fab linkage skipped (add manually in the UI if needed).",
            part.pk, supplier.pk, sku, exc)


def create_pcb_part(
    api: InvenTreeAPI,
    category: PartCategory,
    name: str,
    version: str,
    image: str | None,
    *,
    fab_supplier: Optional[Company] = None,
) -> Part:
    full_name = f"{name} PCB"
    existing = find_part_by_name_and_revision(api, full_name, version)
    if existing is not None:
        log.info("Reusing existing PCB part '%s' rev %s (pk=%s)",
                 full_name, version, existing.pk)
        if fab_supplier is not None:
            _ensure_fab_supplier_part(api, existing, fab_supplier,
                                      f"{full_name} rev {version}")
        return existing

    part = Part.create(api, {
        "category": category.pk,
        "name": full_name,
        "revision": version,
        "component": True,
    })
    if image is not None:
        assert part.uploadImage(image) is not None, f"Image upload failed: {image}"
    log.info("Created PCB part '%s' rev %s (pk=%s)", full_name, version, part.pk)
    if fab_supplier is not None:
        _ensure_fab_supplier_part(api, part, fab_supplier,
                                  f"{full_name} rev {version}")
    return part


_TEMPLATE_IN_LEGACY_MSG = (
    "InvenTree part '{full_name}' rev {version} (pk={pk}) is a variant "
    "template from a sync with --variants. A sync without --variants would "
    "use it as a buildable assembly. Run with the module's --variants, or "
    "delete the template and its variants in InvenTree first.")


def create_assembly_part(api: InvenTreeAPI, category: PartCategory, name: str, version: str, image: str | None) -> Part:
    full_name = f"{name} Module"
    existing = find_part_by_name_and_revision(api, full_name, version)
    if existing is not None:
        # `is True`: only a real template flag counts (no extra API call).
        if getattr(existing, "is_template", False) is True:
            raise VariantSyncError(_TEMPLATE_IN_LEGACY_MSG.format(
                full_name=full_name, version=version, pk=existing.pk))
        log.info("Reusing existing assembly part '%s' rev %s (pk=%s)",
                 full_name, version, existing.pk)
        return existing

    part = Part.create(api, {
        "category": category.pk,
        "name": full_name,
        "revision": version,
        "component": True,
        "assembly": True,
        "trackable": True,
    })
    if image is not None:
        assert part.uploadImage(image) is not None, f"Image upload failed: {image}"
    log.info("Created assembly part '%s' rev %s (pk=%s)", full_name, version, part.pk)
    return part


def create_stencil_part(
    api: InvenTreeAPI,
    category: PartCategory,
    name: str,
    version: str,
    image: str | None = None,
    *,
    fab_supplier: Optional[Company] = None,
) -> Part:
    """Create or reuse the ``<name> SMT Stencil`` Part."""
    full_name = f"{name} SMT Stencil"
    existing = find_part_by_name_and_revision(api, full_name, version)
    if existing is not None:
        log.info("Reusing existing stencil part '%s' rev %s (pk=%s)",
                 full_name, version, existing.pk)
        if fab_supplier is not None:
            _ensure_fab_supplier_part(api, existing, fab_supplier,
                                      f"{full_name} rev {version}")
        return existing

    part = Part.create(api, {
        "category": category.pk,
        "name": full_name,
        "revision": version,
        "component": True,
    })
    if image is not None:
        assert part.uploadImage(image) is not None, f"Image upload failed: {image}"
    log.info("Created stencil part '%s' rev %s (pk=%s)", full_name, version, part.pk)
    if fab_supplier is not None:
        _ensure_fab_supplier_part(api, part, fab_supplier,
                                  f"{full_name} rev {version}")
    return part


# ---------------------------------------------------------------------------
# Variant mode: template + variant parts
# ---------------------------------------------------------------------------

class VariantSyncError(RuntimeError):
    """An existing InvenTree Part conflicts with the template/variant layout.

    Raised instead of silently converting a Part (e.g. a ``<P> Module`` from
    an earlier non-variant run that is not a template).  Needs a human
    decision in InvenTree, so the sync aborts.
    """


def variant_part_name(name: str, variant: str) -> str:
    """InvenTree name of a variant assembly.

    ``default`` (the KiCad base design) has no name of its own, so it is
    ``"<name> Module (default)"``; every other variant is
    ``"<name> <variant> Module"``.
    """
    if variant == DEFAULT:
        return f"{name} Module (default)"
    return f"{name} {variant} Module"


def _template_variants(api: InvenTreeAPI, template: Part) -> list[Part]:
    """All variant Parts of *template*.

    ``raise_error=True``: the inventree client otherwise returns ``[]`` on
    an HTTP error, which would look like "no variants" and let the sync
    recompute the template's common lines without them.  The result is
    re-filtered because some servers ignore unknown filters.
    """
    try:
        parts = Part.list(api, variant_of=template.pk, raise_error=True)
    except requests.exceptions.RequestException as exc:
        raise VariantSyncError(
            f"Could not list the variants of '{template.name}' (pk={template.pk}): "
            f"{exc}. Aborting before any change; re-run.") from exc
    return [p for p in parts
            if getattr(p, "variant_of", None) is not None
            and int(p.variant_of) == int(template.pk)]


def check_no_orphan_variants(api: InvenTreeAPI, template: Part, name: str,
                             variants: list[str], version: str) -> None:
    """Raise :class:`VariantSyncError` if *template* has variant Parts this
    run does not manage: a name not in *variants*, or an expected name with
    another revision (``create_variant_part`` only resolves *version*).
    Checked before any variant Part is created.  Their effective BOM would
    become wrong once the template's common lines are recomputed, and this
    script does not reconcile them."""
    expected = {variant_part_name(name, v) for v in variants}
    orphans = [f"{p.name} rev {getattr(p, 'revision', None)}"
               for p in _template_variants(api, template)
               if p.name not in expected
               or str(getattr(p, "revision", "") or "") != str(version)]
    if orphans:
        raise VariantSyncError(
            f"Template '{template.name}' rev {version} has variant Part(s) "
            f"this sync does not manage: {', '.join(orphans)} (not in "
            "--variants, or another revision). The template's common BOM "
            "lines are computed from --variants only, so their effective BOM "
            "would become wrong. Delete those Parts in InvenTree or add the "
            "variants back, and re-run.")


def legacy_stencil_names(name: str, variants: list[str]) -> list[str]:
    """Names of the per-variant stencils earlier syncs created when the
    variants' paste layers differed (``<P> SMT Stencil (default)``,
    ``<P> <variant> SMT Stencil``).  Only used to report them."""
    return [f"{name} SMT Stencil (default)" if v == DEFAULT
            else f"{name} {v} SMT Stencil" for v in variants]


def find_legacy_stencils(api: InvenTreeAPI, name: str, variants: list[str],
                         version: str) -> list[Part]:
    """Existing per-variant stencil Parts of revision *version*."""
    found = (find_part_by_name_and_revision(api, n, version)
             for n in legacy_stencil_names(name, variants))
    return [p for p in found if p is not None]


def warn_legacy_stencils(legacy: list[Part], version: str) -> None:
    """Log the per-variant stencils for manual cleanup; never delete them
    (they may have stock, orders or attachments that need a human)."""
    if legacy:
        log.warning(
            "Obsolete per-variant SMT Stencil Part(s) from an earlier sync: %s. "
            "All variants now share one stencil; check stock, orders and "
            "attachments, then delete them in InvenTree by hand.",
            ", ".join(f"{p.name} rev {version} (pk={p.pk})" for p in legacy))


def create_template_part(
    api: InvenTreeAPI,
    category: PartCategory,
    name: str,
    version: str,
    image: str | None,
) -> Part:
    """Create or reuse the template ``<name> Module`` (``is_template=True``).

    The template is never built; it only carries the inherited BOM lines
    common to all variants.  An existing ``<name> Module`` of the same
    revision that is *not* a template (e.g. from an earlier run without
    variants) raises :class:`VariantSyncError` — it is never converted.
    """
    full_name = f"{name} Module"
    existing = find_part_by_name_and_revision(api, full_name, version)
    if existing is not None:
        if not getattr(existing, "is_template", False):
            raise VariantSyncError(
                f"InvenTree part '{full_name}' rev {version} (pk={existing.pk}) "
                "exists but is not a template. It was probably created by a "
                "sync without variants. Refusing to convert it silently: delete "
                "it in InvenTree, or set 'Template' on it, and re-run. On re-run "
                "its BOM is reconciled to the PCB + lines common to all variants "
                "(marked inherited); every other line is removed.")
        log.info("Reusing existing template part '%s' rev %s (pk=%s)",
                 full_name, version, existing.pk)
        return existing

    part = Part.create(api, {
        "category": category.pk,
        "name": full_name,
        "revision": version,
        "component": True,
        "assembly": True,
        "is_template": True,
    })
    if image is not None:
        assert part.uploadImage(image) is not None, f"Image upload failed: {image}"
    log.info("Created template part '%s' rev %s (pk=%s)", full_name, version, part.pk)
    return part


def create_variant_part(
    api: InvenTreeAPI,
    category: PartCategory,
    template: Part,
    name: str,
    variant: str,
    version: str,
    image: str | None,
) -> Part:
    """Create or reuse the variant assembly of *template* for *variant*.

    An existing Part with the same name + revision whose ``variant_of`` is
    not *template* raises :class:`VariantSyncError`.
    """
    full_name = variant_part_name(name, variant)
    existing = find_part_by_name_and_revision(api, full_name, version)
    if existing is not None:
        variant_of = getattr(existing, "variant_of", None)
        if variant_of is None or int(variant_of) != int(template.pk):
            raise VariantSyncError(
                f"InvenTree part '{full_name}' rev {version} (pk={existing.pk}) "
                f"exists with variant_of={variant_of}, expected the template "
                f"'{template.name}' (pk={template.pk}). Refusing to re-link it "
                "silently: fix it in InvenTree and re-run.")
        log.info("Reusing existing variant part '%s' rev %s (pk=%s)",
                 full_name, version, existing.pk)
        return existing

    part = Part.create(api, {
        "category": category.pk,
        "name": full_name,
        "revision": version,
        "component": True,
        "assembly": True,
        "trackable": True,
        "variant_of": template.pk,
    })
    if image is not None:
        assert part.uploadImage(image) is not None, f"Image upload failed: {image}"
    log.info("Created variant part '%s' rev %s (pk=%s, variant_of=%s)",
             full_name, version, part.pk, template.pk)
    return part


# ---------------------------------------------------------------------------
# BOM population
# ---------------------------------------------------------------------------

def _update_min_stock(
    entries: list[BomEntry],
    planned_builds: int,
) -> None:
    """Set Part.minimum_stock = max(current, qty × planned_builds) per entry.

    "Higher wins": if the same Part is referenced by another assembly with a
    higher need, keep the higher value.  Equivalent if planned_builds is 1
    and the Part already had minimum_stock=qty from a previous run.

    Skips Parts that fail to save() — never raises, never blocks the sync.
    PCB/Stencil/Assembly Parts are not touched (no BomEntry points at them
    as a sub-part).
    """
    if planned_builds <= 0:
        log.warning(
            "Skipping minimum_stock update: planned_builds=%d is non-positive",
            planned_builds)
        return
    for entry in entries:
        needed = entry.qty * planned_builds
        for inv_part in entry.inventree_part:
            # `minimum_stock` is a number on the Part. Some InvenTree versions
            # store it as int, others as string-coerced numeric; getattr +
            # int(float(...)) with a default keeps the comparison robust.
            try:
                current = int(float(getattr(inv_part, "minimum_stock", 0) or 0))
            except (TypeError, ValueError):
                current = 0
            if needed <= current:
                continue
            try:
                inv_part.save({"minimum_stock": needed})
                log.info(
                    "Set minimum_stock=%d on pk=%s (%s × %d builds, was %d)",
                    needed, inv_part.pk, entry.qty, planned_builds, current)
            except Exception as exc:
                log.warning(
                    "minimum_stock update failed for pk=%s: %s",
                    inv_part.pk, exc)


def populate_bom(
    api: InvenTreeAPI,
    assembly: Part,
    pcb: Part | None,
    entries: list[BomEntry],
    planned_builds: int = 0,
    *,
    inherited: bool = False,
) -> None:
    """Create BomItems on *assembly*: one for the PCB, one per BomEntry.

    *pcb* ``None`` skips the PCB line (variant parts inherit it from the
    template).  *inherited* ``True`` marks every created BomItem as inherited
    (the template's lines, so its variants inherit them); ``False`` sends no
    flag (InvenTree default: not inherited).

    Idempotent: when the same Assembly already has BomItems linking to
    the same sub-parts with the same reference designators, the existing
    items are kept and the new creation is skipped.  Lets the workflow
    be re-run safely without producing duplicate BomItems.

    *planned_builds* > 0 triggers a Part.minimum_stock update for every
    BOM-resolved Part (max with current; higher wins).  Default 0 means
    "don't touch minimum_stock" — backwards-compat for callers in tests
    that don't care about stock thresholds.
    """
    existing = BomItem.list(api, part=assembly.pk)
    existing_keys: set[tuple[int, str]] = {
        (int(bi.sub_part), bi.reference or "") for bi in existing
    }
    created = 0
    skipped = 0

    def _maybe_create(sub_part_pk: int, reference: str, qty: int) -> None:
        nonlocal created, skipped
        key = (int(sub_part_pk), reference or "")
        if key in existing_keys:
            skipped += 1
            return
        payload = {
            "part": assembly.pk,
            "sub_part": sub_part_pk,
            "reference": reference,
            "quantity": qty,
        }
        # Only send the flag when set: InvenTree defaults to False, and the
        # non-variant path keeps exactly its previous API payload.
        if inherited:
            payload["inherited"] = True
        BomItem.create(api, payload)
        existing_keys.add(key)
        created += 1

    if pcb is not None:
        _maybe_create(pcb.pk, "", 1)

    for entry in entries:
        for inv_part in entry.inventree_part:
            _maybe_create(inv_part.pk, entry.reference, entry.qty)

    log.info("BOM populated: %d new items, %d skipped (already present)",
             created, skipped)

    if planned_builds > 0:
        _update_min_stock(entries, planned_builds)


def _bom_lines(pcb: Part | None, entries: list[BomEntry]) -> dict[tuple[int, str], int]:
    """Desired BomItems as ``{(sub_part_pk, reference): quantity}``."""
    lines: dict[tuple[int, str], int] = {}
    if pcb is not None:
        lines[(int(pcb.pk), "")] = 1
    for entry in entries:
        for inv_part in entry.inventree_part:
            key = (int(inv_part.pk), entry.reference or "")
            # Repeated rows (multiset BOMs) add up instead of overwriting.
            lines[key] = lines.get(key, 0) + entry.qty
    return lines


@dataclasses.dataclass
class BomPlan:
    """Changes that make one assembly's own BomItems match the KiCad BOM."""

    assembly: Part
    deletes: list = dataclasses.field(default_factory=list)   # (item, reason)
    updates: list = dataclasses.field(default_factory=list)   # (item, patch)
    creates: list = dataclasses.field(default_factory=list)   # payload dicts

    def __len__(self) -> int:
        return len(self.deletes) + len(self.updates) + len(self.creates)


class BomSyncInterrupted(RuntimeError):
    """A BomItem write failed after others of the same sync succeeded."""


def plan_bom(
    api: InvenTreeAPI,
    assembly: Part,
    pcb: Part | None,
    entries: list[BomEntry],
    *,
    inherited: bool,
) -> BomPlan:
    """Read *assembly*'s BOM and plan the changes to make its own BomItems
    exactly PCB (optional) + *entries*.  Read-only.

    * a matching line with the wrong ``inherited`` flag or quantity is
      PATCHed (e.g. a legacy ``<P> Module`` that was set to 'Template');
    * a line that is no longer wanted is deleted (e.g. the intersection
      changed because the variant list changed at the same revision);
    * duplicate lines for the same (sub-part, reference) are deleted.

    The KiCad BOM is the source of truth for these Parts: lines added by
    hand in InvenTree are deleted too (each deletion is logged as WARNING).
    Only items whose ``part`` is *assembly* itself are considered:
    InvenTree's BOM list for a variant also returns the template's
    inherited lines.  Raises ``requests`` errors (``raise_error=True``: an
    empty list after an HTTP error would make every line look missing).
    """
    desired = _bom_lines(pcb, entries)
    plan = BomPlan(assembly)
    seen: set[tuple[int, str]] = set()
    for item in BomItem.list(api, part=assembly.pk, raise_error=True):
        if int(getattr(item, "part", assembly.pk)) != int(assembly.pk):
            continue  # inherited from the template, not ours to change
        key = (int(item.sub_part), item.reference or "")
        if key not in desired or key in seen:
            plan.deletes.append(
                (item, "duplicate" if key in seen else "not in the KiCad BOM"))
            continue
        seen.add(key)
        patch_data = {}
        if bool(getattr(item, "inherited", False)) != inherited:
            patch_data["inherited"] = inherited
        try:
            qty_differs = float(getattr(item, "quantity", desired[key])) != float(desired[key])
        except (TypeError, ValueError):
            qty_differs = True
        if qty_differs:
            patch_data["quantity"] = desired[key]
        if patch_data:
            plan.updates.append((item, patch_data))
    for (sub_part_pk, reference), qty in desired.items():
        if (sub_part_pk, reference) in seen:
            continue
        payload = {
            "part": assembly.pk,
            "sub_part": sub_part_pk,
            "reference": reference,
            "quantity": qty,
        }
        if inherited:
            payload["inherited"] = True
        plan.creates.append(payload)
    return plan


def _patch_raises(item, patch_data: dict) -> bool:
    """True if a PATCH adds to an effective BOM: a higher quantity, or
    ``inherited`` switched on (the template line reaches its variants)."""
    if patch_data.get("inherited") is True and not bool(getattr(item, "inherited", False)):
        return True
    if "quantity" in patch_data:
        try:
            return float(patch_data["quantity"]) > float(getattr(item, "quantity", 0) or 0)
        except (TypeError, ValueError):
            return True
    return False


def apply_bom_plans(api: InvenTreeAPI, plans: list[BomPlan]) -> None:
    """Apply *plans* (template + variants) in passes over all Parts: all
    deletes, then updates that lower a quantity or switch ``inherited``
    off, then the other updates, then all creates.

    Why this order: a line that moves between the template and a variant
    is a delete on one Part and a create on the other (or, for repeated
    rows of the same reference, a quantity down on one and up on the
    other).  Lowering first means an interrupted run can leave a line
    *missing* from a variant's effective BOM, but never counted twice (no doubled quantity that would
    silently over-order or over-consume).  Every step is idempotent, so a
    re-run completes the partition.  On a failed write
    :class:`BomSyncInterrupted` says how far it got.
    """
    total = sum(len(p) for p in plans)
    done = 0

    def _name(plan: BomPlan) -> str:
        return getattr(plan.assembly, "name", plan.assembly.pk)

    try:
        for plan in plans:
            for item, reason in plan.deletes:
                log.warning("Deleting BomItem sub_part=%s reference=%r from '%s' (%s)",
                            item.sub_part, item.reference or "", _name(plan), reason)
                item.delete()
                done += 1
        # Updates that only lower what a Part's effective BOM contains go
        # first (quantity down, inherited True -> False), then the rest.
        for raising in (False, True):
            for plan in plans:
                for item, patch_data in plan.updates:
                    if _patch_raises(item, patch_data) is raising:
                        item.save(patch_data)
                        done += 1
        for plan in plans:
            for payload in plan.creates:
                BomItem.create(api, payload)
                done += 1
    except Exception as exc:
        raise BomSyncInterrupted(
            f"BOM reconcile interrupted after {done} of {total} change(s): {exc}. "
            "Lines may be missing from a variant's effective BOM (never "
            "doubled). The sync is idempotent: re-run it to complete.") from exc
    for plan in plans:
        log.info("BOM of '%s' reconciled: %d created, %d updated, %d deleted",
                 _name(plan), len(plan.creates), len(plan.updates), len(plan.deletes))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export a KiCad BOM CSV to an InvenTree assembly BOM."
    )
    # --csv_file / --pcb_image / --assembly_image are required without
    # --variants (checked after parsing); in variant mode they are derived.
    parser.add_argument("--csv_file",        required=False, help="Path to the KiCad BOM CSV (required without --variants)")
    parser.add_argument("--name",            required=True,  help="Module name (e.g. HW-Module-FMTransceiver)")
    parser.add_argument("--version",         required=True,  help="Revision string (e.g. 0.99)")
    parser.add_argument("--pcb_image",       required=False, help="PCB render image (required without --variants)")
    parser.add_argument("--assembly_image",  required=False, help="Assembly render image (required without --variants)")
    parser.add_argument("--stencil_image",   required=False, help="Stencil paste-layer render (optional)")
    parser.add_argument(
        "--variants",
        default="",
        help=(
            "Comma-separated KiCad design variants (e.g. '2m,70cm').  "
            "Requires --output_dir; BOM CSV, images and attachments are "
            "read from <output_dir>/<variant>/<stem>-*.  Creates a template "
            "'<name> Module' plus one variant Part per entry.  Empty = "
            "classic single-assembly mode."
        ),
    )
    parser.add_argument(
        "--project_file",
        default=None,
        help=(
            "KiCad project used to validate --variants (default: "
            "<name>.kicad_pro in the working directory).  If it does not "
            "exist, only the name rules are checked (the export step has "
            "already validated the list against the project)."
        ),
    )
    parser.add_argument(
        "--output_dir",
        required=False,
        help=(
            "KiBot output directory.  When given, fabrication artifacts "
            "(STEP, 3D renders, schematic PDF, BOM HTML/CSV, iBOM, "
            "stencil files, JLCPCB-stencil ZIP) are auto-discovered and "
            "attached to the respective Parts.  Omit to skip attachments."
        ),
    )
    parser.add_argument(
        "--categories",
        required=False,
        metavar="YAML_FILE",
        help=(
            "Path to a YAML file mapping KiCad symbol names to InvenTree "
            "category hierarchies.  Defaults to the built-in "
            "default_categories.yaml shipped with the package."
        ),
    )
    parser.add_argument(
        "--planned-builds",
        dest="planned_builds",
        type=int,
        default=10,
        help=(
            "Multiplier for Part.minimum_stock: needed = qty_per_PCB × "
            "planned_builds.  Sets minimum_stock on every BOM-resolved "
            "Part to make the InvenTree 'Low Stock' page useful as an "
            "order list.  Higher existing values are preserved (never "
            "decreased).  Default: 10."
        ),
    )
    parser.add_argument(
        "--pcb-supplier",
        default=DEFAULT_PCB_SUPPLIER_NAME,
        help=(
            "Company name of the fab that produces the PCB + SMT stencil "
            f"(default: {DEFAULT_PCB_SUPPLIER_NAME!r}). The Company is "
            "auto-created if missing. Use --no-pcb-supplier to skip "
            "SupplierPart linkage entirely."
        ),
    )
    parser.add_argument(
        "--no-pcb-supplier",
        dest="pcb_supplier", action="store_const", const=None,
        help="Skip SupplierPart linkage on PCB + SMT stencil parts.",
    )
    parser.add_argument(
        "--dry-run", dest="dry_run", action="store_true",
        help="Simulate the sync flow without InvenTree side-effects. "
             "Prints a Would-CREATE/REUSE/SKIP/FAIL report; exit 1 on FAIL.",
    )
    args = parser.parse_args()
    if args.variants.strip():
        if not args.output_dir:
            parser.error("--variants requires --output_dir")
    else:
        missing = [f"--{a}" for a in ("csv_file", "pcb_image", "assembly_image")
                   if not getattr(args, a)]
        if missing:
            parser.error("the following arguments are required: " + ", ".join(missing))
    return args


def _resolve_fab_supplier(api: InvenTreeAPI, raw_name: Optional[str]) -> Optional[Company]:
    """Get or create the fab supplier Company (never call in dry-run mode)."""
    # Normalise the --pcb-supplier value: strip whitespace and treat empty
    # as opt-out (equivalent to --no-pcb-supplier). Otherwise a stray
    # `--pcb-supplier " "` would have us POST a Company with a blank name.
    pcb_supplier_name = (raw_name or "").strip() or None
    if pcb_supplier_name is None:
        return None
    fab_supplier = get_or_create_supplier(api, name=pcb_supplier_name)
    if fab_supplier is None:
        log.error(
            "Could not get or create fab supplier %r — proceeding "
            "without SupplierPart linkage.", pcb_supplier_name)
    return fab_supplier


def main() -> None:
    args = parse_args()

    if args.variants.strip():
        main_variants(args)
        return

    # Connection settings are read from environment variables by InvenTreeAPI:
    #   INVENTREE_API_HOST  +  INVENTREE_API_TOKEN
    #   (or INVENTREE_API_USERNAME / INVENTREE_API_PASSWORD)
    api = InvenTreeAPI()
    reporter = DryRunReporter() if args.dry_run else None

    entries = load_bom(args.csv_file)

    # Load category map (custom file or built-in default)
    category_map = load_category_map(args.categories)

    if reporter is not None:
        # Dry-run path: record decisions, skip side-effecting operations
        # (Part.create / SupplierPart.create / BomItem.create / save / supplier
        # fetch). Read-only InvenTree lookups (find_part_by_name_and_revision,
        # BomItem.list, SupplierPart.list in match_supplier_parts) still run —
        # they're how we know whether something WOULD be CREATE vs REUSE.
        # Note: SupplierPart linkage (--pcb-supplier) is intentionally
        # not modelled in the dry-run report. The fab-supplier lookup
        # itself only runs in the non-dry-run branch below (would
        # auto-create the Company otherwise), so dry-run is fully
        # side-effect-free with respect to fab linkage. Real-run output
        # surfaces decisions via the helper's info/warning log lines.
        ensure_parts_exist(api, entries, category_map, reporter=reporter)
        match_supplier_parts(api, entries, reporter=reporter)

        pcb_existing      = find_part_by_name_and_revision(api, f"{args.name} PCB", args.version)
        if pcb_existing is not None:
            reporter.record("REUSE", "PCB", f"{args.name} PCB rev {args.version}",
                            f"existing pk={pcb_existing.pk}")
        else:
            reporter.record("CREATE", "PCB", f"{args.name} PCB rev {args.version}")

        assembly_existing = find_part_by_name_and_revision(api, f"{args.name} Module", args.version)
        if assembly_existing is not None and getattr(assembly_existing, "is_template", False) is True:
            reporter.record("FAIL", "Assembly", f"{args.name} Module rev {args.version}",
                            _TEMPLATE_IN_LEGACY_MSG.format(
                                full_name=f"{args.name} Module", version=args.version,
                                pk=assembly_existing.pk))
        elif assembly_existing is not None:
            reporter.record("REUSE", "Assembly", f"{args.name} Module rev {args.version}",
                            f"existing pk={assembly_existing.pk}")
        else:
            reporter.record("CREATE", "Assembly", f"{args.name} Module rev {args.version}")

        stencil_existing  = find_part_by_name_and_revision(api, f"{args.name} SMT Stencil", args.version)
        if stencil_existing is not None:
            reporter.record("REUSE", "Stencil", f"{args.name} SMT Stencil rev {args.version}",
                            f"existing pk={stencil_existing.pk}")
        else:
            reporter.record("CREATE", "Stencil", f"{args.name} SMT Stencil rev {args.version}")

        # BomItem decisions: count from the reporter's own Parts records.
        # entry.inventree_part can't be relied on here because the dry-run
        # branches in ensure_parts_exist `continue` before appending — they
        # only record decisions. Use the reporter's Parts CREATE+REUSE count
        # as the closest proxy for "entries that would yield a BomItem".
        parts_resolved = sum(
            1 for r in reporter.records
            if r.category == "Parts" and r.action in ("CREATE", "REUSE")
        )
        if assembly_existing is None:
            reporter.record(
                "CREATE", "BomItem",
                f"{parts_resolved + 1} items (PCB + resolved entries)",
            )
        else:
            # Existing assembly: would create or skip depending on overlap
            # with existing BomItems. We can't predict the exact split
            # without simulating populate_bom against the real Part PKs
            # (which we don't have for the CREATE-branch parts in dry-run).
            reporter.record(
                "CREATE", "BomItem",
                f"up to {parts_resolved + 1} items (PCB + resolved entries)",
                "exact create/skip split known only at sync time",
            )

        reporter.print_report(title=f"bom_export {args.name} v{args.version}")
        if reporter.has_failures():
            sys.exit(1)
        return  # End of dry-run path

    # Non-dry-run path: original flow continues below.
    collector = ErrorCollector()

    # Resolve fab supplier now (not before the dry-run gate): get_or_create_supplier
    # calls Company.create when the named Company is missing, which would violate
    # the dry-run contract — same bug class as PR #31.
    fab_supplier = _resolve_fab_supplier(api, args.pcb_supplier)

    # Create any parts that don't exist in InvenTree yet
    ensure_parts_exist(api, entries, category_map)

    # Match every BOM entry to its InvenTree part via supplier SKU
    match_supplier_parts(api, entries, collector=collector)

    pcb_cat      = get_category_by_name(api, PCB_CATEGORY_NAME)
    assembly_cat = get_category_by_name(api, ASSEMBLY_CATEGORY_NAME)
    stencil_cat  = get_category_by_name(api, STENCIL_CATEGORY_NAME)

    pcb      = create_pcb_part(
        api, pcb_cat, args.name, args.version, args.pcb_image,
        fab_supplier=fab_supplier,
    )
    try:
        assembly = create_assembly_part(api, assembly_cat, args.name, args.version, args.assembly_image)
    except VariantSyncError as exc:
        annotate_error(str(exc))
        sys.exit(1)
    stencil  = create_stencil_part(
        api, stencil_cat, args.name, args.version, args.stencil_image,
        fab_supplier=fab_supplier,
    )

    # Link stencil ↔ PCB as related parts (not BOM – the stencil is a
    # production tool, not a consumed component of the assembly).
    # Idempotent via ensure_related_parts (PR-10): a bare
    # PartRelated.add_related crashed on re-sync with HTTP 400 "unique set".
    ensure_related_parts(api, pcb, stencil)

    populate_bom(api, assembly, pcb, entries, planned_builds=args.planned_builds)

    # Cost-report (Backlog #11) — Markdown into $GITHUB_STEP_SUMMARY + assembly.notes
    try:
        generate_cost_report(api, assembly, entries)
    except Exception as exc:
        log.warning("Cost-report generation failed: %s", exc)

    if args.output_dir:
        attach_kibot_outputs(api, pcb, assembly, stencil, args.output_dir)

    # Summary + exit-code: errors collected during match_supplier_parts above
    # surface here as a single aggregated report. Partial syncs still create
    # the PCB / Assembly / BOM (best-effort) — only the per-entry fails count
    # against the exit-code contract.
    if collector.has_errors():
        collector.print_summary()
        sys.exit(1)


# ---------------------------------------------------------------------------
# Variant mode entry point
# ---------------------------------------------------------------------------

def _validate_variants(raw: str, name: str, project_file: Optional[str]) -> list[str]:
    """Parse ``--variants`` with the rules of ``variants.py``.

    Validates against the KiCad project when it is available (default
    ``<name>.kicad_pro`` in the working directory).  Without a project file
    only the name rules are applied: the export step has already validated
    the list against the project before producing the output folders.
    Exits 1 on an invalid list.
    """
    pro = Path(project_file or f"{name}.kicad_pro")
    try:
        if pro.is_file():
            available = load_project_variants(pro)
        else:
            log.info("Project file %s not found; checking variant names only", pro)
            available = [v.strip() for v in raw.split(",")]
        return parse_variants(raw, available)
    except (VariantError, ValueError, KeyError) as exc:
        # print, not log: the "ERROR: " log prefix would hide the annotation.
        annotate_error(f"Invalid --variants {raw!r}: {exc}")
        sys.exit(1)


def _variant_file(output_dir: str, name: str, variant: str, suffix: str) -> Path:
    """``<output_dir>/<variant>/<file_stem(name, variant)>-<suffix>``."""
    return Path(output_dir) / variant / f"{file_stem(name, variant)}-{suffix}"


def _optional_image(path: Path) -> Optional[str]:
    """Return *path* as str if it exists, else None (logged: no image)."""
    if path.is_file():
        return str(path)
    log.warning("Image %s not found; Part is created without image", path)
    return None


BOM_CSV_COLUMNS = ("References", "Quantity Per PCB", "Part", "Value", "Footprint", "LCSC", "MOUSER")


def _bom_csv_problem(csv_path: Path) -> Optional[str]:
    """Why *csv_path* is not a usable KiBot BOM, or None.

    A header-only file is valid (every part DNP); a zero-byte file or one
    without the KiBot BOM header is not, because the reconcile would read it
    as "empty BOM" and delete every line (the InvenTree step runs even after
    a failed export).  Only the header is checked, not the rows.
    """
    try:
        with open(csv_path, newline="") as fh:
            header = next(csv.reader(fh), None)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        return f"unreadable ({exc})"
    if not header:
        return "empty file (no CSV header)"
    missing = [c for c in BOM_CSV_COLUMNS if c not in header]
    if missing:
        return f"missing column(s) {', '.join(missing)}"
    return None


def _load_variant_boms(output_dir: str, name: str, variants: list[str]) -> dict[str, list[BomEntry]]:
    """Load every variant's BOM CSV.  A missing or malformed CSV aborts
    (exit 1) before anything is changed in InvenTree."""
    boms: dict[str, list[BomEntry]] = {}
    for v in variants:
        csv_path = _variant_file(output_dir, name, v, "bom.csv")
        if not csv_path.is_file():
            annotate_error(f"BOM for variant {v!r} not found: {csv_path}")
            sys.exit(1)
        problem = _bom_csv_problem(csv_path)
        if problem:
            annotate_error(
                f"BOM for variant {v!r} is not a KiBot BOM CSV: {csv_path}: {problem}")
            sys.exit(1)
        boms[v] = load_bom(str(csv_path))
    return boms


def _match_variant_entries(
    api: InvenTreeAPI,
    boms: dict[str, list[BomEntry]],
    category_map,
    reporter: Optional[DryRunReporter] = None,
    collector: Optional[ErrorCollector] = None,
) -> None:
    """Resolve InvenTree Parts for all variants with ONE pass over the union.

    Entries are deduplicated by ``bom_key`` (lines shared by several
    variants are resolved — and, if new, created — once).  The resolved
    Parts are then copied to the equal entries of every variant, so each
    variant's full BOM has ``inventree_part`` filled for the cost report
    and ``minimum_stock``.
    """
    representatives: dict[tuple, BomEntry] = {}
    for entries in boms.values():
        for e in entries:
            representatives.setdefault(bom_key(e), e)
    union = list(representatives.values())
    log.info("Variant mode: %d unique BOM lines across %d variant(s)",
             len(union), len(boms))

    ensure_parts_exist(api, union, category_map, reporter=reporter)
    if reporter is not None:
        match_supplier_parts(api, union, reporter=reporter)
    else:
        match_supplier_parts(api, union, collector=collector)

    for entries in boms.values():
        for e in entries:
            rep = representatives[bom_key(e)]
            if rep is not e:
                e.inventree_part = list(rep.inventree_part)


def _reconcile_variant_boms(api, template, pcb, common, variant_parts, diffs,
                            collector: ErrorCollector) -> None:
    """Read and plan every BOM (template + all variants) first; write only if
    all reads succeeded.  Errors go to *collector* (exit 1 at the end)."""
    log.info("Template BOM: PCB + %d common line(s)", len(common))
    try:
        plans = [plan_bom(api, template, pcb, common, inherited=True)]
        for v, vpart in variant_parts.items():
            log.info("Variant %r: %d own line(s) on '%s'", v, len(diffs[v]), vpart.name)
            plans.append(plan_bom(api, vpart, None, diffs[v], inherited=False))
    except requests.exceptions.RequestException as exc:
        collector.add("BomItems", getattr(template, "name", str(template.pk)),
                      f"reading the BOMs failed ({exc}); no BOM was changed")
        return
    try:
        apply_bom_plans(api, plans)
    except BomSyncInterrupted as exc:
        collector.add("BomItems", getattr(template, "name", str(template.pk)), str(exc))


def _max_need_entries(boms: dict[str, list[BomEntry]]) -> list[BomEntry]:
    """One entry per InvenTree Part pk carrying its highest qty over all
    variants (the full variant BOMs), for a single ``_update_min_stock``."""
    best: dict[int, BomEntry] = {}
    for entries in boms.values():
        for e in entries:
            for inv_part in e.inventree_part:
                pk = int(inv_part.pk)
                if pk not in best or e.qty > best[pk].qty:
                    best[pk] = dataclasses.replace(e, inventree_part=[inv_part])
    return list(best.values())


def _record_existing(
    reporter: DryRunReporter, category: str, full_name: str, version: str, existing,
) -> None:
    target = f"{full_name} rev {version}"
    if existing is not None:
        reporter.record("REUSE", category, target, f"existing pk={existing.pk}")
    else:
        reporter.record("CREATE", category, target)


def _dry_run_variants(
    api: InvenTreeAPI,
    args: argparse.Namespace,
    variants: list[str],
    boms: dict[str, list[BomEntry]],
    category_map,
    reporter: DryRunReporter,
) -> None:
    """Dry-run of the variant flow: record decisions, never create."""
    name, version = args.name, args.version
    _match_variant_entries(api, boms, category_map, reporter=reporter)

    find = find_part_by_name_and_revision
    _record_existing(reporter, "PCB", f"{name} PCB", version,
                     find(api, f"{name} PCB", version))

    template_name = f"{name} Module"
    template = find(api, template_name, version)
    if template is not None and not getattr(template, "is_template", False):
        reporter.record("FAIL", "Assembly", f"{template_name} rev {version}",
                        f"existing pk={template.pk} is not a template "
                        "(would abort with VariantSyncError)")
    else:
        _record_existing(reporter, "Assembly", template_name, version, template)

    for v in variants:
        full_name = variant_part_name(name, v)
        existing = find(api, full_name, version)
        variant_of = getattr(existing, "variant_of", None) if existing is not None else None
        if existing is not None and (
                template is None or variant_of is None or int(variant_of) != int(template.pk)):
            reporter.record("FAIL", "Assembly", f"{full_name} rev {version}",
                            f"existing pk={existing.pk} has variant_of={variant_of}, "
                            "not the template (would abort with VariantSyncError)")
        else:
            _record_existing(reporter, "Assembly", full_name, version, existing)

    _record_existing(reporter, "Stencil", f"{name} SMT Stencil", version,
                     find(api, f"{name} SMT Stencil", version))
    for old in find_legacy_stencils(api, name, variants, version):
        reporter.record("SKIP", "Stencil", f"{old.name} rev {version}",
                        f"existing pk={old.pk}, obsolete per-variant stencil: "
                        "delete by hand")

    if template is not None and getattr(template, "is_template", False):
        try:
            check_no_orphan_variants(api, template, name, variants, version)
        except VariantSyncError as exc:
            reporter.record("FAIL", "Assembly", f"{template_name} rev {version}",
                            f"{exc} (would abort with VariantSyncError)")

    common, diffs = split_variant_boms(boms)
    # The exact create/update/delete split needs the resolved Part PKs, which
    # a dry-run does not have; report the reconcile target per Part instead.
    reconcile_note = ("reconcile: missing lines created, flag/qty updated, "
                      "own lines not in this set DELETED")
    reporter.record("CREATE", "BomItem",
                    f"{template_name}: PCB + {len(common)} common line(s), inherited",
                    reconcile_note)
    for v in variants:
        reporter.record("CREATE", "BomItem",
                        f"{variant_part_name(name, v)}: {len(diffs[v])} own line(s)",
                        reconcile_note)

    reporter.print_report(file=sys.stdout,
                          title=f"bom_export {name} v{version} (variants: {', '.join(variants)})")
    if reporter.has_failures():
        sys.exit(1)


def main_variants(args: argparse.Namespace) -> None:
    """Sync a module with KiCad design variants (``--variants``).

    Creates one shared ``<P> PCB``, a template ``<P> Module`` whose BOM is
    the PCB plus the lines common to all variants (``inherited=True``), and
    one variant Part per variant whose own BOM holds only its diff lines.
    Stencil: one shared ``<P> SMT Stencil``, linked to the PCB.  The export
    (``shared_stencil.py``) made every variant's stencil the base design's,
    so its files come from the first folder.  Per-variant stencils of
    earlier syncs are only reported (WARNING), never deleted.
    """
    name, version = args.name, args.version
    variants = _validate_variants(args.variants, name, args.project_file)
    boms = _load_variant_boms(args.output_dir, name, variants)
    category_map = load_category_map(args.categories)

    def vfile(v: str, suffix: str) -> Path:
        return _variant_file(args.output_dir, name, v, suffix)

    first = variants[0]
    api = InvenTreeAPI()

    if args.dry_run:
        _dry_run_variants(api, args, variants, boms, category_map, DryRunReporter())
        return

    collector = ErrorCollector()
    fab_supplier = _resolve_fab_supplier(api, args.pcb_supplier)

    pcb_cat      = get_category_by_name(api, PCB_CATEGORY_NAME)
    assembly_cat = get_category_by_name(api, ASSEMBLY_CATEGORY_NAME)
    stencil_cat  = get_category_by_name(api, STENCIL_CATEGORY_NAME)

    # Template + variants first: a conflicting existing Part aborts the sync
    # before any component Part, PCB, stencil or BomItem is touched.
    try:
        template = create_template_part(
            api, assembly_cat, name, version,
            _optional_image(vfile(first, "3D_top-with.png")))
        # Before creating new variant Parts: an aborted run must not leave
        # a stray variant behind.
        check_no_orphan_variants(api, template, name, variants, version)
        variant_parts = {
            v: create_variant_part(
                api, assembly_cat, template, name, v, version,
                _optional_image(vfile(v, "3D_top-with.png")))
            for v in variants
        }
    except VariantSyncError as exc:
        annotate_error(str(exc))
        sys.exit(1)

    _match_variant_entries(api, boms, category_map, collector=collector)

    pcb = create_pcb_part(
        api, pcb_cat, name, version,
        _optional_image(vfile(first, "3D_top-without.png")),
        fab_supplier=fab_supplier,
    )

    stencil = create_stencil_part(
        api, stencil_cat, name, version,
        _optional_image(vfile(first, "stencil_top.png")),
        fab_supplier=fab_supplier,
    )
    ensure_related_parts(api, pcb, stencil)
    warn_legacy_stencils(find_legacy_stencils(api, name, variants, version), version)

    common, diffs = split_variant_boms(boms)
    # The BOM reconcile deletes lines that are not wanted. A line whose Part
    # could not be resolved (e.g. a transient API error) would look unwanted,
    # so with any matching error the BOMs are left untouched for this run.
    bom_sync = not collector.has_errors()
    if not bom_sync:
        log.error("Part matching had errors: BOMs of the template and variant "
                  "Parts are NOT reconciled in this run (re-run when fixed)")
    else:
        _reconcile_variant_boms(api, template, pcb, common, variant_parts, diffs, collector)

    for v in variants:
        vpart = variant_parts[v]
        try:
            generate_cost_report(api, vpart, boms[v])
        except Exception as exc:
            log.warning("Cost-report generation failed for %s: %s", vpart.name, exc)

    if args.planned_builds > 0:
        # One pass over all variants (max wins per Part). Per-variant calls
        # would let a later variant's stale Part object overwrite a higher
        # value saved for an earlier one.
        _update_min_stock(_max_need_entries(boms), args.planned_builds)

    # Attachments: PCB and stencil files once (first folder), each variant
    # its own schematic/BOM/iBOM.
    for i, v in enumerate(variants):
        attach_kibot_outputs(
            api,
            pcb if i == 0 else None,
            variant_parts[v],
            stencil if i == 0 else None,
            str(Path(args.output_dir) / v),
        )

    if collector.has_errors():
        collector.print_summary()
        sys.exit(1)


class _LastError(logging.Handler):
    """Remember the most recent ERROR record, for aborts that only log."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.message = ""

    def emit(self, record: logging.LogRecord) -> None:
        self.message = record.getMessage()


def run() -> None:
    """``main()`` with a guaranteed GitHub annotation on every failure path,
    so an abort never leaves the step red without a visible reason."""
    last = _LastError()
    log.addHandler(last)
    _collectors.clear()
    global _failure_reported
    _failure_reported = False
    try:
        main()
    except SystemExit as exc:
        if exc.code not in (None, 0) and not _failure_reported:
            reason = last.message or "see the step log"
            report_failure("InvenTree sync failed",
                           [f"bom_export aborted (exit {exc.code}): {reason}"])
        raise
    except Exception as exc:
        # Already listed by print_summary() if the failure was reported.
        collected = [] if _failure_reported else [
            f"[{c}] {t} — {r}" for col in _collectors for c, t, r in col.errors]
        report_failure("InvenTree sync failed",
                       [f"{type(exc).__name__}: {exc}", *collected])
        raise
    finally:
        log.removeHandler(last)


if __name__ == "__main__":
    run()
