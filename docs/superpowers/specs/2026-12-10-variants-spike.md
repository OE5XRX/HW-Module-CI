# Spike: KiBot 1.9.1 und native KiCad-10-Varianten

Datum: 2026-12-10. Plan-Task 1 zu `2026-12-10-design-variants-design.md`.

## Setup

- Image `ghcr.io/inti-cmnb/kicad10_auto_full:1.9.1-2_k10.0.5_d13.2_b4.2.4LTS` (KiBot 1.9.1, KiCad 10.0.5).
- `kibot/production.kibot.yaml` unverändert (Stand `main`).
- Testdaten:
  - `OE5XRX/HW-Module-DeviceTester@main`: Variante `Slot` (DNP auf J201–J203, C201, R201–R203, D201).
  - `OE5XRX/HW-Module-FMTransceiver@feat/variants-2m-70cm`: Varianten `2m`, `70cm`. Feld-Overrides für U101 und FL101 (Value, LCSC, MOUSER, Description, Datasheet).

## Befund 1: KiBot stürzt mit `--variant` ab

Jedes Modul hat das OSHW-Logo als reinen PCB-Footprint (`#SYM101`, ohne Schaltplan-Symbol). KiBot legt dafür in `kiplot.create_component_from_footprint()` eine Ersatz-Komponente an. Die hat zwei Lücken, die nur mit aktiver KiCad-Variante auffallen:

1. Kein Attribut `variants`. `Optionable.get_kicad_variant()` greift auf `c.variants` zu → `AttributeError` beim ersten PCB-Output (Gerber).
2. `parent_sheet = None`. Der Netlist-Export für die iBOM prüft nur `hasattr(c, 'parent_sheet')` → `AttributeError: 'NoneType' object has no attribute 'fname'`.

`-g include_components_from_pcb=false` hilft nicht, die PCB-Outputs holen den Footprint trotzdem. KiBot `dev` (Stand 2026-12-10) hat denselben Code, ein Fix upstream fehlt.

**Workaround:** `scripts/kibot_variant_run.py` startet KiBot im Container und ersetzt vorher `kiplot.create_component_from_footprint` durch eine Hülle, die an der Ersatz-Komponente `variants = {}` / `alt_variants = {}` setzt und `parent_sheet = None` entfernt. Das entspricht genau dem, was KiBot für PCB-only-Teile ohne Variante tut (keine Overrides, kein Sheetfile). Der Wrapper wird **nur im Variantenmodus** benutzt. Ohne `variants` läuft der heutige `kibot`-Aufruf unverändert.

## Befund 2: Dateinamen und Kollisionen

Mit `--variant 2m --variant 70cm` in einem Lauf hängt KiBot `file_id` (`_<variant>`) per `%v` an. Mehrere Outputs haben aber kein `%v` im Namen (`stencil_top`, JLCPCB-BOM/-CPL, Gerber) und überschreiben sich gegenseitig. Ein gemeinsamer Lauf scheidet damit aus.

**Lösung:** ein KiBot-Lauf pro Variante nach `output/<variant>/`. Für jede benannte Variante wird eine Kopie der Config erzeugt, an die ein `variants:`-Block angehängt wird:

```yaml
variants:
  - name: "2m"
    type: kicad
    file_id: ""
```

KiBot nimmt eine in der Config definierte `kicad`-Variante anstelle der aus dem Projekt importierten (`var_kicad.py`, `get_from_pro`: „Skip if already defined in the config file“). Mit leerem `file_id` heißen die Dateien exakt wie heute (`FMTransceiver-bom.csv`, `JLCPCB/FMTransceiver_bom_jlc.csv`, …). Danach wird pro Datei der führende Projektname `<P>` durch `file_stem(<P>, <variant>)` ersetzt: `2m/FMTransceiver-2m-bom.csv`, `2m/JLCPCB/FMTransceiver-2m_bom_jlc.csv`. `default` läuft ohne `--variant` und ohne Overlay, die Namen bleiben `<P>-…`.

