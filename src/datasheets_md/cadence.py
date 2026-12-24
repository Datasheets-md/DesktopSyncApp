"""library/cadence/: the Cadence library, joined from each part's own files.

    cds.lib             declares the `datasheets` library for Design Entry HDL
    datasheets.ptf      the part table: a row per part, naming its footprint and parameters
    datasheets/<cell>/  the Concept HDL cells
    footprints/         Allegro's .dra, .psm, .pad and .ssm files, each footprint's STEP model beside it

`cad-export?ecad=concept_hdl` delivers a part as a ZIP of its cell, a ZIP of its footprint
files and a STEP file; nothing in them is changed here.
"""
import io
import re
import unicodedata
import zipfile

from .http import ApiError

FOLDER = "cadence"
LIB = "datasheets"
PTF = f"{LIB}.ptf"
FOOTPRINT_FILES = (".dra", ".psm", ".pad", ".ssm")
CDS_LIB = f"DEFINE {LIB} ./{LIB}\n"
_PART_NAME = re.compile(r"PART_NAME\s*=\s*'([^']+)'")
_PRIMITIVE = re.compile(r"^\s*primitive\s+'([^']+)'", re.MULTILINE | re.IGNORECASE)
# property names Cadence reads itself: a parameter of that name goes out under PARAM_<name>
_RESERVED = {"ALT_SYMBOLS", "BODY_NAME", "BODY_TYPE", "CLASS", "GROUP", "HAS_FIXED_SIZE", "JEDEC_TYPE", "LIBRARY",
             "LOCATION", "PACK_TYPE", "PART_NAME", "PATH", "PHYS_DES_PREFIX", "PIN_NUMBER", "POWER_GROUP",
             "POWER_PINS", "ROOM", "SEC", "SEC_TYPE", "SIZE", "SPLIT_INST", "TITLE"}
_ASCII = str.maketrans({"µ": "u", "μ": "u", "Ω": "Ohm", "\u2126": "Ohm", "°": "deg", "±": "+/-", "≤": "<=", "≥": ">=",
                        "×": "x", "–": "-", "—": "-", "−": "-", "™": "", "®": "", "'": " ", "\"": " "})


def members(data):
    """{path: bytes} of a delivered ZIP; a path that leaves the folder is refused."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ApiError("the server sent a CAD archive that does not open") from e
    with archive:
        out = {}
        for name in archive.namelist():
            if name.endswith("/"):
                continue
            if name.startswith("/") or "\\" in name or ":" in name or ".." in name.split("/"):
                raise ApiError(f"unexpected path in a CAD archive: {name}")
            out[name] = archive.read(name)
        return out


def part_name(cell):
    """The PART_NAME a cell's chips.prt states (the name a part table's block is headed by)."""
    text = next((data for name, data in cell.items() if name.endswith("chips/chips.prt")), b"").decode("utf-8", "replace")
    match = _PART_NAME.search(text) or _PRIMITIVE.search(text)
    return match.group(1) if match else None


def text_of(value):
    """A value as a part table takes it: one line of plain ASCII without quotes."""
    text = unicodedata.normalize("NFKD", str(value or "").translate(_ASCII)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", text).strip()[:255]


def property_name(name):
    name = re.sub(r"[^A-Z0-9]+", "_", text_of(name).upper()).strip("_")[:31]
    if name and (name in _RESERVED or not name[0].isalpha()):
        name = f"PARAM_{name}"[:31]
    return name


def part_table(parts):
    """datasheets.ptf. `parts`: [{"part_name", "part_number", "footprint", "properties": {name:
    value}}]. A part is keyed by its PART_NUMBER; one block per cell, holding the columns its
    parts fill (an empty column of a block would be a property without a value)."""
    blocks = {}
    for part in parts:
        if part["part_name"] and text_of(part["part_number"]):
            blocks.setdefault(part["part_name"], {}).setdefault(text_of(part["part_number"]), part)
    lines = ["FILE_TYPE = MULTI_PHYS_TABLE;", ""]
    for name, rows in sorted(blocks.items()):
        table, columns = [], {}
        for number, part in sorted(rows.items()):
            row = {"JEDEC_TYPE": part["footprint"] or ""}
            for key, value in part["properties"].items():
                key, value = property_name(key), text_of(value)
                if key and key != "PART_NUMBER" and value:
                    row.setdefault(key, value)
            columns.update(dict.fromkeys(key for key, value in row.items() if value))
            table.append((number, row))
        lines += [f"PART '{name}'", ":PART_NUMBER" + (" = " + " | ".join(columns) if columns else "") + ";"]
        for number, row in table:
            # (!): the physical part is named as the cell; (~X): as X, where one cell serves several parts
            suffix = "(!)" if len(table) == 1 else f"(~{re.sub(r'[^A-Za-z0-9_]+', '_', number)})"
            lines.append(f" '{number}'{suffix}" + (" = " + " | ".join(f"'{row.get(c, '')}'" for c in columns) if columns else ""))
        lines += ["END_PART", ""]
    return "\n".join([*lines, "END.", ""])


def assemble(entries, files, rows):
    """({path under library/cadence/: bytes}, symbols, footprints, notes).

    `entries`: the parts' cad-export entries; `files`: {name: bytes} per part; `rows`:
    {part number: {property: value}}. Two footprints of one name but other pins cannot share
    the folder: the first keeps the name, the parts of the other get no footprint and a note
    says which, as the wrong land pattern must never go out in silence."""
    out, parts, notes = {}, [], []
    cells, footprints, scripts, clashes = set(), {}, [], []
    for entry, named in zip(entries, files):
        cell, footprint = {}, ""
        for name, data in named.items():
            if name.endswith("concept_hdl.zip"):
                cell = members(data)
                for path, content in cell.items():
                    out.setdefault(f"{LIB}/{path}", content)
                cells |= {path.split("/")[0] for path in cell}
            elif name.endswith(".allegro.zip"):
                footprint = entry.get("footprint_ref") or ""
                if not footprint:
                    scripts.append(entry["part_number"])
                    continue
                if footprints.setdefault(footprint, entry.get("footprint_key")) != entry.get("footprint_key"):
                    clashes.append(entry["part_number"])
                    footprint = ""
                    continue
                for path, content in members(data).items():
                    path = path.rsplit("/", 1)[-1].lower()
                    if path.endswith(FOOTPRINT_FILES):
                        out.setdefault(f"footprints/{path}", content)
        if footprint:       # after the footprint is known to be the folder's own: its model goes with it
            for name, data in named.items():
                if name.lower().endswith((".step", ".stp")):
                    out.setdefault(f"footprints/{name}", data)
        parts.append({"part_name": part_name(cell), "part_number": entry.get("part_number") or "",
                      "footprint": footprint, "properties": rows.get(entry.get("part_number")) or {}})
    for numbers, why in ((scripts, "have no Allegro footprint files (the server sent build scripts)"),
                         (clashes, "have a footprint of the same name as another part's but with other pads; "
                                   "their JEDEC_TYPE is left empty")):
        if numbers:
            more = f" and {len(numbers) - 5} more" if len(numbers) > 5 else ""
            notes.append(f"{len(numbers)} parts {why}: {', '.join(numbers[:5])}{more}")
    out[PTF] = part_table(parts).encode("ascii")
    out["cds.lib"] = CDS_LIB.encode("ascii")
    return out, len(cells), len(footprints), notes
