# datasheets-md (`dsmd`, datasheets.md Desktop)

A git-like working copy of your [datasheets.md](https://datasheets.md) workspace:
the parts' unified parameters, pin tables and CAD configuration as plain text
files you can grep, edit and push back, plus the workspace's KiCad, Altium or Cadence library.

```bash
pip install datasheets-md             # the dsmd CLI
pip install datasheets-md-gui         # CLI + the datasheets.md Desktop app (adds PySide6 to an existing install)
```

On Windows, without Python: download `dsmd-setup-<version>.exe`, or in PowerShell

```powershell
irm https://raw.githubusercontent.com/Datasheets-md/datasheets.md-Desktop-and-CLI/main/packaging/windows/install.ps1 | iex
```

Both install the desktop app and the CLI for your user with a private uv and
Python in `~\.datasheets-md`, and offer to remove any other dsmd install first.
Running either again upgrades. The setup also installs the SQLite ODBC driver
KiCad needs for `datasheets.kicad_dbl` when it is missing (x64 and ARM64 Windows;
Windows asks for admin rights for that step only). See `packaging/windows/install.ps1`.

Ubuntu/Debian refuse a system-wide `pip install` ("externally-managed-environment").
Install into a venv and link the command onto your PATH:

```bash
python3 -m venv ~/.venvs/dsmd && ~/.venvs/dsmd/bin/pip install datasheets-md
ln -s ~/.venvs/dsmd/bin/dsmd ~/.local/bin/dsmd
```

or let pipx do both: `pipx install datasheets-md`.

`dsmd` looks for a new release once an hour; while one exists, every command ends
with a line on stderr saying so (also with `--json` and without a terminal, so
an agent driving dsmd sees it), and the desktop app shows a bar with an Update
now button. `dsmd update` upgrades the install the way it was made (pipx, uv
tool, or the pip of its venv); `dsmd self-update`, its name before 2.4.2, still
works. Set `DSMD_NO_UPDATE_CHECK=1` to turn the check off; it also stays off
under `CI` and with `--quiet`.

To add a document to a family (a package outline, an app note, an errata), put the PDF in
`parts/<family>/documents/` and `dsmd push`: the server digitises it, and a later `dsmd pull`
brings `documents/<name>/` with its text and figures. Delete that folder and push to remove it.

A clone of a large workspace can stop part way (network, Ctrl-C, a closed laptop)
without losing what it downloaded: files reach the disk as they arrive, and running
the same `dsmd clone` command again continues it. Until it finishes, `dsmd status`
says so and `fetch`, `pull` and `push` refuse. If only the library step fails, the
parts and datasheets are in place, `dsmd` exits with code 2, and `dsmd pull --library`
(or the next `dsmd pull`) builds `library/`.

## Use

```bash
dsmd login                            # browser sign-in (DSMD_TOKEN=dsh_... for headless use)
dsmd workspaces                       # pick one
dsmd clone "My workspace" lib && cd lib
dsmd status                           # what you changed
dsmd diff                             # ... as a diff
dsmd push -m "Fix VOH typ from page 5"
dsmd pull                             # server changes, merged row by row
dsmd log [PART]                       # server-side history
dsmd part add SN74HC00N [--manufacturer TI]
dsmd part add PN2 PN3 --like SN74HC00N   # more part numbers of that datasheet, into its family
dsmd part rm SN74HC00N
dsmd flag-removal SN74HC00X -m "not in the datasheet"   # suggest dropping a public PN (--family-of PART)
dsmd pdf SN74HC00N                    # PDF into .dsmd/cache/
dsmd package SN74HC00N                # draw the package, with your unpushed edits, into its package.png
dsmd open SN74HC00N                   # the part's web page
dsmd categories                       # catalogue category ids, for mapping files
dsmd feedback "a setting I need"      # tell the datasheets.md team (--kind bug|suggestion)
dsmd gui                              # the desktop app (needs datasheets-md-gui)
dsmd update                           # upgrade to the latest release (--check only asks)
dsmd confirm <part> [item ...]        # confirm CAD review items or rows; push sends them
dsmd upstream <part>                  # rows the public part changed that wait for you (--take/--keep k...)
dsmd help agents                      # the guide for AI agents
```

Every command takes `--json`, `--quiet` and `-C <dir>`. Exit codes: `0` ok,
`1` error, `2` done but with conflicts or stale/rejected parts.

`DSMD_SERVER` (or `--server`) points at another instance, e.g.
`https://api-dev.datasheets.md`.

## The working copy

```
.dsmd/                        state, pristine base copies, cache (gitignored)
dsmd.toml                     what to pull, which library outputs to build
settings/mappings/*.yaml      every workspace mapping (categories, parameter names, CAD fields, active_for) -- edit, add or delete a file, admin
settings/symbol_style.yaml    symbol generation settings and reference designators     -- editable, admin
parts/<family>_<MFR>/         one folder per family, named as the parts browser names it
  datasheet.md                digitised datasheet with its element ids (read-only)
  images/                     the figures datasheet.md links to (read-only)
  <PDF name>.pdf              the original PDF (read-only; `pdf = false` in dsmd.toml leaves it out)
  <PN>/
    part.yaml                 identity, and `datasheet:` -> its datasheet.md (read-only)
    parameters.jsonl          unified parameters, one row per line  -- editable
    pins.csv                  physical pins, one per line           -- editable
    cad.yaml                  CAD configuration                     -- editable
    package.png               `dsmd package` drawing (local only, never pushed)
library/                      generated library (rebuilt on pull; `cad` in dsmd.toml picks the format)
  datasheets.sqlite                                     parameters (sqlite = true)
  datasheets.kicad_dbl, datasheets.kicad_sym,
  datasheets.pretty/, sym-lib-table, fp-lib-table      KiCad
  datasheets.SchLib, datasheets.PcbLib, datasheets.DbLib  Altium
  cadence/                                              Cadence (beta)
```

A family's folder name follows its members (`STM32G031x6_STMicroelectronics`
for STM32G031F6P6 and its siblings), so adding or removing a sibling can rename
it; `pull` moves the folders. Working copies made before 2.4.1 move to this
layout on their next pull.

