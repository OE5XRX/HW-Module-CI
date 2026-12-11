# Design-Varianten durchgängig — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** KiCad-10-Design-Varianten werden pro Modul opt-in von der HW-CI vollständig pro Variante exportiert, auf oe5xrx.org in Variantenordnern veröffentlicht und in InvenTree als Template + Varianten mit vererbter Schnittmengen-BOM angelegt. FMTransceiver (2m/70cm) und DeviceTester (default/Slot) werden umgestellt.

**Architecture:** Ein neuer optionaler Workflow-Input `variants` in den reusable Workflows `create-release-docs`/`create-debug-docs`. `scripts/variants.py` validiert die Liste gegen `.kicad_pro`. Eine neue Composite-Action `export-production` kapselt KiBot-Export + Stencil-PNG, flach (ohne Varianten) oder pro Variante nach `output/<variant>/`. `bom_export.py` bekommt einen Varianten-Modus, der die BOMs mit `split_variant_boms` in Schnittmenge (Template, `inherited`) und Differenz (Variante) teilt.

**Tech Stack:** GitHub Actions (reusable workflows + composite actions), KiBot 1.9.1 im Image `ghcr.io/inti-cmnb/kicad10_auto_full:1.9.1-2_k10.0.5_d13.2_b4.2.4LTS`, Python 3 + `inventree` (pytest unter `scripts/tests/`), Jekyll-Deploy nach `OE5XRX/OE5XRX.github.io`.

**Spec:** `docs/superpowers/specs/2026-12-10-design-variants-design.md` (gleicher Branch `feat/design-variants` in HW-Module-CI).

## Global Constraints

- Ohne `variants`-Input (leer/nicht gesetzt) bleibt alles wie heute: gleiche Dateinamen, gleiche flache `output/`-Struktur, gleiche InvenTree-Teilnamen (`<P> PCB`, `<P> Module`, `<P> SMT Stencil`), gleiche Website-Pfade.
- `default` = reservierter Name für die KiCad-Basis; wird nur gebaut, wenn er in der Liste steht.
- Variantennamen: müssen in `.kicad_pro` unter `schematic.variants[].name` existieren (außer `default`), dürfen nicht mit `v<Ziffer>` beginnen (Regex `^v[0-9]`), keine Duplikate, kein `/`, kein Whitespace. Verstoß = CI schlägt hart fehl.
- Dateinamen pro Variante: `output/<variant>/<P>-<variant>-<suffix>`; für `default`: `output/default/<P>-<suffix>`. `<suffix>` = exakt die heutigen Suffixe (`bom.csv`, `bom.html`, `ibom.html`, `schematic.pdf`, `3D.step`, `3D_top.png`, `3D_bottom.png`, `3D_top-with.png`, `3D_top-without.png`, `stencil_top.svg`, `stencil_top.png`, `JLCPCB/…`).
- InvenTree mit Varianten, pro Revision (= Release-Version ohne `v`): Template `<P> Module` (`is_template=True`, `assembly=True`, `component=True`), Varianten `<P> <variant> Module` bzw. `<P> Module (default)` mit `variant_of=<Template>`, `assembly=True`, `trackable=True`, `component=True`. Ein gemeinsames `<P> PCB`.
- Template-BOM = PCB + Schnittmenge aller Varianten, alle Zeilen `inherited=True`. Varianten-BOM = nur Differenz, `inherited=False`, ohne PCB.
- Konsumenten pinnen `@main`: HW-Module-CI-PR muss vor allen Consumer-PRs gemergt sein.
- Quiet-Window: zwischen 07:00 und 16:30 keine Commits, Pushes, PR-Kommentare oder Merges; in diesem Fenster nur lokal uncommittet arbeiten.
- Squash-Merge, ein PR pro Repo. Spec + Plan + CI-Code auf **einem** Branch `feat/design-variants` in HW-Module-CI.

## Review Focus

