"""`dsmd footprint`, `dsmd table`, `dsmd figure`: what a part's footprint pads come from, and
the datasheet blocks a line cites.

A footprint's pads are the manufacturer's recommended land pattern where the datasheet prints
one the generator can take, else calculated (IPC-7351B). A land pattern drawn with letters only
(a "Suggested Pad Layout" printing Z G X Y C1 C2, the values in a table beside it) carries one
`land:<letter>` line per letter in parameters.jsonl (section `land_pattern`): the value read
from that table, or null where none is known. Fill the nulls in and push; the server draws the
manufacturer's pads from them. `footprint` reads the server's word on the pads (the part's
footprint style, `calculation`) and lays the land lines over it, the ones changed since the
pull marked as not pushed. Stores nothing.
"""
import re
from pathlib import Path

import yaml

from .merge import _blocks, has_conflict
from .package_view import _package_rows, _value
from .repo import RepoError

LAND, LAND_PREFIX = "land_pattern", "land:"


def land_lines(repo, uuid):
    """[{k, letter, name, value, table, source, review, pushed}] of a part's land_pattern lines,
    `pushed` false for one the working copy changed since the pull."""
    rel = f"{repo.parts()[uuid]['path']}/parameters.jsonl"
    text = repo.read(repo.working(rel))
    if text is None:
        raise RepoError(f"{rel} is missing; run dsmd restore {rel}")
    if has_conflict(text):
        raise RepoError(f"{rel} has conflict markers; resolve them first")
    base, rows = _package_rows(repo.read(repo.base(rel)), rel, LAND), _package_rows(text, rel, LAND)
    out = []
    for k, row in rows.items():
        if not k.startswith(LAND_PREFIX):
            raise RepoError(f"{rel}: {k} is not a land pattern line (they are land:<letter>)")
        before = base.get(k)
        out.append({"k": k, "letter": k[len(LAND_PREFIX):], "name": row.get("name"), "value": _value(row),
                    "table": row.get("table"), "source": (row.get("source") or {}).get("element_id"),
                    "review": row.get("review"), "pushed": before is not None and _value(before) == _value(row)})
    return out


def footprint(repo, client, ident):
    """{part, source, land, letters, needed, edits}: where the footprint's pads come from
    (`source` land | ipc), the recommended land pattern the server offers (`land`: usable,
    reason, keys, letters), the land lines, the letters still without a value (`needed`) and
    the ones changed and not pushed (`edits`)."""
    uuid = repo.resolve(ident)
    style = client.get(f"/workspace/components/{uuid}/cad/footprint/style/", timeout=60) or {}
    calculation = style.get("calculation") or {}
    letters = land_lines(repo, uuid)
    return {"part": repo.parts()[uuid]["path"], "source": calculation.get("source"), "land": calculation.get("land"),
            "letters": letters, "needed": [line["letter"] for line in letters if line["value"] is None],
            "edits": {line["letter"]: line["value"] for line in letters if not line["pushed"]}}


def _said(value):
    if isinstance(value, dict):
        return " / ".join(f"{k} {value[k]:g}" for k in ("min", "nom", "max") if isinstance(value.get(k), (int, float)))
    return "null" if value is None else f"{value:g}" if isinstance(value, (int, float)) else str(value)


def summary(done):
    """The lines `dsmd footprint` prints."""
    land = done["land"]
    lines = [f"pads      {'the manufacturer' + chr(39) + 's recommended land pattern' if done['source'] == 'land' else 'calculated (IPC-7351B)'}"]
    if land is None:
        lines.append("land      the datasheet gives no recommended land pattern")
    elif land.get("usable"):
        keys = ", ".join(f"{k} {v:g}" for k, v in (land.get("keys") or {}).items())
        lines.append(f"land      usable (figure {land.get('figure')}, page {land.get('page')}): {keys}")
    else:
        lines.append(f"land      not usable (figure {land.get('figure')}): {land.get('reason')}")
    for line in done["letters"]:
        where = f"  {line['table']}" if line.get("table") else ""
        mark = "" if line["pushed"] else "  (local, not pushed)"
        lines.append(f"{line['k']:<10}{line.get('name') or '':<16}{_said(line['value'])}{where}{mark}")
    if done["needed"]:
        lines.append(f"needed    {', '.join(done['needed'])}: fill their land: lines in parameters.jsonl "
                     "(dsmd table / dsmd figure show the blocks they cite), then dsmd push")
    if done["edits"]:
        lines.append("edits     local; the server draws the pads from them once dsmd push sends them")
    return lines


# ----- the datasheet blocks a line cites ---------------------------------------------------

def _datasheet(repo, uuid):
    """The datasheet.md path a part's rows cite: part.yaml `datasheet:`, else its family folder's."""
    folder = repo.working(repo.parts()[uuid]["path"])
    meta = yaml.safe_load(repo.read(folder / "part.yaml") or "") or {}
    named = meta.get("datasheet") if isinstance(meta, dict) else None
    for path in ([folder / named, repo.root / named] if named else []) + [folder.parent / "datasheet.md"]:
        if Path(path).is_file():
            return Path(path)
    raise RepoError(f"no datasheet.md for {repo.parts()[uuid]['path']} (not digitised yet, or run dsmd pull)")


def block(repo, ident, element_id, kind):
    """{path, kind, id, text, image?}: the `{{table:<id>}}` / `{{figure:<id>}}` block of the part's
    datasheet.md (a table's id may be one of its rows' `{{row:<id>}}`); a figure's PNG path."""
    uuid = repo.resolve(ident)
    path = _datasheet(repo, uuid)
    text = repo.read(path) or ""
    element_id = element_id.strip()
    found = None
    for key, body in _blocks(text):
        head = body.split("\n", 1)[0]
        if key == element_id and head.startswith("{{" + kind + ":"):
            found = body
            break
        if kind == "table" and head.startswith("{{table:") and re.search(r"\{\{row:" + re.escape(element_id) + r"\b", body):
            found = body
            break
    if found is None:
        raise RepoError(f"no {{{{{kind}:{element_id}}}}} in {path}")
    out = {"path": str(path), "kind": kind, "id": element_id, "text": found.rstrip("\n")}
    if kind == "figure":
        image = path.parent / "images" / f"{element_id}.png"
        out["image"] = str(image) if image.is_file() else None
    return out
