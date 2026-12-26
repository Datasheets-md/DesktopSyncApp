# dsmd for agents

`dsmd` keeps a folder in sync with a datasheets.md workspace. Use it from a
shell; add `--json` to any command for machine-readable output.

## Loop

1. `dsmd pull` -- bring the working copy up to date.
2. Find what to change with grep, e.g. `grep -rn '"VOH"' parts/`.
3. Edit only these files:
   - `parts/<family>/<PN>/parameters.jsonl` -- one parameter row per line.
   - `parts/<family>/<PN>/pins.csv` -- one physical pin per line; `source` is the
     element id in `datasheet.md` the pin was read from.
   - `parts/<family>/<PN>/cad.yaml` -- the part's CAD configuration.
   - `parts/<family>/datasheet.md` and `parts/<family>/documents/<name>/datasheet.md`
     -- the digitised text of the family's datasheet and of its other documents
     (app notes, errata), to fix what the OCR misread (see below).
   - `parts/<family>/family.yaml` and `parts/<family>/ordering.csv` -- what belongs
     to the whole family: its part-number schema, its ordering table and the
     datasheet tables both are read from (see "The family's files" below).

   `parts/<family>/` is one folder per family (`<family name>_<manufacturer>`),
   holding its parts' folders and the family's `datasheet.md`, `images/` and
   original PDF (unless `dsmd.toml` sets `pdf = false`). Each additional
   document of the family has the same three in `documents/<pdf name>/`
   (`documents:` in `part.yaml` lists them).
     A PDF you put in `documents/` becomes one (see "Adding documents" below).
   - `settings/mappings/<id>-<name>.yaml`, `settings/symbol_style.yaml` -- the
     workspace's settings (see below; owner or admin only).
4. `dsmd diff` -- and show the diff to the user before pushing.
5. `dsmd push -m "<what changed and why>"`.
6. Exit code 2 from `clone` or `pull` with a `library/ was not built` warning means the parts and
   datasheets are in place; run `dsmd pull --library` to retry. A clone that stopped continues when you
   run the same command again. Exit code 2 from `push` means some parts were not applied: read the per-part lines
   (`stale` -> run `dsmd pull`, then push again; `rejected` -> fix the named
   `file:line` and push again).

## Rules

- Keep `k` (parameters.jsonl) and `id` (pins.csv) unchanged on rows you edit;
  they are how the server knows which row you mean. A new row has no `k`; a
  new pin has an empty `id`.
- A part's digitised PDF is the `datasheet.md` in its family folder, one
  level above the part's own folder (`datasheet:` in `part.yaml` points at it;
  null until the PDF is digitised), shared by every part of the family. Its
  `{{para:<id> ...}}`, `{{table:<id> ...}}`, `{{row:<id> ...}}` and
  `{{figure:<id> ...}}` markers carry the element ids that a row's
  `source.element_id` cites; figures are PNGs in `images/` next to it.
  `dsmd pdf <part>` prints the path of the original PDF (the family folder's
  copy, or a download into `.dsmd/cache/` when `pdf = false`).
- When you correct a value, set `source` to the element you read it from:
  `"source": {"element_id": "<id>"}` in parameters.jsonl, the bare id in the
  `source` column of pins.csv.
- To confirm a row is right, run `dsmd confirm <part> <k>` (or change its
  `review` from `unchecked` to `confirmed`). Unconfirming a parameter row is
  not supported. Every confirmation carries your name and the time.
- Never edit `library/` (generated) or `part.yaml` (read-only); `push`
  refuses them. Nor `distributors.yaml`: it is never pushed, and the next pull
  that brings a new one overwrites it. `dsmd restore <path>` undoes a local edit.