1. **Variante mit Gruppierungswechsel in der BOM** (z. B. ein überschriebener Value teilt eine KiBot-Gruppenzeile `C1,C2` in zwei Zeilen): Die Zeilen sind dann nicht in allen Varianten gleich und landen bei den Varianten. Erwartet: Geerbte + eigene Zeilen ergeben pro Variante exakt die Varianten-BOM (Reference-Set und Mengen). → Test in Task 4.
2. **Zweiter Sync derselben Release** (Re-Run des Workflows): Erwartet: Es wird nichts doppelt angelegt, weder Template noch Variante noch BomItems. → Test in Task 5.
3. **Ein bestehendes `<P> Module` derselben Revision ist kein Template** (z. B. ein früherer Lauf ohne Varianten): Erwartet: harter Fehler mit klarer Meldung, kein stilles Umbauen. → Test in Task 5.
4. **Major-Archiv mit Variantenordnern**: Erwartet: `v<N>/` enthält `2m/`, `70cm/` usw. vollständig, und `nav_exclude` wird auch in Unterordnern gesetzt. → Test in Task 6.
5. **Tippfehler in `variants`** (`70m` statt `70cm`) oder ein Name, der mit `v1` beginnt: Erwartet: Abbruch vor dem KiBot-Export mit dem Namen in der Meldung. → Test in Task 2.

---

### Task 0 (User, KiCad-GUI): FM-Varianten im Schaltplan anlegen

