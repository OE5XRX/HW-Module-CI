# Design-Varianten durchgängig: KiCad → CI → Website → InvenTree

Status: freigegeben 2026-12-10.

## Warum

Das FM-Transceiver-Modul soll als **2m** und als **70cm**-Version gebaut werden. Die Platine ist identisch, nur zwei Bauteile unterscheiden sich:

| Ref | 2m | 70cm |
|---|---|---|
| U101 | SA818V | SA818U |
| FL101 | LFCN-180 | LFCN-490 |

Heute ist das „gelöst“, indem FL101 den Value `LFCN-180/490` und `MOUSER = "139-LFCN-180,139-LFCN-490"` trägt. `bom_export.py` splittet am Komma, und in InvenTree landen beide Filter auf **einer** BOM-Zeile. U101 ist fest SA818V. Eine baubare 70cm-BOM gibt es nicht.

KiCad 10 hat native Design-Varianten. Der DeviceTester nutzt das schon (HW-Module-DeviceTester#6: Variante `Slot` setzt Stecker auf DNP, damit der STEP ins Stationsgehäuse passt). Die CI läuft seit HW-Module-CI#40 auf KiCad 10 (`kicad10_auto_full:1.9.1-2_k10.0.5`). Bisher kennen aber weder die KiBot-Outputs noch die Website noch der InvenTree-Sync Varianten. Es wird immer nur die Basis exportiert.

## Ziele

- Varianten werden in KiCad gepflegt (Feld-Overrides/DNP pro Variante) und von der CI **pro Variante vollständig** exportiert: Schaltplan-PDF, BOM (CSV/HTML), iBOM, STEP, 3D-Renders, Stencil, JLCPCB-Paket (Gerber/BOM/CPL).
- Website: ein Unterordner pro Variante, verlinkt von der einen Modul-Doku-Seite.
- InvenTree: eine Template-Baugruppe pro Modul, darunter je Variante eine Variant-Baugruppe mit eigener BOM.
- FM-Transceiver: neutrale Basis + Varianten `2m` und `70cm`.
- DeviceTester: Basis **und** `Slot` werden publiziert.
- STEP-Download wird in der Modul-Doku verlinkt (Datei wird schon erzeugt, aber nirgends verlinkt).

## Nicht-Ziele

- Keine automatische Erkennung, welche Varianten gebaut werden (siehe Ansätze).
- Keine Kupfer-/Layout-Unterschiede pro Variante (kann KiCad ohnehin nicht).
- Kein eigener Jekyll-Nav-Eintrag pro Variante (verworfen, Option B).

## Anti-Ziele (wäre ein Fehlschlag, auch wenn es technisch läuft)

- **Module ohne Varianten-Opt-in ändern ihr Verhalten**: andere Dateinamen, Pfade, InvenTree-Teilnamen oder kaputte Links in BusBoard, PowerBoard, CM4Carrier, DebugBoard oder Template. Ohne Opt-in muss alles **bytegleich wie heute** laufen.
- Der DeviceTester verliert seine reale (Basis-)BOM, oder Basis und Slot werden vermischt (beide sind eigenständige, real gebaute Varianten).
- Die FM-Basis (neutral, ohne Bestellnummern) taucht als baubare BOM oder als InvenTree-Baugruppe auf.
- Eine der beiden FM-Varianten wird zum impliziten Default.

## Ansätze (betrachtet)

**Welche Varianten werden gebaut?**
1. *Explizite Liste pro Modul im Wrapper-Workflow* — **gewählt.** Eine Zeile, sichtbar, Default leer = Verhalten wie heute.
2. *Automatisch alle Varianten aus dem Schaltplan.* Verworfen: Ob die Basis echt (DeviceTester) oder nur eine Vorlage (FM) ist, lässt sich nicht erkennen. Das bräuchte eine unsichtbare Namenskonvention.

**Was wird pro Variante erzeugt?**
1. *Nur BOM-Artefakte pro Variante, der Rest gemeinsam.* Verworfen: Varianten können DNP setzen, dann ändern sich STEP, Renders, Paste/Stencil und Schaltplan-Werte (genau der Slot-Fall).
2. *Alles pro Variante* — **gewählt.** Doppelte Kupfer-Gerber stören nicht.

**Website:** A) eine Seite mit Download-Block pro Variante — **gewählt**. B) eigene Nav-Unterseiten pro Variante — verworfen (mehr Jekyll-Aufwand, Doku zersplittert).