How it differs from git: one remote, no branches, no staging or local commits.
`push` is applied atomically per part; the server may normalise what you
pushed and sends the result straight back. Merges are by row key (`k`) and pin
`id`, so edits to different rows never conflict. History lives on the server.

To use the library in KiCad, open `library/` as a project folder (the lib
tables point at the symbols and footprints) or add `datasheets.kicad_dbl`
as a database library (needs the SQLite ODBC driver). Each footprint's STEP
model sits next to it in `datasheets.pretty/`, downloaded only when the part's
CAD changed (cached in `.dsmd/cache/kicad/`).

To use it in Altium Designer, add `library/datasheets.SchLib` and
`library/datasheets.PcbLib` to your project or to Installed libraries. Each
component carries the part's parameters and links its footprint by name; the
footprints embed their 3D models. Or add `datasheets.DbLib` as a database
library (needs the 64-bit SQLite3 ODBC Driver): each row of `datasheets.sqlite`
names its component and footprint in the `Library Ref` / `Footprint Ref`
columns, and the DbLib points at the database by its full path, so rebuild
(pull) after moving the folder. A pull downloads only the parts whose CAD
changed (cached in `.dsmd/cache/altium/`).

To use it in Cadence (beta), point the tools at `library/cadence/`:

- Design Entry HDL: add `INCLUDE <path>/library/cadence/cds.lib` to the project's `cds.lib`,
  and `datasheets.ptf` to the project's part tables. The part table has a row per part, keyed
  by `PART_NUMBER`, with its footprint (`JEDEC_TYPE`), value, manufacturer and parameters.
- Allegro PCB Editor: add `library/cadence/footprints` to `psmpath`, `padpath` and `steppath`
  (Setup > User Preferences > Paths > Library). The footprints are Allegro 17.2 files with
  their STEP models attached.

The symbols are Concept HDL cells: OrCAD Capture cannot read them.

Which CAD library is built: `cad = "workspace"` in `dsmd.toml` (the default)
follows the workspace's CAD tool as set on the web, re-read on every pull, so
switching the workspace to Altium switches everyone's next pull. Set `"kicad"`,
`"altium"`, `"concept_hdl"` (Cadence) or `"none"` to choose for this working copy only (the desktop app's
CAD library menu), or a list (`["kicad", "altium"]`) for several.

## Develop

```bash
pip install -e ".[gui,test]"
pytest
```

Standalone desktop binaries (no Python needed) are built by
`.github/workflows/build.yml` with PyInstaller from `packaging/desktop_app.py`.
The app's fonts and icons are subset into `src/datasheets_md/gui/assets/` by
`packaging/gui_assets.py` (rerun it after adding an icon).

## Privacy

dsmd sends your workspace data only to the datasheets.md server you sign in to
(`https://api.datasheets.md` unless you pick another), under the
[datasheets.md privacy policy](https://datasheets.md/privacy). It has no
telemetry, analytics or crash reporting.

Two other requests carry no data about you or your workspace:

- the release check asks PyPI (`https://pypi.org`) for the latest version once
  an hour; `DSMD_NO_UPDATE_CHECK=1` turns it off;
- the Windows installer downloads uv and Python from GitHub and dsmd from PyPI.

## License and code signing

MIT, see [LICENSE](LICENSE). The Windows installer is signed under the
[code signing policy](CODE_SIGNING_POLICY.md).
