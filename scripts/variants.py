#!/usr/bin/env python3
"""
Parse and validate the `variants` workflow input for a HW-Module-* repo.

The input is a comma-separated list of KiCad 10 design-variant names
(e.g. "2m,70cm" or "default,Slot"). Every name except the reserved
`default` (the KiCad base design) must exist in the project's
`.kicad_pro` under `schematic.variants[].name`. Names end up in file
names, website paths and shell/YAML, so they are restricted to
[A-Za-z0-9._+-] and must not collide with major-archive folders (v<N>).

CLI:
  python3 scripts/variants.py --project <P>.kicad_pro --variants "<raw>"

prints one variant per line on stdout (nothing for an empty list). On a
validation error it exits 1 with a `::error::` annotation on stderr.

  python3 scripts/variants.py --project <P>.kicad_pro \
      --rename-dir output/<variant> --variant <variant>

renames the KiBot outputs of one variant folder to <P>-<variant>-<suffix>.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEFAULT = "default"

# Archive folders are v<N>/ — a variant folder must never shadow them.
_ARCHIVE_RE = re.compile(r"^v[0-9]")
# No leading "_": Jekyll skips _-prefixed folders on oe5xrx.org.
_SAFE_RE = re.compile(r"^[A-Za-z0-9+][A-Za-z0-9._+-]*$")


class VariantError(ValueError):
    """Raised when the variants input is invalid."""


def load_project_variants(kicad_pro: Path) -> list[str]:
    """Return the variant names declared in a KiCad 10 project file."""
    data = json.loads(Path(kicad_pro).read_text(encoding="utf-8"))
    entries = (data.get("schematic") or {}).get("variants") or []
    return [e["name"] for e in entries if isinstance(e, dict) and e.get("name")]


def _check_name(name: str, seen: set[str], available: list[str]) -> None:
    if re.search(r"\s", name) or "/" in name:
        raise VariantError(
            f"Variant name '{name}' must not contain whitespace or '/'"
        )
    if not _SAFE_RE.match(name):
        raise VariantError(
            f"Variant name '{name}' contains unsafe characters "
            "(allowed: A-Z a-z 0-9 . _ + -, not starting with '.', '-' or '_')"
        )
    if _ARCHIVE_RE.match(name):
        raise VariantError(
            f"Variant name '{name}' must not start with v<digit> "
            "(collides with major-archive folders)"
        )
    if name in seen:
        raise VariantError(f"Duplicate variant name '{name}'")
    if name != DEFAULT and name not in available:
        known = ", ".join(available) if available else "none"
        raise VariantError(
            f"Variant '{name}' is not defined in the KiCad project "
            f"(known: {known}; '{DEFAULT}' is always allowed)"
        )


def parse_variants(raw: str, available: list[str]) -> list[str]:
    """Parse a comma-separated variants list, preserving order.

    Returns [] for an empty or whitespace-only input. Raises VariantError
    on empty entries, unsafe/reserved names, duplicates or names unknown
    to the project.
    """
    if not raw.strip():
        return []
    result: list[str] = []
    seen: set[str] = set()
    for entry in raw.split(","):
        name = entry.strip()
        if not name:
            raise VariantError(
                f"Variants list {raw!r} contains an empty entry "
                "(double or trailing comma?)"
            )
        _check_name(name, seen, available)
        seen.add(name)
        result.append(name)
    return result


def file_stem(project: str, variant: str) -> str:
    """Return the output file stem: `<P>` for default, else `<P>-<variant>`."""
    return project if variant == DEFAULT else f"{project}-{variant}"


def rename_outputs(variant_dir: Path, project: str, variant: str) -> list[Path]:
    """Rename KiBot outputs in *variant_dir* (recursively) to ``file_stem``.

    KiBot names every output ``<P>`` + ``-``/``_``/``.`` + suffix
    (``<P>-bom.csv``, ``JLCPCB/<P>_bom_jlc.csv``). The project prefix is
    replaced by ``<P>-<variant>``; ``default`` and other files stay as they
    are. Returns the new paths.
    """
    stem = file_stem(project, variant)
    if stem == project:
        return []
    renamed: list[Path] = []
    for f in sorted(p for p in Path(variant_dir).rglob("*") if p.is_file()):
        rest = f.name[len(project):]
        if f.name.startswith(project) and rest[:1] in ("-", "_", "."):
            target = f.with_name(stem + rest)
            f.rename(target)
            renamed.append(target)
    return renamed


def _escape_annotation(text: str) -> str:
    """Escape a GitHub workflow-command message (``%``, CR, LF), so a name
    with an embedded newline cannot start a second workflow command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--project", required=True, type=Path,
                        help="path to the <P>.kicad_pro file")
    parser.add_argument("--variants", default="",
                        help="comma-separated variant names")
    parser.add_argument("--rename-dir", type=Path, default=None,
                        help="rename the KiBot outputs in this folder to "
                             "<P>-<variant>-<suffix> (needs --variant)")
    parser.add_argument("--variant", default=None,
                        help="variant name for --rename-dir")
    args = parser.parse_args(argv)
    if args.rename_dir is not None:
        if not args.variant:
            parser.error("--rename-dir requires --variant")
        for target in rename_outputs(args.rename_dir, args.project.stem, args.variant):
            print(target)
        return 0
    try:
        variants = parse_variants(args.variants,
                                  load_project_variants(args.project))
    except VariantError as exc:
        print(f"::error::{_escape_annotation(str(exc))}", file=sys.stderr)
        return 1
    for v in variants:
        print(v)
    return 0


if __name__ == "__main__":
    sys.exit(main())