**InvenTree:** 1) zwei eigenständige Baugruppen. 2) Template + Variant-Parts — **gewählt** (Gesamtbestand am Template, Spiegel der neutralen Basis). Innerhalb von 2 wird die BOM aufgeteilt: gemeinsame Teile geerbt am Template, Rest an der Variante. Die Alternative „volle BOM pro Variante, Template leer“ wurde zugunsten der Vererbung verworfen.

## Design

### 1. Konfiguration (Consumer-Repo)

Die Wrapper-Workflows `create-release-docs.yaml` und `create-debug-docs.yaml` im Consumer-Repo bekommen einen optionalen Input:

```yaml
jobs:
  build:
    uses: OE5XRX/HW-Module-CI/.github/workflows/create-release-docs.yaml@main
    secrets: inherit
    with:
      variants: "2m,70cm"          # FMTransceiver
      # variants: "default,Slot"   # DeviceTester
```

- Leer oder nicht gesetzt: Verhalten exakt wie heute (nur Basis, flache Ausgabe).
- `default` ist der reservierte Name für die Basis. Er wird nur gebaut, wenn er in der Liste steht.
- Jeder andere Name muss als Variante im Projekt existieren, sonst schlägt die CI hart fehl (Tippfehler sollen nicht still eine leere Variante erzeugen).
- Der Input wird in beiden reusable Workflows deklariert (`on.workflow_call.inputs.variants`).

### 2. Export (HW-Module-CI)

Pro Eintrag der Liste läuft der Production-Export mit aktiver Variante nach `output/<variant>/`. Alle bisherigen Outputs entstehen pro Variante (BOM CSV/HTML, iBOM, Schaltplan-PDF, STEP, 3D-Renders, Stencil-SVG/-PNG, JLCPCB-Paket inkl. `_bom_jlc.csv`/`_cpl_jlc.csv`).

**Mechanik:** Bevorzugt nativ über KiBot. KiBot 1.9.0 hat „Experimental KiCad variants“ eingeführt (Variantentyp für native KiCad-10-Varianten), 1.9.1 hat es erweitert (`pre_transform`-Filter, `VARIANT`-Textvariable, `remove_3D_models_for_dnp`). Das CI-Image `kicad10_auto_full:1.9.1-2_k10.0.5` enthält 1.9.1, das ist die neueste stabile KiBot-Version (Stand 2026-12-10). Neuer gibt es nur `dev_1.9.2-*`-Images, die nicht verwendet werden. KiBot erlaubt mehrere Varianten in einem Lauf (`--variant`). Weil die Unterstützung als *experimentell* markiert ist, prüft ein Spike zuerst an DeviceTester (`Slot`) und an einem FM-Testprojekt, ob **jeder** Output (BOM, iBOM, Schaltplan-PDF, STEP, Renders, Stencil, JLCPCB-BOM/CPL) die Variante korrekt umsetzt (DNP und Feld-Overrides). Fallback für einzelne Outputs: `kicad-cli … --variant <name>`, für `pcb export step` beim DeviceTester belegt.

Dateinamen innerhalb eines Variantenordners: `<Project>-<variant>-<suffix>`, z. B. `2m/FMTransceiver-2m-bom.html`. Für `default` ohne Infix: `default/DeviceTester-bom.html`. *(Builder-Call, siehe unten.)*

`kibot-check` (ERC/DRC) bleibt unverändert auf der Basis.

### 3. Website (OE5XRX.github.io)

```
docs/remote-station/hardware/<repo>/
  index.md            ← Consumer-Doku, Liquid-Placeholders aufgelöst wie heute
  <variant>/…         ← alle Artefakte der Variante
  v<N>/               ← Major-Archiv, wie heute
```