Alle Varianten laufen in **einem** Container (Schleife), damit der 3D-Modell-Cache geteilt wird. Laufzeit FM: ca. 40 s pro Variante.

## Ergebnis pro Output

Mit Wrapper + Overlay, je ein Lauf `2m`, `70cm`, Basis (FM) und `default`, `Slot` (DeviceTester).

| Output | DNP (DeviceTester `Slot`) | Feld-Override (FM `2m`/`70cm`) | Mechanik |
|---|---|---|---|
| `bom.csv` | ✅ J201–J203, C201, R201–R203, D201 fehlen | ✅ U101 `SA818V`/`C3001504` bzw. `SA818U`/`C3001507`, FL101 `LFCN-180`/`139-LFCN-180` bzw. `LFCN-490`/`139-LFCN-490`; übrige Zeilen 2m ≡ 70cm | KiBot |
| `bom.html` | ✅ | ✅ (LCSC-/Mouser-Links mit Variantennummern) | KiBot |
| `ibom.html` | ✅ DNP-Teile aus der BOM entfernt (`skipped`) | ✅ U101/FL101 mit Variantenwerten, obwohl die PCB-Footprints Basis-Values tragen | KiBot (+ Wrapper, Befund 1.2) |
| `schematic.pdf` | ✅ Seite 2 mit DNP-Markierung, übrige Seiten identisch | ✅ `SA818V`/`SA818U`, `LFCN-180`/`LFCN-490` | KiBot |
| `3D.step` | ✅ 20 statt 30 Bauteil-Instanzen | n/a (kein Modellwechsel) | KiBot |
| Renders `3D_top`, `3D_bottom`, `-with`, `-without` | ✅ Steckverbinder/Pin-Header fehlen in `Slot` (Sichtprüfung) | n/a | KiBot |
| `stencil_top.svg` | ✅ Paste der DNP-Teile entfernt (58 → 32 Elemente) | ✅ 2m ≡ 70cm bis auf Zeitstempel | KiBot |
| JLCPCB `_bom_jlc.csv` | ✅ DNP-Teile fehlen | ✅ `SA818V`/`C3001504` bzw. `SA818U`/`C3001507` | KiBot |
| JLCPCB `_cpl_jlc.csv` | ✅ DNP-Teile fehlen | ✅ Val `SA818V`/`LFCN-180` bzw. `SA818U`/`LFCN-490` | KiBot |
| JLCPCB Gerber/Drill/ZIP | identisch (Kupfer gleich) | identisch | KiBot |

Der `kicad-cli`-Fallback ist für keinen Output nötig.

## Entscheidung

- Export nativ mit KiBot, ein Lauf pro Variante, Wrapper `kibot_variant_run.py` + Config-Overlay mit `file_id: ""`, danach Präfix-Umbenennung `<P>` → `file_stem`.
- Ohne `variants`: heutiger Aufruf, kein Wrapper, kein Overlay.
- Stencil gemeinsam/pro Variante (Task 5): Vergleich der `stencil_top.svg` **nach Entfernen der Zeitstempel** (`<title>… date <ISO> </title>`). Ohne Normalisierung wären die SVGs nie byte-gleich. FM bekommt damit einen gemeinsamen Stencil, DeviceTester zwei.
- `3D_top-without.png` unterscheidet sich zwischen Varianten (Raytracing nicht deterministisch, bei DNP auch Silk/Paste). Für das gemeinsame PCB-Part wird wie im Spec das Bild der ersten Variante verwendet.
- Am Rand: Die BOM-Spalte „Part“ zeigt beim 70cm-U101 weiterhin den Bibliotheksnamen `SA818V`. Der InvenTree-Sync matcht über `LCSC`/`MOUSER` und benennt neue Teile nach `Value`. `Part` dient nur zur Erkennung passiver/generischer Symbole (`generate_part_name`), deshalb ohne Folgen.
