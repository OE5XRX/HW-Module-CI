# HW-Module-CI

Shared CI infrastructure for OE5XRX hardware module repositories.

This repo holds the reusable GitHub workflows, KiBot configs, Python scripts, and Jekyll assets that every hardware module repo (`HW-Module-FMTransceiver`, `HW-Module-BusBoard`, `HW-Module-CM4Carrier`, `HW-Module-DeviceTester`, `HW-Module-PowerBoard`, plus `HW-DebugBoard`) consumes via thin wrapper workflows.

The release model the Auto-Release workflow implements is documented at [oe5xrx.org/docs/remote-station/hardware/versioning/](https://oe5xrx.org/docs/remote-station/hardware/versioning/).

## Repository convention

Every consumer repo MUST have:

1. **Exactly one `.kicad_pro` file at the repo root.** The basename can be anything — `FMTransceiver.kicad_pro`, `PowerBoard.kicad_pro`, etc. The corresponding `<name>.kicad_sch` and `<name>.kicad_pcb` must live alongside.
2. **A `doc/index.md` file** with Jekyll front-matter (`title`, `nav_order`, `parent`) and the page body. KiBot output paths in the body MUST use the Jekyll variable `{{ site.data.project.name }}`, e.g.:

   ```markdown
   - [Schaltplan]({{ site.data.project.name }}-schematic.pdf)
   - [BOM]({{ site.data.project.name }}-bom.html)
   ```

That's it. No `scripts/`, no `Gemfile`, no `kibot.yaml`, no `doc/_config.yml` in the consumer repo — everything CI-related lives here.

## Files overwritten at CI time (do not customize locally)

The `setup` composite action copies the following files from this repo into each consumer's working tree at the start of every CI run, **overwriting anything the consumer ships under the same names without warning**:

- `doc/_config.yml`
- `doc/Gemfile`
- `doc/favicon.ico`
- `doc/Icon.png`

Additionally, `doc/_data/project.yml` is **generated at runtime** by CI (containing the auto-detected project name). Consumers should keep this path in their `.gitignore` and never commit it.

Consequence: do not maintain board-specific variants of these files in module repos. If you need to customize any of them (e.g., to add a Jekyll plugin), commit the change here in `HW-Module-CI` so every consumer picks it up via `@main`.

## Consumer-side workflow files

Each consumer repo carries four workflows. They are nearly identical across all repos — only the `on:` triggers differ if you need to customise.

### `.github/workflows/kibot-check.yaml`

```yaml
name: KiBot Check
on:
  workflow_dispatch:
  pull_request:
    branches: [main]
  push:
    branches: [main]
jobs:
  check:
    uses: OE5XRX/HW-Module-CI/.github/workflows/kibot-check.yaml@main
    secrets: inherit
```

### `.github/workflows/create-debug-docs.yaml`

```yaml
name: Create Debug Docs
on:
  workflow_dispatch:
  push:
    branches: [main]
permissions:
  contents: write
jobs:
  build:
    uses: OE5XRX/HW-Module-CI/.github/workflows/create-debug-docs.yaml@main
    secrets: inherit
```

### `.github/workflows/create-release-docs.yaml`

```yaml
name: Create Release Docs
on:
  workflow_dispatch:
  release:
    types: [published]
jobs:
  build:
    uses: OE5XRX/HW-Module-CI/.github/workflows/create-release-docs.yaml@main
    secrets: inherit
```

### Design variants (optional)

Modules with KiCad-10 design variants opt in with one input in **both** wrappers (`create-debug-docs.yaml` and `create-release-docs.yaml`):

```yaml
jobs:
  build:
    uses: OE5XRX/HW-Module-CI/.github/workflows/create-release-docs.yaml@main
    secrets: inherit
    with:
      variants: "2m,70cm"        # or "default,Slot"; "default" = KiCad base design
```

- Without `variants` everything stays flat and unchanged (`<P>-bom.csv`, …).
- With `variants` every listed variant is exported in full into `<variant>/`: `2m/<P>-2m-bom.csv`, `2m/JLCPCB/<P>-2m_bom_jlc.csv`, …; `default/<P>-bom.csv` for the base. Link them from `doc/index.md` with the variant path, e.g. `[BOM](2m/{{ site.data.project.name }}-2m-bom.html)`.
- Names must exist in the `.kicad_pro` (except `default`), use only `A-Z a-z 0-9 . _ + -`, and must not start with `v<digit>` (major-archive folders). Anything else fails the run before KiBot starts.
- InvenTree: one shared `<P> PCB`, a template `<P> Module` with the BOM lines common to all variants (inherited) and one `<P> <variant> Module` (`<P> Module (default)`) per variant with its own lines.
  On every sync the BOMs of these Parts are **reconciled** to the KiCad BOM: lines added by hand in InvenTree are deleted (logged as warnings). If Part matching fails, the BOMs are left untouched for that run. Removing a variant from the list at the same release revision aborts the sync until the orphaned variant Part is deleted in InvenTree.
- **One stencil for all variants.** KiBot drops the paste of a variant's DNP parts, so every variant would get its own stencil. Instead the export plots the KiCad base design once more (no variant) and copies its paste layer into every variant folder: `<stem>-stencil_top.svg`/`.png` and the paste gerbers (`F_Paste`/`B_Paste`) in the JLCPCB package are identical in all variants, so every JLCPCB order uses the same stencil. The export fails if a variant has a paste opening the base design lacks: fit every part in the base design and set DNP in the variants that leave it out. Base paste openings that no listed variant uses (fitted in the base, DNP in every variant) only give a `::warning::`. InvenTree gets exactly one `<P> SMT Stencil` per revision, related to the shared `<P> PCB`.

#### Obsolete per-variant stencils

Syncs before the shared stencil created one stencil Part per variant when the paste layers differed (`<P> SMT Stencil (default)`, `<P> <variant> SMT Stencil`, e.g. DeviceTester rev 2.0). A re-sync of such a revision creates the shared `<P> SMT Stencil` and logs a `WARNING` listing the old Parts with their pk; it never deletes them. Clean up by hand in InvenTree: move stock and open orders to the shared stencil, then delete the old Parts. The warning repeats on every sync of that revision until they are gone.

- Background and KiBot workaround: `docs/superpowers/specs/2026-12-10-design-variants-design.md`, `docs/superpowers/specs/2026-12-10-variants-spike.md`.

### `.github/workflows/auto-release.yaml`

```yaml
name: Auto-Release
on:
  workflow_dispatch:
permissions:
  contents: write
jobs:
  call:
    uses: OE5XRX/HW-Module-CI/.github/workflows/auto-release.yaml@main
    secrets: inherit
```

## Pinning policy

Consumer workflows pin to `@main` (floating). Breaking changes pushed here affect all consumers immediately — coordinate before pushing destructive changes to `main`.

## Required org-level secrets (OE5XRX)

The release workflow expects these secrets to be available org-wide:

- `DOCS_DEPLOY_KEY` — private ed25519 SSH key; the public half is the write-enabled deploy key `hw-docs-deploy` on `OE5XRX/OE5XRX.github.io`. Used by `create-release-docs.yaml` for the website deploy (`JamesIves/github-pages-deploy-action` with `ssh-key:`) and for the Major-archive push (`scripts/archive_previous_major.py`). The website's `main-protection` ruleset lets the deploy key bypass it (the only bypass actor), so no personal account is involved. Currently visibility `all`, so any repo in the OE5XRX org can use it via `secrets: inherit`. Hardening option (least privilege): since this key is the website ruleset's only bypass, set the visibility to *Selected repositories* (all `HW-Module-*`, `HW-DebugBoard`, `HW-Module-Template`); then add every new module repo to the selection, and keep the selection when rotating the key.
- `DEPLOY_GH_TOKEN` — fine-grained PAT, needed **only** for `gh release create` in `auto-release.yaml`: a release created with the default `GITHUB_TOKEN` does not fire the `release: published` event, so the consumer's `create-release-docs.yaml` would never start. Recommended scope: *Contents: Read and write* on the HW-module repos only — **not** on `OE5XRX.github.io` (website deploy and archive use `DOCS_DEPLOY_KEY`). Visibility `all`.
- `INVENTREE_API_TOKEN`, `INVENTREE_API_HOST`, `MOUSER_API_KEY` — used by the InvenTree sync step of `create-release-docs.yaml`.

The consumer repo's release list (`gh release list` in the archive step) is read with the workflow's own `github.token`; the job declares `permissions: contents: read`.

### Rotating `DOCS_DEPLOY_KEY`

1. `ssh-keygen -t ed25519 -N "" -C hw-docs-deploy -f hw-docs-deploy`
2. In `OE5XRX/OE5XRX.github.io` → Settings → Deploy keys: add `hw-docs-deploy.pub` with *Allow write access* (title e.g. `hw-docs-deploy-<year>`); keep the old key until the new one is verified.
3. Org → Secrets → Actions: update `DOCS_DEPLOY_KEY` with the content of the private key file (leave the repository access setting unchanged).
4. Verify (see below), then delete the old deploy key and shred the local key files.

Verify without cutting a release: `gh workflow run create-release-docs.yaml -R OE5XRX/HW-Module-DeviceTester --ref <latest release tag>` (currently `v2.0`; use the newest tag, otherwise the run redeploys an older version of the docs). The run does a full release-docs pass: it redeploys that tag's docs to the website (`clean: true`) and re-syncs InvenTree. The archive step is skipped for an already-archived Major, the deploy step pushes over SSH.

The archive script pins GitHub's official SSH host keys (source: `https://api.github.com/meta`) and runs with `StrictHostKeyChecking=yes`; if GitHub ever rotates a key, refresh `GITHUB_KNOWN_HOSTS` in `scripts/archive_previous_major.py`.

## Layout of this repo

```
.github/
  actions/setup/action.yml         # Dual-checkout + project detection + Jekyll staging
  actions/export-production/action.yml  # KiBot production export, flat or per design variant
  workflows/
    kibot-check.yaml               # ERC + DRC preflight
    create-debug-docs.yaml         # On push to main → publish to gh-pages of caller
    create-release-docs.yaml       # On release → deploy to OE5XRX.github.io (SSH deploy key) + InvenTree sync
    auto-release.yaml              # On workflow_dispatch → diff since last tag → gh release create
kibot/
  production.kibot.yaml            # Full board production export
  test.kibot.yaml                  # ERC/DRC preflight only
doc/
  _config.yml                      # Jekyll config (just-the-docs theme)
  Gemfile                          # Ruby deps for Jekyll build
  favicon.ico
  Icon.png
scripts/
  archive_previous_major.py        # Snapshot /<repo>/ to v<old-major>/ on Major bumps
  bom_export.py                    # Push BOM to InvenTree on release
  compute_next_version.py          # Decide next semver tag for Auto-Release
  kibot_variant_run.py             # KiBot launcher with the KiCad-variant workaround
  make_stencil_image.py            # Post-process KiBot SVG → stencil PNG
  shared_stencil.py                # One stencil for all design variants (base paste layer)
  variants.py                      # Parse + validate the `variants` input
  inventree_sync/                  # Package: KiCad→InvenTree part syncing
  requirements.txt                 # Runtime deps installed in release runs
  requirements-dev.txt             # pytest, used only in HW-Module-CI self-CI
  tests/                           # pytest suite for the helper scripts
```

## Parts without LCSC/Mouser SKU (AliExpress & co.)

The InvenTree sync matches every BOM line via its `LCSC` / `MOUSER` SKU and creates missing Parts from those supplier APIs. Suppliers without an API (AliExpress, the manufacturer's own shop, …) are handled through the manufacturer part number instead. Such a Part is **never created automatically**: it has to exist in InvenTree before the release.

**1. In InvenTree** (once per part, e.g. the G-NiceRF SA818S-V):

1. *Parts* → the suitable category → *New Part*: name (e.g. `SA818S-V`), description, `Component` and `Purchaseable` ticked.
2. On the new Part, tab *Manufacturers* → *New Manufacturer Part*: manufacturer `G-NiceRF` (a Company with *is manufacturer*; create it if missing), **MPN `SA818S-V`**.
3. Optional, for ordering and the cost report: tab *Suppliers* → *New Supplier Part*: supplier `AliExpress` (a Company with *is supplier*), SKU = the AliExpress item ID, link = the listing URL, price breaks entered by hand.

**2. In KiCad**, on the symbol:

| Field | Value | |
|---|---|---|
| `MPN` | `SA818S-V` | required; must equal the ManufacturerPart MPN (case-insensitive) |
| `MANUFACTURER` | `G-NiceRF` | optional; only narrows the lookup when the same MPN exists from several manufacturers |
| `LCSC` / `MOUSER` | *(empty)* | a SKU always wins: with any SKU set, `MPN` is ignored |

KiBot writes each field as a BOM CSV column (`MPN`, `MANUFACTURER`) as soon as one symbol carries it; the column name is matched case-insensitively. Modules without these fields are unaffected. Symbols that differ only in `MPN` or `MANUFACTURER` are kept as separate BOM rows (`group_fields` in `kibot/production.kibot.yaml`). With design variants, set the field per variant (e.g. `SA818S-V` for `2m`, `SA818S-U` for `70cm`); differing MPNs make the line variant-specific.

**Matching** (a line without SKU but with `MPN`): exactly one InvenTree Part with a ManufacturerPart of that MPN (and manufacturer, if given) → used. No match, several matches or a failed lookup → the sync fails for that line (`[Parts] <ref> — MPN='…': …` in the job annotation and summary) and, as for any matching error, no BOM is reconciled. `--dry-run` reports the line as `Would REUSE:` or `Would FAIL:`. Lines with neither SKU nor `MPN` are still left out of the InvenTree BOM, as before.

## Importing historical supplier orders

`scripts/import_supplier_order.py` migrates Mouser-XLS or LCSC-CSV order
files into InvenTree as PurchaseOrders with received StockItems. Reuses
`inventree_sync`'s part-dedup/create primitives.

```bash
export INVENTREE_API_HOST=https://inventree.example.org
export INVENTREE_API_TOKEN=...
export MOUSER_API_KEY=...

# Dry-run: print what would happen, no writes
python3 scripts/import_supplier_order.py \
    --mouser-xls ~/orders/275708282.xls \
    --lcsc-csv ~/orders/LCSC__WM2504270070_20260610043835.csv \
    --dry-run

# Real run
python3 scripts/import_supplier_order.py \
    --mouser-xls ~/orders/275708282.xls \
    --lcsc-csv ~/orders/LCSC__WM2504270070_20260610043835.csv
```

(`--lcsc-csv` takes a single file path. LCSC exports include a timestamp
suffix; pass the exact filename rather than a shell glob.)

The file (XLS/CSV) is **source of truth** on re-runs:

| State of PO in InvenTree | Behaviour |
|---|---|
| Doesn't exist | Create + add line items + issue + receive |
| `PENDING` / `PLACED` | Reconcile line items to the file, then receive |
| `COMPLETE`, in sync with file | No-op, exit 0 |
| `COMPLETE`, diverges from file | Loud-fail with a drift report, exit 1 — resolve manually in the InvenTree UI |

Default receive-into location is named `Lager`; override with `--location <name>`. The script falls back to the first top-level StockLocation if the requested one isn't found.

## Local development

To validate workflow YAML before pushing:

```bash
# Python YAML syntax
python3 -c "import yaml; yaml.safe_load(open('.github/workflows/kibot-check.yaml'))"

# Optional: install actionlint and run
actionlint .github/workflows/*.yaml
```

To validate Python scripts:

```bash
python3 -m py_compile scripts/bom_export.py scripts/make_stencil_image.py
python3 -m py_compile scripts/inventree_sync/*.py
```

There is no local "smoke test" — the workflows can only execute meaningfully when invoked from a consumer repo with a real KiCad project at its root.

A `.github/workflows/ci.yaml` self-lint workflow runs on every PR to this repo: actionlint, `py_compile`, pip install dry-run on `scripts/requirements.txt`, and `yaml.safe_load` on every YAML we ship. Required check before merge to `main`.

## Known gotchas

Bugs we hit during the rollout. Documented so they don't get re-introduced.

### `github.workflow_sha` does NOT refer to the called workflow

Inside a reusable workflow (`on: workflow_call`), `github.workflow_sha` resolves to the **calling** workflow's SHA, not the SHA of this repo's workflow file. Trying to `actions/checkout` HW-Module-CI at that SHA fails with `remote error: upload-pack: not our ref <sha>` because the SHA only exists in the consumer's repo.

→ The composite action checks out HW-Module-CI at `ref: main` (floating), matching the spec's `@main` pinning decision. Tiny race window when `main` moves between dispatch and checkout, accepted.

History: `6a1d809` (discovered during FM migration smoke test).

### `actions/configure-pages@v5` requires Pages to be pre-enabled

The action fails with `Get Pages site failed. Please verify that the repository has Pages enabled` on any repo without GitHub Pages turned on. For repos that have never deployed gh-pages before, this is a chicken-and-egg problem (Pages source = `gh-pages` branch, but the branch doesn't exist yet — needs a deploy to create it; deploy is blocked by `configure-pages` failing).

→ We use `JamesIves/github-pages-deploy-action@v4` which creates the gh-pages branch if missing. `configure-pages` was a holdover from the official Pages flow; its step output was never referenced downstream. Removed.

History: `7915ada` (discovered during CM4Carrier migration smoke test).

### Tag names with `/` or `&` break the `<<VERSION>>` sed substitution

`create-release-docs.yaml` injects the release tag into KiCad title blocks via `sed -i "s/<<VERSION>>/.../g"`. **Different value per file type:** `*.kicad_sch` gets the full `MAJOR.MINOR` (e.g. `1.5`) so readers can tell schematic revisions apart; `*.kicad_pcb` gets `v<MAJOR>` only (e.g. `v1`) because the PCB is byte-identical across all Minor bumps and the silkscreen should match the physical hardware revision. Release tag names can legally contain `/` (e.g. `release/1.2`), `&`, or `\` — all of which sed treats as metacharacters in the replacement side.

→ The replacement string is escaped via `printf '%s' "$RAW" | sed -e 's/[\/&\\]/\\&/g'` before being interpolated into the outer `sed -i`.

The `<<VERSION>>` placeholder convention is documented at [oe5xrx.org/docs/remote-station/hardware/versioning/](https://oe5xrx.org/docs/remote-station/hardware/versioning/). Module schematics carry the literal string `<<VERSION>>` in their title block; CI substitutes it at build time with the appropriate semver (or `BETA-<commit>` in debug-docs).

### InvenTree sync runs LAST and non-blocking

If InvenTree (the supplier-parts server) is down or misbehaves on release day, the BOM upload step fails — but the docs deploy to OE5XRX.github.io already happened in the prior step, and `continue-on-error: true` keeps the workflow from aborting. The InvenTree step shows red in the UI; re-run via `gh run rerun <id> --failed`.

### File overwrites at CI time

The `setup` composite action unconditionally copies `_ci/doc/{_config.yml,Gemfile,favicon.ico,Icon.png}` into the caller's `doc/`, overwriting whatever the consumer ships under the same names. **Do not maintain board-specific variants of these files in module repos** — customisations go here in HW-Module-CI so every consumer picks them up via `@main`.