- Nur Consumer-Dateien aus `doc/` liegen oben, generierte Artefakte nur in Variantenordnern.
- `archive_previous_major.py` muss die Variantenordner mit ins `v<N>`-Archiv nehmen und dort weiterhin nur `v*` ausnehmen. Das ist zu prüfen und mit Tests abzusichern.
- `clean: true` + `clean-exclude: v[0-9]*` bleibt. Variantennamen dürfen nicht mit `v<Ziffer>` beginnen (CI validiert das).
- Der Consumer verlinkt in `doc/index.md` mit Variantenpfad, z. B. `[BOM](2m/{{ site.data.project.name }}-2m-bom.html)`.
- Debug-Docs (Consumer-`gh-pages` via `create-debug-docs`) bekommen dieselbe Struktur.
- **Header-Renders** (Top/Bottom-Tabelle am Seitenanfang): Welche Variante gezeigt wird, entscheidet der Consumer allein über die Links in `doc/index.md`. Es gibt keine eigene CI-Option, weil alle Varianten-Renders ohnehin erzeugt werden. FM zeigt 2m und 70cm nebeneinander (keine implizite Default-Variante), DeviceTester zeigt `default` (User-Entscheidung 2026-12-10).

### 4. InvenTree (`bom_export.py`)

Ohne Varianten: unverändert (`<P> PCB`, `<P> Module`, Stencil).

Mit Varianten, pro Release-Version (wie heute: InvenTree-Feld `revision` = Release-Version, die Variante hängt über `variant_of` am Template **derselben** Revision; kein revisionsübergreifendes Template, User-Entscheidung 2026-12-10). **Jede** Variante der `variants`-Liste bekommt eine InvenTree-Baugruppe, auch DeviceTester `Slot`, die real gebaut wird (User-Entscheidung 2026-12-10). Es gibt also nur eine Liste.
- **`<P> PCB`**: genau einer, geteilt. Kupfer ist pro Variante identisch.
- **`<P> Module`**: Template-Part (`is_template=True`, `assembly=True`). Seine BOM ist die **Schnittmenge** aller Varianten-BOMs: jede Zeile (gleiches Teil, gleiche Menge), die in **allen** Varianten vorkommt, inklusive des gemeinsamen PCB. Alle diese Zeilen werden mit `inherited=True` angelegt. Das Template wird nie gebaut (User-Entscheidung 2026-12-10).
  - Hintergrund: InvenTree-BOM-Vererbung (`BomItem.inherited`) fließt nur nach unten und addiert nur. Eine Variante kann eine geerbte Zeile nicht entfernen. Deshalb kommt nicht die KiCad-Basis ans Template, sondern die aus den Varianten berechnete Schnittmenge. So muss nie etwas entfernt werden (DeviceTester `Slot` lässt Teile weg).
  - Teile, die in den Varianten mit unterschiedlicher Menge vorkommen, gehören nicht zur Schnittmenge und kommen bei den Varianten mit ihrer jeweiligen Menge.
  - Verglichen wird **pro Bauteil (Referenz)**, nicht pro KiBot-Zeile (Nachtrag 2026-12-12, nach dem ersten echten DeviceTester-Lauf: Template 4 / `default` 7 / `Slot` 5 Zeilen). KiBot fasst gleiche Teile in eine Zeile („C101 C201 C301“). Fehlt C201 in `Slot`, sind C101 und C301 trotzdem gemeinsam. Jede Zeile wird in Einheiten (Referenz, Value, Footprint, SKUs, Menge pro Referenz) zerlegt, die Schnittmenge darauf gebildet und danach wieder nach Ursprungszeile gruppiert: Template „C101 C301“ (qty 2), `default` „C201“ (qty 1). Zeilen ohne Referenz oder mit nicht teilbarer Menge werden als Ganzes verglichen. Eine schon grob aufgeteilte Revision zieht beim nächsten Sync per Reconcile auf die feine Aufteilung um.