**Status: ERLEDIGT 2026-12-10.** Peter hat `origin/feat/variants-2m-70cm` gepusht (Commit `6d47260`). Geprüft mit kicad-cli 10.0.8: Die BOM pro Variante stimmt (2m: SA818V/C3001504 + LFCN-180/139-LFCN-180, 70cm: SA818U/**C3001507** + LFCN-490/139-LFCN-490), die übrigen 67 Zeilen sind identisch, ERC hat dieselben 4 Meldungen wie `main`. **Hinweis für Task 1:** Die Feld-Overrides stehen nur im Schaltplan. Die PCB-Footprints tragen die Basis-Values (`SA818`, `LFCN-xxx`). PCB-basierte Ausgaben (iBOM, JLCPCB-CPL/-BOM, Renders-Labels) müssen deshalb gezielt auf die richtigen Variantenwerte geprüft werden.

Das ist ein Hardware-Schritt, den Peter in KiCad 10 macht. Field-Overrides pro Variante werden nicht von Hand ins s-expr geschrieben. Ergebnis ist ein lokaler Branch `feat/variants-2m-70cm` in HW-Module-FMTransceiver, der vom Spike (Task 1) und von Task 7 benutzt wird.

- [ ] Projekt in KiCad 10 öffnen und speichern (Format-Upgrade).
- [ ] Basis: U101 Value `SA818`, LCSC leer. FL101 Value `LFCN-xxx`, MOUSER leer, LCSC leer.
- [ ] Variante `2m` (Beschreibung z. B. „2m-Band, SA818V“): U101 Value `SA818V`, LCSC `C3001504`. FL101 Value `LFCN-180`, MOUSER `139-LFCN-180`.
- [ ] Variante `70cm`: U101 Value `SA818U`, LCSC = UHF-Teilenummer (von Peter festgelegt). FL101 Value `LFCN-490`, MOUSER `139-LFCN-490`. Datasheet-Feld von FL101 bei Bedarf pro Variante.
- [ ] ERC: gleiche Meldungen wie auf `main`.

### Task 1: Spike — KiBot und native KiCad-10-Varianten

**Files:**
- Create: `docs/superpowers/specs/2026-12-10-variants-spike.md` (Ergebnisprotokoll; Wegwerf-Code bleibt außerhalb des Repos)

**Interfaces:**
- Produces: Entscheidung für Task 3. Pro Output-Typ wird festgehalten, wie er pro Variante erzeugt wird: KiBot-Variante vom Typ `kicad`, oder `kicad-cli … --variant`. Dazu die KiBot-YAML-Snippets, die funktioniert haben, und wie die Dateinamen `<P>-<variant>-<suffix>` erreicht werden (`%v` o. ä.).

- [ ] **Step 1:** Im CI-Image (`docker run … kicad10_auto_full:1.9.1-2_k10.0.5_d13.2_b4.2.4LTS`) `production.kibot.yaml` um eine KiBot-Variante vom KiCad-Typ ergänzen. Gegen DeviceTester `origin/main` (Variante `Slot`) und FMTransceiver `feat/variants-2m-70cm` (Varianten `2m`, `70cm`) laufen lassen.
- [ ] **Step 2:** Pro Output prüfen und protokollieren. Ergebnis ist eine Tabelle Output × {DNP korrekt, Field-Override korrekt}:
  - `bom.csv`: Slot ohne J201–J203, C201, R201–R203, D201. 70cm-Zeile U101 = `SA818U` mit der LCSC-Nummer aus Task 0.
  - `ibom.html`, `schematic.pdf`, `3D.step`, Renders: DNP-Teile fehlen bzw. sind markiert.
  - JLCPCB `_bom_jlc.csv` / `_cpl_jlc.csv`, Stencil-SVG.
- [ ] **Step 3:** Für jeden Output, den KiBot nicht korrekt kann, den `kicad-cli`-Fallback verifizieren und das Kommando ins Protokoll schreiben.
- [ ] **Step 4:** Entscheidung ins Protokoll schreiben. Wenn ein Output weder mit KiBot noch mit kicad-cli variantenkorrekt erzeugbar ist: STOPP und beim Koordinator/User melden, nicht weiterbauen (Spec: keine Output-Art bleibt nur auf der Basis).

### Task 2: `scripts/variants.py` — Liste parsen und validieren

**Files:**
- Create: `scripts/variants.py`
- Test: `scripts/tests/test_variants.py`

**Interfaces:**
- Produces:
  - `class VariantError(ValueError)`
  - `load_project_variants(kicad_pro: Path) -> list[str]` liest `schematic.variants[].name`. Fehlt der Key, wird `[]` zurückgegeben.
  - `parse_variants(raw: str, available: list[str]) -> list[str]` liefert die Reihenfolge wie angegeben, `[]` bei leer oder nur Whitespace.
  - `file_stem(project: str, variant: str) -> str` liefert `"<P>"` für `default`, sonst `"<P>-<variant>"`.
  - CLI `python3 scripts/variants.py --project <P>.kicad_pro --variants "<raw>"` gibt eine Variante pro Zeile auf stdout aus, bei `VariantError` Exit 1 mit der Meldung auf stderr.

- [ ] **Step 1: Failing tests**

```python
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
```

- [ ] **Step 2:** `cd scripts && python -m pytest tests/test_variants.py -v` → FAIL (ImportError).
- [ ] **Step 3:** Implementieren. Die Prüfreihenfolge pro Name: Whitespace/`/` → `^v[0-9]` → Duplikat → existiert (außer `default`).
- [ ] **Step 4:** Tests laufen lassen → PASS. Ganze Suite `python -m pytest tests -q` → grün.
- [ ] **Step 5:** Commit `feat(variants): parse and validate variants input`.

### Task 3: Composite-Action `export-production` + Workflows

**Files:**
- Create: `.github/actions/export-production/action.yml`
- Modify: `.github/workflows/create-release-docs.yaml` (Steps „KiBot production export“ bis „Generate stencil PNG“, Copy/Liquid-Steps, `bom_export`-Step; `on.workflow_call.inputs`)
- Modify: `.github/workflows/create-debug-docs.yaml` (gleiche Export-Steps; `on.workflow_call.inputs`)
- Modify: `kibot/production.kibot.yaml` nur soweit Task 1 es verlangt.

**Interfaces:**
- Consumes: `scripts/variants.py` CLI (Task 2), Spike-Entscheidung (Task 1).
- Produces:
  - Workflow-Input in beiden reusable Workflows: `variants: {type: string, required: false, default: ""}`.
  - Composite-Action-Inputs `project` (string) und `variants` (string, raw). Output `variants`: validierte Liste, newline-separiert, leer = flach.
  - Layout danach: ohne Varianten exakt das heutige `output/`. Mit Varianten `output/<variant>/<file_stem>-<suffix>` inklusive `stencil_top.png` und `JLCPCB/`.

- [ ] **Step 1:** Action schreiben. Zuerst `variants.py` aufrufen, Abbruch bei Exit 1 vor jedem Docker-Lauf. Danach: leer → heutiger KiBot-Aufruf unverändert + Stencil-PNG. Sonst pro Variante Export nach Task-1-Mechanik nach `output/<variant>/` + Stencil-PNG pro Variante. Die Variantenschleife läuft in einem Docker-Lauf, wenn KiBot `--variant` mehrfach kann (laut Spike), sonst ein Lauf pro Variante.
- [ ] **Step 2:** Beide Workflows auf die Action umstellen. In `create-release-docs` die Steps „Copy consumer-authored content“ und „Resolve Liquid placeholders“ unverändert lassen: Sie wirken nur auf Top-Level-`output/*.md`. Der Deploy-Step bleibt unverändert (`folder: output`, `clean-exclude: v[0-9]*`).
- [ ] **Step 3: Verifikation „ohne Opt-in unverändert“.** Lokal mit `act` oder mit den identischen `docker run`-Kommandos für HW-Module-BusBoard einmal alter Pfad, einmal neue Action ohne `variants`. `diff <(cd old && find . -type f | sort) <(cd new && find . -type f | sort)` → leer. `cmp old/BusBoard-bom.csv new/BusBoard-bom.csv` → identisch.
- [ ] **Step 4: Verifikation mit Varianten.** Gleiches Verfahren für DeviceTester (`default,Slot`) und FMTransceiver-Branch aus Task 0 (`2m,70cm`). Die Dateiliste pro Variante muss den Suffixen aus Global Constraints entsprechen. Mit `variants: "70m"` muss der Lauf vor Docker mit Exit 1 abbrechen.
- [ ] **Step 5:** Commit `feat(ci): export production outputs per design variant`.

### Task 4: `split_variant_boms` — Schnittmenge/Differenz

**Files:**
- Create: `scripts/inventree_sync/variants_bom.py`
- Test: `scripts/tests/test_variants_bom.py`

**Interfaces:**
- Consumes: `BomEntry` aus `scripts/bom_export.py` (Felder `reference`, `qty`, `kicad_value`, `kicad_footprint`, `lcsc`, `mouser`) und `load_bom(csv_path) -> list[BomEntry]`.
- Produces:
  - `bom_key(e: BomEntry) -> tuple` = `(e.reference, e.kicad_value, e.kicad_footprint, tuple(e.lcsc), tuple(e.mouser), e.qty)`
  - `split_variant_boms(boms: dict[str, list[BomEntry]]) -> tuple[list[BomEntry], dict[str, list[BomEntry]]]`: `common` in der Reihenfolge der ersten Variante, `diffs[v]` in der Reihenfolge von Variante `v`. Bei leerem Dict → `ValueError`.

- [ ] **Step 1: Failing tests** (Fixture `E(ref, value, qty=1, lcsc=(), mouser=())` baut ein BomEntry)

```python
def test_fm_split():
    common = [E("C1", "100n"), E("R1", "10k")]
    boms = {"2m":  common + [E("U101", "SA818V", lcsc=("C3001504",)), E("FL101", "LFCN-180", mouser=("139-LFCN-180",))],
            "70cm": common + [E("U101", "SA818U", lcsc=("CX",)),      E("FL101", "LFCN-490", mouser=("139-LFCN-490",))]}
    c, d = split_variant_boms(boms)
    assert [e.reference for e in c] == ["C1", "R1"]
    assert [e.kicad_value for e in d["2m"]] == ["SA818V", "LFCN-180"]

def test_slot_dnp_split():
    base = [E("C1", "100n")]; extra = [E("J201", "USB-C"), E("D201", "LED")]
    c, d = split_variant_boms({"default": base + extra, "Slot": base})
    assert [e.reference for e in c] == ["C1"]
    assert [e.reference for e in d["default"]] == ["J201", "D201"]
    assert d["Slot"] == []

def test_qty_difference_goes_to_variants():
    c, d = split_variant_boms({"a": [E("C1,C2", "100n", qty=2)], "b": [E("C1", "100n", qty=1)]})
    assert c == [] and len(d["a"]) == 1 and len(d["b"]) == 1

def test_regrouping_reconstructs_each_variant():   # Review Focus 1
    boms = {"a": [E("C1,C2", "100n", qty=2)], "b": [E("C1", "100n"), E("C2", "1u")]}
    c, d = split_variant_boms(boms)
    for v, entries in boms.items():
        assert sorted(map(bom_key, c + d[v])) == sorted(map(bom_key, entries))

def test_single_variant_everything_common():
    c, d = split_variant_boms({"only": [E("R1", "1k")]})
    assert len(c) == 1 and d == {"only": []}
```

- [ ] **Step 2:** `python -m pytest tests/test_variants_bom.py -v` → FAIL.
- [ ] **Step 3:** Implementieren. Schnittmenge über `bom_key`. Gleiche Keys innerhalb einer Variante werden als Multiset behandelt (`collections.Counter`).
- [ ] **Step 4:** Tests → PASS.
- [ ] **Step 5:** Commit `feat(inventree-sync): split variant BOMs into common and per-variant lines`.

### Task 5: `bom_export.py` — Varianten-Modus (Template/Variant/Inherited)

**Files:**
- Modify: `scripts/bom_export.py` (`populate_bom`, `create_assembly_part` daneben neue Funktionen, `parse_args`, `main` inkl. Dry-Run-Zweig)
- Modify: `.github/workflows/create-release-docs.yaml` (Step „Generate parts on InvenTree server“)
- Test: `scripts/tests/test_bom_export_variants.py` (Mocks im Stil von `test_bom_export_fab_supplier.py`)

**Interfaces:**
- Consumes: `split_variant_boms`, `bom_key` (Task 4); `file_stem` (Task 2); Output-Layout (Task 3).
- Produces:
  - `class VariantSyncError(RuntimeError)`
  - `create_template_part(api, category, name: str, version: str, image: str | None) -> Part` legt `<name> Module` an. Existiert der Teil schon mit `is_template=False`, wird `VariantSyncError` geworfen.
  - `variant_part_name(name: str, variant: str) -> str`: `"<name> Module (default)"` bzw. `"<name> <variant> Module"`.
  - `create_variant_part(api, category, template: Part, name: str, variant: str, version: str, image: str | None) -> Part`. Existiert der Teil mit `variant_of != template.pk`, wird `VariantSyncError` geworfen.
  - `populate_bom(api, assembly, pcb: Part | None, entries, planned_builds=0, *, inherited: bool = False) -> None`. Bei `pcb=None` gibt es keine PCB-Zeile. `inherited` wird an jedes `BomItem.create` durchgereicht. Bestehende Aufrufer bleiben unverändert.
  - CLI: `--variants "<raw>"` (optional) zusammen mit `--output_dir`. Mit `--variants` sind `--csv_file`, `--pcb_image`, `--assembly_image` und `--stencil_image` nicht nötig, sie werden aus `<output_dir>/<variant>/<file_stem>-…` abgeleitet. Ohne `--variants` bleibt der heutige Pfad unverändert (`--csv_file` usw. weiterhin Pflicht).

- [ ] **Step 1: Failing tests**
  - `test_template_and_variants_created`: `--variants 2m,70cm` legt genau 1× `FMTransceiver PCB`, 1× `FMTransceiver Module` mit `is_template=True`, sowie `FMTransceiver 2m Module` und `FMTransceiver 70cm Module` mit `variant_of=<template.pk>` an. Das Template bekommt BomItems = PCB + common, alle mit `inherited=True`. Die Varianten bekommen nur die Differenz, alle mit `inherited=False` und ohne PCB-Zeile.
  - `test_default_variant_name`: `variant_part_name("DeviceTester","default") == "DeviceTester Module (default)"`.
  - `test_rerun_is_idempotent` (Review Focus 2): zweiter `main()`-Lauf mit gleichen Mocks führt zu 0 neuen `Part.create`- und 0 neuen `BomItem.create`-Aufrufen.
  - `test_existing_non_template_module_fails` (Review Focus 3): Ein vorhandener `FMTransceiver Module` rev X mit `is_template=False` führt zu `VariantSyncError`, und es gibt kein `Part.create` für Varianten.
  - `test_stencil_shared_when_paste_identical` / `test_stencil_per_variant_when_paste_differs`: Sind die `stencil_top.svg` aller Varianten byte-gleich, gibt es einen `<P> SMT Stencil`, sonst `<P> <variant> SMT Stencil` bzw. `<P> SMT Stencil (default)`.
  - `test_no_variants_path_unchanged`: ohne `--variants` dieselben `Part.create`/`BomItem.create`-Aufrufe wie vor der Änderung (bestehende Tests müssen grün bleiben).
  - `test_dry_run_variants`: `--dry-run --variants 2m,70cm` zeichnet CREATE für Template und beide Varianten auf, ohne `create`-Aufrufe.
- [ ] **Step 2:** `python -m pytest tests/test_bom_export_variants.py -v` → FAIL.
- [ ] **Step 3:** Implementieren:
  - PCB-Bild: `3D_top-without.png` der ersten Variante.
  - Bild jeder Variante: ihr `3D_top-with.png`.
  - PCB-Attachments (`*.step`, Top/Bottom-Renders) aus dem Ordner der ersten Variante.
  - Assembly-Attachments (Schaltplan, BOM, iBOM) aus dem Ordner der jeweiligen Variante an den Varianten-Teil.
  - Cost-Report pro Varianten-Teil mit seiner vollen Varianten-BOM.
  - `_update_min_stock` mit der vollen BOM jeder Variante (max gewinnt, wie heute).
  - `ensure_parts_exist` und `match_supplier_parts` einmal über die Vereinigung aller Varianten-Entries.
- [ ] **Step 4:** Workflow-Step: Ist `steps.<export>.outputs.variants` nicht leer, wird `bom_export.py --variants "<liste>" --output_dir output/ --name … --version …` aufgerufen, sonst der heutige Aufruf unverändert.
- [ ] **Step 5:** `python -m pytest tests -q` → alles grün.
- [ ] **Step 6:** Commit `feat(inventree-sync): template + variant parts with inherited BOM`.

### Task 6: Major-Archiv mit Variantenordnern

**Files:**
- Modify (nur falls ein Test fehlschlägt): `scripts/archive_previous_major.py`
- Test: `scripts/tests/test_archive_previous_major.py`

**Interfaces:**
- Consumes: `snapshot_consumer_dir(src: Path, dst: Path)`, `rewrite_archived_markdown(archive_dir: Path) -> int` (bestehend).

- [ ] **Step 1: Tests** (Review Focus 4)
  - `test_snapshot_includes_variant_dirs`: `src` mit `index.md`, `2m/a.pdf`, `70cm/b.pdf`, `v1/old.pdf`. Nach dem Snapshot nach `src/v2`: `v2/2m/a.pdf` und `v2/70cm/b.pdf` existieren, `v2/v1` existiert nicht.
  - `test_rewrite_marks_nested_markdown`: `.md` mit Front-Matter in `v2/2m/` wird ebenfalls mit `nav_exclude` markiert.
- [ ] **Step 2:** Laufen lassen. Bei PASS ist keine Codeänderung nötig. Bei FAIL minimal fixen.
- [ ] **Step 3:** Commit `test(archive): cover per-variant subfolders`.

**Danach:** HW-Module-CI-PR öffnen (Spec + Plan + Tasks 1–6), CI grün, Review-Loop bis 0, Merge durch den User. Erst danach folgen Tasks 7–9.

### Task 7: HW-Module-FMTransceiver umstellen

**Files:**
- Modify: `.github/workflows/create-release-docs.yaml`, `.github/workflows/create-debug-docs.yaml` (`with: variants: "2m,70cm"`)
- Modify: `doc/index.md` (Render-Header + Downloads)
- Uses: Schaltplan-/Projekt-Änderungen aus Task 0 (Branch `feat/variants-2m-70cm`)

- [ ] **Step 1:** Wrapper ergänzen.
- [ ] **Step 2:** `doc/index.md`:
  - Header-Tabelle mit 2m- und 70cm-Renders nebeneinander: `2m/{{ site.data.project.name }}-2m-3D_top.png` und `70cm/…-70cm-3D_top.png`.
  - Downloads als Block pro Variante: Schaltplan, BOM, iBOM, **STEP**, JLCPCB-Zip/BOM/CPL, alle mit Variantenpfad.
  - In der Beschreibung genannt: 2m = SA818V + LFCN-180, 70cm = SA818U + LFCN-490.
- [ ] **Step 3:** `create-debug-docs` per `workflow_dispatch` auf dem Branch laufen lassen. Auf der Consumer-`gh-pages`-Vorschau müssen alle Links erreichbar sein, geprüft mit `curl -sfI` pro Link aus `index.md`.
- [ ] **Step 4:** Commit + PR. Im PR-Text vermerken, dass die nächste Release ein Major-Bump wird, weil sich `*.kicad_pcb` geändert hat.

### Task 8: HW-Module-DeviceTester umstellen

**Files:**
- Modify: beide Wrapper-Workflows (`with: variants: "default,Slot"`), `doc/index.md`

- [ ] **Step 1:** Wrapper ergänzen.
- [ ] **Step 2:** `doc/index.md`: Header-Renders aus `default/`. Downloads als Block „Standard“ (`default/…`) und „Slot“ (`Slot/{{ site.data.project.name }}-Slot-…`), jeweils inklusive STEP.
- [ ] **Step 3:** Verifikation wie Task 7 Step 3.
- [ ] **Step 4:** Commit + PR.

### Task 9: STEP-Link in Template und Modulen ohne Varianten

**Files:**
- Modify: `doc/index.md` in HW-Module-Template, HW-Module-BusBoard, HW-Module-PowerBoard, HW-Module-CM4Carrier, HW-DebugBoard

- [ ] **Step 1:** In die Download-Liste nach der iBOM-Zeile `- [STEP (3D)]({{ site.data.project.name }}-3D.step)` einfügen (Datei existiert heute schon flach).
- [ ] **Step 2:** Pro Repo prüfen, dass `https://oe5xrx.org/docs/remote-station/hardware/<repo>/<P>-3D.step` erreichbar ist (`curl -sfI`).
- [ ] **Step 3:** Ein Commit + PR pro Repo, `docs: link STEP model`.