- In `datasheet.md` change the text under a `{{para:...}}`, `{{table:...}}`
  or `{{figure:...}}` line (a figure's text is its caption). Keep every
  `## Page N` heading, `{{section:...}}` line and marker line as pulled and in
  its order; `push` rejects a file that moves or edits one, except:
  - A table may be rewritten whole, with more or fewer rows and columns: it
    stays a pipe table with a `| --- |` separator and the same number of cells
    in every row (the `{{row:...}}` markers may be left out). Its marker line's
    `header_rows=N` (how many rows are header) and `spans=r.c:RxC,...` (merged
    cells: row.column, 0-based counting the header rows, then rows x columns
    covered; a merged cell's text sits in its first cell) may change.
    Changing the column count without new `spans=` drops the merged cells.
  - Text that belongs in a block of its own: cut it out and put it under a
    new `{{para:new}}` (or `{{table:new ...}}`, `{{figure:new}}`) line right
    after the block it came from. `push` gives it an id.
  - A block may be removed, line and text. `push` refuses it while a part's
    parameters, pins or CAD data cite the block (or one of its rows).
  Each changed block is
  a correction of the workspace's copy: it applies for the workspace at once
  and, on a datasheet from the public library, is proposed to the library.
  The PDF next to it is the reference.
- Conflict markers (`<<<<<<< local` / `=======` / `>>>>>>> server`) after a
  pull surround one row (in `datasheet.md` one block, in a YAML file the whole
  file): keep the right side, delete the markers, push.

## Reviewing a part's CAD

The last lines of `parameters.jsonl` (section `cad_review`, `k` = `cad:<item>`)
are the part's CAD review checklist, the same one the web page shows at the
top of the CAD data tab:

| item | what you check | against |
|---|---|---|
| `package_type` | the part number comes in this package | the ordering / package table in `datasheet.md` and the `Package / Case` row |
| `package_dimensions` | the body and lead dimensions the footprint is built from (the `package:<key>` lines; `dsmd package` draws them) | the package drawing and the dimension table beside it |
| `pin_table` | every pin's number, name and electrical type | the pin table; `pins.csv` |
| `pin_map` | which pins are on the symbol and which pad each pin is | the pinout figure; `pins.csv` (`on_symbol`), `cad.yaml` (`pad_map`, `pin_map`) |
| `footprint` | the footprint you place, from the source `cad.yaml` `footprint_source` names | the package drawing, or the recommended land pattern; `cad.yaml` `footprint` |
| `symbol` | the symbol you place, from the source `cad.yaml` `symbol_source` names | `cad.yaml` `symbol` |

Only `review` of these lines is yours to change; their `name`, `value` and
`version` say what the item is now. `sources` lists where to check it, most
direct first, each `{element_id, kind, label}` (`kind`: `pin_table`,
`pinout` figure, `package_drawing`, `land_pattern`, `ordering` table,
`package` information, `row`); `source` repeats the first. Find an element
with `grep -n '<element_id>' parts/<family>/datasheet.md`; a figure is also
`images/<element_id>.png` next to it. An empty `sources` means the server
knows no pointer for that item: look it up yourself. A part without CAD or a package drawing
lists fewer items. To review:

1. `dsmd pull`, then `dsmd confirm <part>` lists the items and their state.
2. Compare each item with the datasheet at the elements its `sources` name
   (`datasheet.md`, its figures in `images/`, or `dsmd pdf <part>`).
3. If something is wrong, correct it first, in the file that holds it:
   `pins.csv` for pins, `cad.yaml` for symbol and footprint, the row in
   `parameters.jsonl` for the package type (and `source.element_id` to say
   where you read it), the `package:<key>` lines of `parameters.jsonl` for
   the package dimensions (see "Package dimensions" below).
4. `dsmd confirm <part> pin_table pin_map ...` for each item you checked and
   found right. Confirming `pin_map` also confirms `pin_table`. Never confirm
   an item you did not compare. `--undo` sets an item back before the push,
   and after it takes back your own confirmation.
5. `dsmd diff`, show it to the user, then `dsmd push -m "CAD review: ..."`.
   Corrections are applied first, so what you confirm is the corrected data.
   The confirmations are recorded under your name with the time; the web
   page shows "Reviewed by <name>" once you have confirmed every item.

A later change to an item's data (a pin renamed, the footprint swapped, a
dimension corrected) reopens that item: after a pull its line says
`unchecked` again with a new `version`.

Package dimensions say what they still lack, so you can tell from the file
alone what is left to fill in:

    {"k":"cad:package_dimensions",...,"status":"incomplete","missing":["package:pitch"],"assumed":["package:height"],...}

- `status`: `complete`, `incomplete` (fill in the lines `missing` names: each
  is a line of the same file with `"value": null`) or `none` (the datasheet
  gives no package drawing).
- `assumed` names values the datasheet does not print but which are made of
  ones it does (a height of standoff + body thickness); the footprint and
  3D model are drawn with them. Check them.

The recommended land pattern has a line of the same kind (see "Recommended
land pattern"). The server works these out: after your push and a `dsmd
pull` they show the new state.

### Where the footprint comes from

`cad.yaml` says which of three sources the part's footprint is, and what
each would give now:

    footprint_source: package
    footprint_options:
      glyph: available
      package: available
      land_pattern: incomplete

- `glyph`: a library footprint (`footprint.base`): the part's own, else its
  package's default one. Pick another in the web footprint editor.
- `package`: generated from the package dimensions (IPC-7351B pads).
- `land_pattern`: generated with the pads of the datasheet's recommended
  land pattern. Only while it is `complete`.
- `footprint_source: null`: the part has no footprint yet.

`footprint_options` is the server's: `available`, `none`, or for
`land_pattern` the recommended land pattern's status. To switch, change
`footprint_source` and `dsmd push`; the server draws the footprint from that
source as a new CAD revision (after the push's other edits, so land pattern
letters filled in the same push count), and `dsmd pull` brings the new
`footprint`. A source it cannot use is refused with the reason.

### Where the symbol comes from

`cad.yaml` says the same of the symbol:

    symbol_source: generated
    symbol_options:
      public: available
      glyph: none
      generated: available

- `public`: the public library part's symbol, taken as is (with its pin
  table); this part keeps its own footprint.
- `glyph`: a library symbol (`symbol.base`). `available` once the part has
  one, in use or kept from before; pick one in the web symbol editor.
- `generated`: a box drawn from the pin table in the workspace's symbol
  style, pin moves made by hand kept on it.

Change `symbol_source` and `dsmd push` to switch, then `dsmd pull`. The
symbol it replaces is kept and comes back as it was when you switch back.
A source it cannot use is refused with the reason.

### Package dimensions

The package lines of `parameters.jsonl` (section `package_dimensions`, `k`
`package:<key>`, e.g. `package:bodyWidth`) hold what the footprint is built
from: `package:pattern` is the package type (soic, qfn, oscillator, ...),
the others its dimensions as `min` / `nom` / `max` or `value`, in `unit`.

- Edit a line's values to correct it.
- A line with `"value": null` is a dimension the package type needs and the
  datasheet reading lacks: fill it in.
- A line marked `"unused": true` is a value the drawing gave that this
  package type does not draw with; changing it changes nothing.
- Change `package:pattern` when the drawing is another type of package
  than the one chosen. Its own dimensions follow on the next pull as empty
  lines; until then add a line for one (`{"k": "package:pitch", "section":
  "package_dimensions", "name": "Pitch", "value": 2.0}`) to try it.

Make the drawing read like the datasheet's, dimension by dimension:

- `"shown": false` on a package line leaves that dimension out of the
  drawings (for one the datasheet does not print); remove it to show it.
- Your own dimensions are lines of section `package_drawing`:
  `{"section": "package_drawing", "name": "S1", "role": "reference",
  "axis": "x", "side": "bottom", "from": "<item> <at>", "to": "<item> <at>"}`
  -- `item` is a terminal id from `dsmd package --json` (`terminals`),
  `body` or `origin`; `at` is `min`, `centre` or `max` along the axis;
  `side` is where its line is drawn (top / bottom for x, left / right for
  y). Use them for what the datasheet prints that no package line holds, a
  gap between pads for example. A new one has no `k`; delete the line to
  delete it. `"shown": false` hides one too.
- A dimension is `driving` (it places terminals) or `reference` (it
  measures; `dsmd package` prints and draws what it measures, marked REF).
  On a package of a package type the package lines drive and yours are
  references. On a package drawn by hand the driving ones are made in the
  web package editor; dsmd adds and changes references and can hide any.

Check them visually before you push, without pushing:

1. Edit the package lines.
2. `dsmd package <part>` draws the package with your edits into
   `package.png` in the part's folder (top, bottom, front and side views,
   terminals numbered, pin 1 dotted, each dimension with its letter) and
   prints the same facts as text: terminals with positions, dimensions, and
   the server's errors and warnings (a pin without a terminal, a lead span
   inside the body, a terminal count the drawing disagrees with, a missing
   dimension). Nothing is stored on the server; it is a preview.
3. Compare `package.png` with the datasheet's package drawing
   (`images/<element_id>.png` or `dsmd pdf <part>`). Check first whether
   the datasheet shows the part from the top or from the bottom, and compare
   it with the matching view of `package.png`: a bottom view is the top view
   mirrored. The package is always drawn with pin 1 at the top left (the
   footprint's standard orientation), so it may come out turned against the
   datasheet; that is fine as long as the pin order around the part agrees.
   Never swap dimensions to turn it.
   Repeat 1-2 until they agree. `dsmd package <part> --saved` draws what the
   server stores now.
4. `dsmd diff`, show it to the user, `dsmd push -m "..."`: one push.

"Incomplete" (the web page's Package dimensions filter, and the push's
`outline_incomplete` refusal when you confirm `package_dimensions`) means
OUR READER did not extract every dimension the package needs. It does NOT
mean the datasheet lacks them. Most often the values are printed in a
dimension table beside the drawing, which the reader missed. "Complete"
means every dimension has a value, not that the values are right: compare
each one with the drawing like any other item. The missing ones are the
empty lines: fill in each from the datasheet, check with `dsmd package`,
then push. When the datasheet does not give one, leave it empty and tell the
user which (the symbol as the drawing prints it: `D`, `E`, `b`, `L`, ...)
and where you looked.

### Recommended land pattern

Some datasheets draw the recommended land pattern with letters only (`Z G X Y
C1 C2`) and print the values in a table beside it. Such a part has one line
per letter after the package lines, keyed `land:<letter>` (section
`land_pattern`), after one line of the server's that says the recommended
land pattern's state:

    {"k":"land_pattern","section":"land_pattern","name":"Recommended land pattern","status":"incomplete","missing":["land:Y","land:C1"],...}
    {"k":"land:X","section":"land_pattern","name":"Pad width","symbol":"X","nom":0.55,"unit":"mm","table":"table L1 ... row X",...}
    {"k":"land:C1","section":"land_pattern","name":"Row span","symbol":"C1","value":null,"unit":"mm",...}

`table` says where a value was read and `source` points at that table (or
at the land pattern drawing). `"value": null` is a value not known yet;
the `land_pattern` line lists these lines in `missing`; its
`status` is `complete`, `incomplete`, `unusable` (`reason` says why) or
`none` (the datasheet prints no land pattern; then it is the only line). Read each from the datasheet
(`grep -n '<element_id>' parts/<family>/datasheet.md`, the drawing in
`images/`), fill it in (`"nom": 0.8`, or `min` / `max` as printed), set
`source` to the table you read it from, and push. The manufacturer's pads
are drawn once the letters give the pad width (X), the pad length (Y) and
the row span (C, or Z and G; a quad: C1 and C2). A value you type replaces
the one read and is kept when the datasheet is read again; `null` clears it.
Once it is `complete`, `footprint_source: land_pattern` in `cad.yaml` uses
it (see "Where the footprint comes from").

## When the public part moves

A workspace part is a copy of a public catalogue part. When the public part
changes, rows only it changed reach your copy by themselves. Rows you also
changed, or confirmed, wait for a decision -- like a diverged branch after
`git fetch upstream`.

- `dsmd status`, `dsmd fetch` and `dsmd pull` print
  `upstream  <part>: public part moved v1 -> v4, 7 rows to decide`.
- A push of such a part still goes through, with a `warning` line. A
  `WARNING` line means the push changed rows the public part also changed:
  stop and show the user `dsmd upstream <part>` before going on.
- `dsmd upstream <part>` lists each waiting row (`k`, why: `conflict` = both
  sides changed, `confirmed` = you vouched for the old value, `cad` = your
  CAD refused the public pins or package) with its `base`, `yours` and
  `public` values.
- Ask the user, then `dsmd upstream <part> --take <k>...` (the public value;
  dsmd pulls the part afterwards) or `--keep <k>...` (yours; not offered
  again until the public value changes). `--take-all` / `--keep-all` decide
  every row. The update is resolved when no rows are left.

## Workspace settings

Both files are YAML, pushed with the parts (settings first, so a category you
add is there for the parts in the same push). The server validates them like
the web settings pages and answers `rejected` with the reason.

`settings/mappings/<id>-<name>.yaml` -- one file per mapping, for how the
workspace names and groups things. A workspace can have several, each driving
different outputs, so edit the one that drives the output you are changing:
- `active_for` (read-only): the outputs that really read this mapping. To see
  which file drives what, including the KiCad library (`kicad_export`), run
  `grep -A7 '^active_for' settings/mappings/*`. Check it before editing.
- `used_by`: the outputs this mapping asks to drive (`web_app`, `comparisons`,
  `kicad_export`, `concept_hdl_export`, `altium_export`, `rest_api`,
  `mcp_server`). When several active mappings ask for one output, only one
  gets it: the workspace default, otherwise the most recently saved. So saving
  any mapping that shares an output can move that output to it. Read
  `active_for` after a push.
- `name`, `description`, `status` (`active`, or `draft`, which drives nothing).
  Renaming changes the file's name.
- `custom_categories`: your category names; `category_parents`:
  `{child: parent}` to nest them.
- `category_map`: `{catalogue category id: your category}`. `dsmd categories`
  lists the catalogue's ids and names.
- `parameter_map`: `{your category: {parameter: {name, unit, export, ...}}}`
  -- rename a parameter, set its unit, choose whether it is exported; a
  column you invent has `custom: true` and may carry a fixed `value`.
- `custom_parameters`: `{name: {unit, units?, kind?, shortcut?}}`;
  `custom_units`: `[{symbol, name?}]`.
- `cad_fields`: `{kicad: [...]}` -- the properties each KiCad symbol gets.

To create a mapping, add a YAML file with a `name` to `settings/mappings/`, under
any file name. Copying an existing file is the easy start. It is a `draft`
unless the file sets `status`. After the push the server renames the file to
`<id>-<name>.yaml`.

To delete a mapping, delete its file and push; `dsmd restore <path>` brings it
back before then. The workspace default cannot be deleted. Whatever a deleted
mapping drove moves to the next mapping that lists it in `used_by`, or back to
the catalogue's names, so check its `active_for` first and tell the user.

`settings/symbol_style.yaml` -- how symbols are generated:
- `style`: the workspace's overrides of `reference.system_style` (only the
  keys you want different; unknown keys are rejected).
- `categories`: `{category: style overrides}` for one category; an empty
  value removes the override. Category names are your mapping's categories
  or catalogue category names.
- `designator_options`: the reference designators the workspace uses,
  `[{id, say, value?}]` (`value` = the parameter shown as the symbol's
  Value), or null for `reference.system_designator_options`.
- `reference_designators`: `{category: designator}`.
- `version` and `reference` are for reading only.

## The family's files

`family.yaml` holds the family's `uuid`, `manufacturer` and `category` (read
only), its `part_number_schema` and `ordering`:

- `part_number_schema.segments` decode the family's part numbers -- each with
  a `key`, a `label`, how it matches (`match`: `enum` with its `values`
  `{code: meaning}`, `literal` with its `value`, `open`), and, when it stands
  for a parameter, `property: {section, name}`. Edit the segments when the
  datasheet's ordering information decodes a code differently or names one
  the schema lacks.
- `part_number_schema.sources` and `ordering.sources` cite the datasheet: the
  table(s) the schema is read from and the ordering table(s), at most two
  each, as `{element_id, label?}` with the table's id in `datasheet.md`. When
  a citation points at the wrong table, set the right element id.

On a part copied from the public library an edit applies to the workspace at
once and is proposed to the public family.

`ordering.csv` is the family's ordering table, as the part's web page shows
it: one row per part number of the family -- the public family's parts this
workspace does not hold too -- then `In library` (`yes`/`no`), then one column
per schema segment (the literals aside). A column whose segment has a
`property` shows that parameter of each part, and editing its cell sets the
parameter; the other columns are decoded from the part number, so change them
through the schema. A row `In library` `no` is read-only: `dsmd part add <PN>`
adds that part. Add a row to add a new part number to the family (see "Adding
part numbers"); the push then pulls, which brings the new part's folder. A row
cannot be removed here (`dsmd part rm` removes a part from the workspace,
`dsmd flag-removal` suggests removing a public one). The ordering table is the
family's only: no part's `parameters.jsonl` repeats it.

## Price and stock

`distributors.yaml` in a part's folder holds what its distributors sell it at,
as datasheets.md last stored it. It is never live: each listing carries its own
`checked_at`, and the top-level `checked_at` is the oldest of them, so the
summary is no newer than that. Say the date whenever you quote a price or a
stock count. A part with no stored listing has no file (nobody has opened its
Distributors page in the web app yet, and it has no DigiKey listing).

- `median_unit_price`: the median unit price at 1, 10, 100, 1000 and 10000
  pieces across the listings, in `currency` (the one most listings use); null
  where no listing prices that quantity.
- `stock`: the global stock, the sum of each distributor's best-stocked
  listing; `in_stock_at`: how many distributors have any.
- `listings`: one per distributor listing -- `distributor`, its own
  `part_number` and `url`, `stock`, `currency`, `price_breaks`
  (`{quantity, unit_price}`, a unit price applies from its quantity up),
  `minimum_order_quantity`, `lead_time`, `lifecycle` (e.g. Active, Not For New
  Designs, Discontinued) and `checked_at`.

The file changes without the part changing: a pull brings a new one whenever
the listings were refreshed on the server (opening the part's Distributors page
refreshes those older than a day). You cannot refresh them from dsmd. When the
user needs current numbers, give them the date and the part's `web_url` (in
`part.yaml`), where opening the Distributors page fetches fresh ones.

## Adding documents

When the datasheet leaves something to another document (a package outline
drawing, a land pattern, an app note, an errata), add that PDF to the family:

1. Put it in the family's `documents/` folder (make the folder when there is
   none): `parts/<family>/documents/<name>.pdf`. The file's name becomes the
   document's name, so give it a telling one (`onsemi-318-08-SOT-23.pdf`).
   Several at once are fine.
2. `dsmd status` lists it as `new`; `dsmd push -m "..."` uploads it. The server
   then digitises it, which takes minutes; `dsmd status` says `digitising`.
3. `dsmd pull` brings `documents/<name>/` with its `datasheet.md`, `images/` and
   PDF, in place of the file you dropped. Until then a pull changes nothing. If
   the server could not digitise it, the pull and `dsmd status` say why.
4. Cite it like the datasheet: the element ids in its `datasheet.md` go in the
   same `source` / `sources` fields.

To remove a document, delete its whole `documents/<name>/` folder and push;
first point the rows that cite it elsewhere. `dsmd restore` undoes the deletion
before the push. A document that came from the public library cannot be removed.

A document you add stays in this workspace and belongs to all of the family's
parts. It is not proposed to the public library. It does not use the monthly
datasheet allowance, but the plan's page limit per file applies, and a PDF may be
at most 50 MB. Ask the user before you add a document whose licence forbids
sharing it, or one that carries a personal download watermark.

## Adding part numbers

An orderable part number of a datasheet already in the workspace that has no
part of its own (missing from the ordering table): `dsmd part add <PN>...
--like <part>`. Each becomes a part in that part's family, sharing its
datasheet and starting from its parameters; nothing is digitised. A part
number the public catalogue lacks is added to the public family too, unless
`--private`. Use full part numbers as the datasheet's ordering information
writes them. `dsmd part add <PN>` alone copies a part of the public catalogue.
A new row in the family's `ordering.csv` does the same as `--like` with a part
of that family (published as well), and sets the row's parameter cells.

A part's part number (the `Part Number` row) cannot be changed; the push
refuses it. When a part carries a wrong part number, add the right one
with `dsmd part add <right PN> --like <part>`, then remove the wrong part
with `dsmd part rm <part>`, and tell the user.

A part number the manufacturer never sold stays in the public catalogue for
everyone even after `dsmd part rm`. Suggest removing it there with
`dsmd flag-removal <PN> -m "<why>"` (`--family-of <part>` when the part number
has no part of its own in the workspace); an instance admin decides. It needs
a browser sign-in: a `DSMD_TOKEN` key is refused.

## Updates

When a command ends with `dsmd <version> is available ... run: dsmd update`
(on stderr), tell the user, and run `dsmd update` when they agree.

## When something is missing

If a setting, parameter, category or command you need does not exist, or the
server refuses something that should work, tell the datasheets.md team:

    dsmd feedback --kind suggestion "what you tried, what you needed"

Use `--kind bug` for something broken. Then tell the user you sent it.
