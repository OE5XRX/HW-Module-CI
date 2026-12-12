#!/usr/bin/env python3
"""
Give every design variant of a module the same SMT stencil.

One stencil per module revision is enough for all variants: KiBot removes
the paste of a variant's DNP parts, so each variant folder would otherwise
carry its own stencil. The shared stencil is the paste layer of the KiCad
base design (exported without a variant into a separate folder), which
holds every pad that is fitted in at least one variant as long as the base
fits every part. That is checked: a variant paste opening the base lacks
is a hard error, because a stencil without it would leave a fitted part
without paste.

Replaced in ``output/<variant>/`` (names and paths stay as they are):

* ``<stem>-stencil_top.svg`` (the PNG is rendered from it afterwards),
* the paste gerbers (``*-F_Paste.gtp``, ``*-B_Paste.gbp``) inside the
  JLCPCB package ZIP(s) and any loose copy.

Everything is checked before the first file is written.

CLI (after the per-variant rename, before the stencil PNG):
  python3 scripts/shared_stencil.py --project <P> --base-dir _stencil \
      --output-dir output <variant>...
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import zipfile
from fractions import Fraction
from pathlib import Path

from variants import escape_annotation, file_stem

STENCIL_SVG = "stencil_top.svg"
# The paste layers of KiBot's JLCPCB_stencil gerbers (Protel extensions).
BASE_PASTE_LAYERS = ("-F_Paste.gtp", "-B_Paste.gbp")
_PASTE_GERBER_RE = re.compile(r"-[FB]_Paste\.g[tb]p$")

# Drawing elements of KiCad's SVG plotter; <title> carries the plot time.
_SVG_ELEMENT_RE = re.compile(
    r"<(?:path|circle|ellipse|rect|line|polyline|polygon)\b[^>]*>")
_APERTURE_DEF_RE = re.compile(r"^%ADD(\d+)(.*)\*%$")
# Apertures are D10 and up; a bare D01/D02/D03 is a deprecated operation.
_APERTURE_SELECT_RE = re.compile(r"^(?:G54)?D([1-9]\d+)\*$")
_FORMAT_RE = re.compile(r"^%FS([LT])([AI])X(\d)(\d)Y(\d)(\d)\*%$")
# Optional interpolation prefix (G01 linear, G02/G03 arcs), then any of
# X/Y/I/J in that order, then the operation code.
_OPERATION_RE = re.compile(
    r"^(G0[123])?(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?(D0[123])\*$")
_INTERPOLATION_RE = re.compile(r"^G0[123]\*$")
# Attribute lines (%TF, %TA, %TO, %TD) carry metadata, no geometry.
_ATTRIBUTE_RE = re.compile(r"^%T[FAOD].*\*%$")
# Coordinates are compared in nanometres.
_NM_PER_UNIT = {"MM": 1_000_000, "IN": 25_400_000}


class StencilError(RuntimeError):
    """The shared stencil cannot be built (missing file or missing pad)."""


def svg_objects(text: str) -> set[str]:
    """The drawing elements of a KiCad SVG plot, without the timestamp."""
    return set(_SVG_ELEMENT_RE.findall(text))


def gerber_objects(text: str, source: str = "gerber") -> set[tuple]:
    """The drawn objects of a gerber as comparable tuples.

    The modal state is resolved first, so two files compare by geometry,
    not by text: X/Y are modal (an omitted coordinate keeps its previous
    value), coordinates are converted to absolute nanometres using the
    ``%FS`` format and ``%MO`` unit, and every object carries the
    interpolation mode (G01/G02/G03), the quadrant mode (G74/G75) and the
    polarity in effect. A line draws from the current point, so the start
    point is part of it.

    Aperture numbers are replaced by their definitions (plus the unit):
    KiCad only defines the apertures a file uses, so the same pad gets
    another D-code once another pad is missing. A macro aperture (``%AM``,
    e.g. KiCad's per-file ``FreePoly0``) is keyed by its macro body
    instead of its name. Regions (``G36``…``G37``) are one object each.

    Anything this parser cannot resolve safely (incremental or
    trailing-zero format, coordinates before ``%FS``/``%MO``, clear
    polarity, step-repeat,
    unknown commands, a draw without a current point) raises
    :class:`StencilError` instead of being compared as text.
    """
    def fail(lineno: int, why: str) -> StencilError:
        return StencilError(f"{source}:{lineno}: {why}; refusing to compare "
                            "this paste gerber")

    macros: dict[str, str] = {}
    macro: list[str] | None = None
    apertures: dict[str, tuple] = {}
    decimals: tuple[int, int] | None = None
    unit: str | None = None
    current: tuple | None = None
    polarity = "D"
    interpolation = "G01"
    quadrant = "G75"
    point: tuple[Fraction, Fraction] | None = None
    region: list[tuple] | None = None
    region_start: tuple | None = None
    objects: set[tuple] = set()

    def coordinate(lineno: int, raw: str | None, axis: int) -> Fraction | None:
        if raw is None:
            return None
        if decimals is None:
            raise fail(lineno, "coordinate before %FS")
        if unit is None:
            raise fail(lineno, "coordinate before %MO")
        return Fraction(int(raw) * _NM_PER_UNIT[unit], 10 ** decimals[axis])

    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("G04") or line == "M02*":
            continue
        if macro is not None or line.startswith("%AM"):
            # %AM<name>*, body lines ..., closed by a line ending in "%"
            macro = (macro or []) + [line]
            if line.endswith("%") and (len(macro) > 1 or line.endswith("*%")):
                head, *body = macro
                name = head[3:].split("*", 1)[0]
                macros[name] = "".join(body) + head[len(name) + 3:]
                macro = None
            continue
        if m := _FORMAT_RE.match(line):
            zeros, notation, _, xdec, _, ydec = m.groups()
            if notation != "A":
                raise fail(lineno, "incremental coordinates (%FS…I…) not supported")
            if zeros != "L":
                raise fail(lineno, "trailing-zero omission (%FST…) not supported")
            decimals = (int(xdec), int(ydec))
        elif line in ("%MOMM*%", "%MOIN*%"):
            unit = line[3:5]
        elif _ATTRIBUTE_RE.match(line):
            continue
        elif m := _APERTURE_DEF_RE.match(line):
            definition = m.group(2)
            name, _, params = definition.partition(",")
            if name in macros:
                # Key by macro body, not name: KiCad numbers FreePoly<n>
                # per file, so the same shape can get another name.
                definition = f"AM[{macros[name]}],{params}"
            apertures[m.group(1)] = (unit, definition)
        elif line == "%LPD*%":
            polarity = "D"
        elif line == "%LPC*%":
            # Clear polarity erases earlier objects; a subset check on
            # objects cannot model that (the base could erase a variant
            # opening). KiCad paste layers never use it.
            raise fail(lineno, "clear polarity (%LPC) not supported")
        elif line in ("G74*", "G75*"):
            quadrant = line[:3]
        elif _INTERPOLATION_RE.match(line):
            interpolation = line[:3]
        elif line == "G36*":
            if region is not None:
                raise fail(lineno, "nested G36")
            region, region_start = [], point
        elif line == "G37*":
            if region is None:
                raise fail(lineno, "G37 without G36")
            # A region that does not open with a move starts at the
            # current point, which then belongs to its shape.
            if not region or region[0][0] != "move":
                region.insert(0, ("start", region_start))
            objects.add(("region", polarity, tuple(region)))
            region = None
        elif m := _APERTURE_SELECT_RE.match(line):
            if m.group(1) not in apertures:
                raise fail(lineno, f"undefined aperture D{m.group(1)}")
            current = apertures[m.group(1)]
        elif m := _OPERATION_RE.match(line):
            mode, rx, ry, ri, rj, op = m.groups()
            interpolation = mode or interpolation
            x, y = coordinate(lineno, rx, 0), coordinate(lineno, ry, 1)
            i, j = coordinate(lineno, ri, 0), coordinate(lineno, rj, 1)
            if (x is None or y is None) and point is None:
                raise fail(lineno, "coordinate omitted with no current point")
            target = (point[0] if x is None else x, point[1] if y is None else y)
            if op == "D01":
                if point is None:
                    raise fail(lineno, "draw without a current point")
                if interpolation == "G01":
                    segment = ("line", point, target)
                else:
                    segment = ("arc", interpolation, quadrant, point, target,
                               i or Fraction(0), j or Fraction(0))
                if region is not None:
                    region.append(segment)
                else:
                    if current is None:
                        raise fail(lineno, "draw without an aperture")
                    objects.add((segment[0], polarity, current, *segment[1:]))
            elif op == "D02":
                if region is not None:
                    region.append(("move", target))
            else:
                if region is not None:
                    raise fail(lineno, "flash (D03) inside a region")
                if current is None:
                    raise fail(lineno, "flash without an aperture")
                objects.add(("flash", polarity, current, *target))
            point = target
        else:
            raise fail(lineno, f"unsupported gerber command {line[:40]!r}")
    if region is not None:
        raise fail(len(text.splitlines()), "G36 without G37")
    return objects


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise StencilError(f"Cannot read {path}: {exc}") from exc


def _read(path: Path) -> str:
    try:
        return _read_bytes(path).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StencilError(f"Cannot read {path}: {exc}") from exc


def _missing_message(variant: str, where: str, count: int,
                     what: str = "paste opening(s)") -> str:
    return (
        f"Variant '{variant}': {where} has {count} {what} that the "
        "KiCad base design does not have. The shared stencil is the base "
        "design's paste layer, so every part fitted in any variant must be "
        "fitted in the base design (variants may only mark parts DNP). "
        "Fit the part in the base design and set DNP in the variants that "
        "leave it out.")


def _paste_targets(variant_dir: Path) -> tuple[list[Path], list[Path]]:
    """ZIPs and loose files in *variant_dir* that carry paste gerbers."""
    zips = sorted(variant_dir.rglob("*.zip"))
    loose = sorted(p for p in variant_dir.rglob("*")
                   if p.is_file() and _PASTE_GERBER_RE.search(p.name))
    return zips, loose


def share_stencil(project: str, base_dir: Path, output_dir: Path,
                  variants: list[str]) -> list[str]:
    """Replace every variant's stencil with the base design's stencil.

    Raises :class:`StencilError` (before any change) if a base file is
    missing, a variant lacks a paste gerber, or a variant has a paste
    opening the base does not have.

    Returns warnings for base openings that no listed variant uses (a part
    fitted in the base but DNP in every variant): the stencil would put
    paste on pads that stay empty in every build.
    """
    base_dir, output_dir = Path(base_dir), Path(output_dir)
    base_svg_path = base_dir / f"{project}-{STENCIL_SVG}"
    base_svg = _read(base_svg_path)
    base_svg_objs = svg_objects(base_svg)

    # Paste layer suffix ("-F_Paste.gtp") -> base gerber bytes (copied as is)
    base_gerbers: dict[str, bytes] = {}
    for path in sorted(base_dir.rglob(f"{project}-*")):
        if path.is_file() and _PASTE_GERBER_RE.search(path.name):
            base_gerbers[path.name[len(project):]] = _read_bytes(path)
    absent = [s for s in BASE_PASTE_LAYERS if s not in base_gerbers]
    if absent:
        # KiBot's JLCPCB_stencil plots both sides, an empty file for an
        # unused side; a missing one would leave that side variant-specific.
        raise StencilError(
            f"Base export {base_dir} lacks paste gerber(s) "
            f"{', '.join(project + s for s in absent)}")
    base_gerber_objs = {
        s: gerber_objects(b.decode("utf-8", errors="replace"),
                          source=f"base {project}{s}")
        for s, b in base_gerbers.items()}

    def paste_suffix(name: str) -> str | None:
        return next((s for s in base_gerbers if name.endswith(s)), None)

    # Check everything first ...
    plan: list[tuple[Path, list[Path], list[Path]]] = []
    # Union of what the variants draw, to report base openings no variant uses
    svg_used: set[str] = set()
    gerber_used: dict[str, set[tuple]] = {s: set() for s in base_gerbers}
    for v in variants:
        vdir = output_dir / v
        svg_path = vdir / f"{file_stem(project, v)}-{STENCIL_SVG}"
        variant_svg = svg_objects(_read(svg_path))
        missing = variant_svg - base_svg_objs
        if missing:
            # The render also holds F.Silkscreen and Edge.Cuts, so a
            # difference is not necessarily a paste opening.
            raise StencilError(_missing_message(
                v, str(svg_path), len(missing),
                "drawing element(s) (paste, silkscreen or outline)"))
        svg_used |= variant_svg

        all_zips, loose = _paste_targets(vdir)
        zips: list[Path] = []
        found: set[str] = set()
        for zip_path in all_zips:
            try:
                with zipfile.ZipFile(zip_path) as z:
                    members = [(n, paste_suffix(n)) for n in z.namelist()
                               if _PASTE_GERBER_RE.search(n)]
                    for name, s in members:
                        if s is None:
                            raise StencilError(
                                f"Variant '{v}': {zip_path}:{name} has no base "
                                "counterpart")
                    for name, s in members:
                        found.add(s)
                        text = z.read(name).decode("utf-8", errors="replace")
                        objs = gerber_objects(
                            text, source=f"variant '{v}' {zip_path}:{name}")
                        gerber_used[s] |= objs
                        extra = objs - base_gerber_objs[s]
                        if extra:
                            raise StencilError(_missing_message(
                                v, f"{zip_path}:{name}", len(extra)))
            except (OSError, zipfile.BadZipFile) as exc:
                raise StencilError(f"Cannot read {zip_path}: {exc}") from exc
            if members:
                zips.append(zip_path)
        for path in loose:
            s = paste_suffix(path.name)
            if s is None:
                raise StencilError(f"Variant '{v}': {path} has no base counterpart")
            found.add(s)
            objs = gerber_objects(_read(path), source=f"variant '{v}' {path}")
            gerber_used[s] |= objs
            extra = objs - base_gerber_objs[s]
            if extra:
                raise StencilError(_missing_message(v, str(path), len(extra)))
        absent = sorted(set(base_gerbers) - found)
        if absent:
            raise StencilError(
                f"Variant '{v}': no paste gerber {', '.join(absent)} in {vdir} "
                "(expected inside the JLCPCB package)")
        plan.append((svg_path, zips, loose))

    warnings: list[str] = []
    listed = ", ".join(variants)
    svg_unused = len(base_svg_objs - svg_used)
    if svg_unused:
        # The render also holds silkscreen and outline: no paste claim here.
        warnings.append(
            f"Shared stencil: {base_svg_path} has {svg_unused} drawing "
            f"element(s) that none of the variants {listed} draws. If these are "
            "paste openings, a part fitted in the KiCad base design is DNP in "
            "every listed variant; check the variants list or the DNP settings.")
    for s in sorted(base_gerbers):
        count = len(base_gerber_objs[s] - gerber_used[s])
        if count:
            warnings.append(
                f"Shared stencil: {project}{s} has {count} paste opening(s) that "
                f"none of the variants {listed} uses (fitted in the KiCad base "
                "design but DNP in every listed variant). Those pads get paste "
                "without a part; check the variants list or the DNP settings.")

    # ... then replace.
    for svg_path, zips, loose in plan:
        shutil.copyfile(base_svg_path, svg_path)
        for path in loose:
            path.write_bytes(base_gerbers[paste_suffix(path.name)])
        for zip_path in zips:
            _replace_in_zip(zip_path, base_gerbers, paste_suffix)
    return warnings


def _replace_in_zip(zip_path: Path, base_gerbers: dict[str, bytes], paste_suffix) -> None:
    """Rewrite *zip_path* with its paste members replaced, order kept."""
    tmp = zip_path.with_name(zip_path.name + ".tmp")
    with zipfile.ZipFile(zip_path) as src, \
            zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            s = paste_suffix(info.filename)
            data = base_gerbers[s] if s else src.read(info)
            dst.writestr(info, data)
    tmp.replace(zip_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--project", required=True, help="KiCad project basename")
    parser.add_argument("--base-dir", required=True, type=Path,
                        help="KiBot stencil export of the base design (no variant)")
    parser.add_argument("--output-dir", required=True, type=Path,
                        help="folder holding output/<variant>/")
    parser.add_argument("variants", nargs="+", help="variant names")
    args = parser.parse_args(argv)
    try:
        warnings = share_stencil(args.project, args.base_dir, args.output_dir,
                                 args.variants)
    except StencilError as exc:
        print(f"::error::{escape_annotation(str(exc))}", file=sys.stderr)
        return 1
    for warning in warnings:
        print(f"::warning::{escape_annotation(warning)}")
    print(f"Shared stencil (base design) written to: {', '.join(args.variants)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