- **`<P> <variant> Module`**: je Variante ein Part mit `variant_of=<Template>`, `assembly`, `trackable` und eigenem 3D-Bild. Seine eigene BOM enthält nur die **Differenz**: Zeilen aus `output/<variant>/<P>-<variant>-bom.csv`, die nicht im Template stehen. Geerbte und eigene Zeilen ergeben zusammen genau die Varianten-BOM. Das wird getestet. Beispiel FM: Template = alles außer U101/FL101, `2m` = SA818V + LFCN-180. Beispiel DeviceTester: `default` = J201–J203, C201, R201–R203, D201, `Slot` = leer.
- **Stencil**: genau einer pro Revision, `<P> SMT Stencil`, verknüpft mit dem PCB (Änderung 2026-12-12, vorher einer pro Variante bei unterschiedlicher Paste). Der Export plottet die KiCad-Basis zusätzlich ohne Variante und kopiert deren Paste-Lage (Stencil-SVG/-PNG, Paste-Gerber im JLCPCB-Paket) in jeden Variantenordner (`scripts/shared_stencil.py`). Die Basis muss jede Variante abdecken (jede Paste-Öffnung einer Variante steht in der Basis), sonst bricht der Export ab. Ältere Per-Varianten-Stencils werden nur per WARNING gemeldet, nie gelöscht.
- Für `default` (DeviceTester): Variant-Name `<P> Module (default)` o. ä. *(Builder-Call, Namensform in der Umsetzung festlegen.)*
- Idempotent wie der Rest des Syncs: Re-Run legt nichts doppelt an. Ein bestehender Nicht-Template-`<P> Module` derselben Revision wird nicht still umgebaut, sondern als Fehler gemeldet.

### 5. FMTransceiver (Consumer-Änderung)

- Basis neutral: U101 Value `SA818`, FL101 Value `LFCN-xxx`, beide ohne LCSC/MOUSER.
- Variante `2m`: U101 `SA818V` + LCSC `C3001504`. FL101 `LFCN-180` + MOUSER `139-LFCN-180`.
- Variante `70cm`: U101 `SA818U` + LCSC (Nummer heraussuchen, vom User bestätigen lassen). FL101 `LFCN-490` + MOUSER `139-LFCN-490`.
- Dateien im KiCad-10-Format speichern. Wie beim DeviceTester ändert sich `*.kicad_pcb`, die nächste Release ist ein **Major**-Bump.
- Wrapper `variants: "2m,70cm"`. `doc/index.md` mit Download-Block pro Variante inkl. STEP.

### 6. DeviceTester (Consumer-Änderung)

- Wrapper `variants: "default,Slot"`. `doc/index.md`-Links auf `default/…` und `Slot/…` umstellen.

### 7. STEP-Link für alle

- `HW-Module-Template/doc/index.md`: STEP-Link in die Download-Liste.
- Die übrigen Module (ohne Varianten) bekommen den STEP-Link in ihrer `doc/index.md`.

## Reihenfolge / Rollout

1. Spike: KiBot-Variantenexport (native KiCad-10-Varianten, experimentell seit 1.9.0) im CI-Image für alle Outputs prüfen.
2. HW-Module-CI: Input, Export pro Variante, Website-Deploy, Archiv, `bom_export.py`. Mit Tests; ohne Opt-in bytegleiche Ausgabe gegen ein Nicht-Varianten-Modul verifizieren.
3. FMTransceiver: Varianten anlegen, Wrapper, Doku.
4. DeviceTester: Wrapper, Doku.
5. Template + restliche Module: STEP-Link.

Jeder Repo-Schritt ist ein eigener PR. CI zuerst, weil die Consumer `@main` ziehen.

## Getroffene Calls (nicht vom User entschieden, zur Gegenprüfung)

- Varianten leben im Consumer **nur** als native KiCad-10-Varianten, ohne KiBot-Variantenfelder. Unterstützt KiBot nicht alle Outputs nativ, löst das die CI, notfalls durch pro Variante vorbereitete Schaltplan-/PCB-Kopien. Alle Outputs müssen pro Variante korrekt sein, keine Output-Art bleibt nur auf der Basis.
- Das geteilte PCB-Part bekommt das „without“-Render der ersten gelisteten Variante.

## Dem Builder überlassen

- Exportmechanik (KiBot nativ vs. kicad-cli) nach Spike.
- Genaue Dateinamens-Infixe und Name des Default-Variant-Parts in InvenTree.
- Validierungsdetails der `variants`-Liste.
