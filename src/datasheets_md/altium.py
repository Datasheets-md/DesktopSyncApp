"""library/datasheets.SchLib and datasheets.PcbLib: the workspace's Altium library.

The server writes each part as its own one-component `.SchLib` and one-footprint
`.PcbLib` (main-api `services/altium`, ported from AltiumSharp, MIT). This joins
them into one library each, the way `library.merge_symbols` joins the KiCad
symbols: the component and footprint storages are copied as they are, and only
the library-level streams that list them are rebuilt.

A footprint name several parts share is written once. When two parts' footprints
of that name have different pads (a part's own pad names on a library footprint),
the later one is renamed `<name>_2`, `_3`, ... and its symbol's footprint link
follows, so no part is left pointing at pads it does not have.

`write_cfb` is main-api's `services/altium/cfb.py`: the same minimal CFB v3 writer.
"""
import io
import re
import struct

import olefile

SCH_RESERVED = ("FileHeader", "SectionKeys", "Storage")
PCB_RESERVED = ("FileHeader", "SectionKeys", "Library", "FileVersionInfo")
STORAGE_NAME_LENGTH = 31
# The blocks each primitive type has in a footprint's Data stream (main-api pcblib._BLOCKS).
_PRIMITIVE_BLOCKS = {1: 1, 2: 6, 3: 1, 4: 1, 5: 2, 6: 1, 11: 1, 12: 1}
_PAD = 2
_LISTING = re.compile(rb"^(CompCount|LibRef\d+|(%UTF8%)?CompDescr\d+|PartCount\d+)$", re.IGNORECASE)


class AltiumError(ValueError):
    pass


# ----- records (main-api services/altium/records.py) --------------------------------------

def _block(payload, flags=0):
    return struct.pack("<I", flags << 24 | len(payload)) + payload


def _blocks(data):
    out, at = [], 0
    while at + 4 <= len(data):
        size = struct.unpack_from("<I", data, at)[0]
        out.append((size >> 24, data[at + 4:at + 4 + (size & 0x00FFFFFF)]))
        at += 4 + (size & 0x00FFFFFF)
    return out


def _fields(payload):
    """A text record's `|KEY=VALUE` fields as (key, value) bytes, in order; empty fields dropped."""
    out = []
    for field in payload.rstrip(b"\x00").split(b"|")[1:]:
        if field:
            key, _, value = field.partition(b"=")
            out.append((key, value))
    return out


def _text_block(fields):
    return _block(b"".join(b"|" + key + b"=" + value for key, value in fields) + b"\x00")


def _string_block(text):
    data = text.encode("cp1252", "replace")[:255]
    return _block(bytes([len(data)]) + data)


def _storage_names(names, reserved):
    """A storage name per component name: its first 31 characters, a counter on a clash."""
    used, out = {r.upper() for r in reserved}, []
    for component in names:
        basis = name = "".join("_" if c in "/\\:!*" else c for c in component[:STORAGE_NAME_LENGTH]) or "_"
        n = 1
        while name.upper() in used or name.endswith(" "):
            name = basis[:STORAGE_NAME_LENGTH - len(str(n))] + str(n)
            n += 1
        used.add(name.upper())
        out.append(name)
    return out


def _tree(data):
    """A CFB file as a nested dict of name -> bytes | dict."""
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except OSError as exc:
        raise AltiumError(f"not an Altium library: {exc}") from None
    tree = {}
    for path in ole.listdir(streams=True, storages=False):
        node = tree
        for name in path[:-1]:
            node = node.setdefault(name, {})
        node[path[-1]] = ole.openstream(path).read()
    for path in ole.listdir(streams=False, storages=True):      # empty storages too
        node = tree
        for name in path:
            node = node.setdefault(name, {})
    return tree


def _component(tree, reserved):
    names = [name for name, value in tree.items() if isinstance(value, dict) and name not in reserved]
    if len(names) != 1:
        raise AltiumError(f"expected one component, found {len(names)}")
    return tree[names[0]]


# ----- schematic --------------------------------------------------------------------------

def _rename_model(data, old, new):
    """A component's Data stream with its footprint link (record 45) renamed old -> new."""
    out = []
    for flags, payload in _blocks(data):
        fields = _fields(payload) if not flags else None
        if fields and (b"RECORD", b"45") in fields:
            fields = [(k, new.encode() if k in (b"ModelName", b"ModelDatafileEntity0") and v == old.encode() else v)
                      for k, v in fields]
            payload = b"".join(b"|" + k + b"=" + v for k, v in fields) + b"\x00"
        out.append(_block(payload, flags))
    return b"".join(out)


def merge_schlib(libraries, renamed=None):
    """One `.SchLib` from one-component ones (bytes each). A component name seen before is
    skipped. `renamed` maps a library's index to {old footprint name: new}."""
    head, listing, components, weight = None, [], [], 0
    seen = set()
    for index, data in enumerate(libraries):
        tree = _tree(data)
        fields = _fields(_blocks(tree["FileHeader"])[0][1])
        values = dict(fields)
        name = values.get(b"LibRef0", b"").decode("cp1252")
        if not name or name in seen:
            continue
        seen.add(name)
        if head is None:
            head = fields
        weight += int(values.get(b"Weight", b"1")) - 1
        component = dict(_component(tree, SCH_RESERVED))
        for old, new in ((renamed or {}).get(index) or {}).items():
            component["Data"] = _rename_model(component["Data"], old, new)
        n = str(len(components)).encode()
        entry = [(b"LibRef" + n, values[b"LibRef0"])]
        if b"%UTF8%CompDescr0" in values:
            entry += [(b"%UTF8%CompDescr" + n, values[b"%UTF8%CompDescr0"] + b"||"),
                      (b"CompDescr" + n, values.get(b"CompDescr0", b""))]
        elif b"CompDescr0" in values:
            entry.append((b"CompDescr" + n, values[b"CompDescr0"]))
        entry.append((b"PartCount" + n, values.get(b"PartCount0", b"2")))
        listing += entry
        components.append((name, component))
    if head is None:
        raise AltiumError("no components to merge")

    out, placed = [], False
    for key, value in head:
        if _LISTING.match(key):
            if not placed:
                out += [(b"CompCount", str(len(components)).encode())] + listing
                placed = True
            continue
        out.append((key, str(weight + 1).encode() if key == b"Weight" else value))
    tree = {"FileHeader": _text_block(out), "Storage": _tree(libraries[0]).get("Storage", b"")}
    storages = _storage_names([name for name, _ in components], SCH_RESERVED)
    keys = []
    for (name, component), storage in zip(components, storages):
        tree[storage] = component
        if storage != name or len(name) >= STORAGE_NAME_LENGTH:
            keys.append((name, storage))
    if keys:
        fields = [(b"KeyCount", str(len(keys)).encode())]
        for j, (name, storage) in enumerate(keys):
            fields += [(f"LibRef{j}".encode(), name.encode("cp1252", "replace")),
                       (f"SectionKey{j}".encode(), storage.encode("cp1252", "replace"))]
        tree["SectionKeys"] = _text_block(fields)
    return write_cfb(tree)


# ----- PCB --------------------------------------------------------------------------------

def _library_data(data):
    """Library/Data: (board header fields, [footprint names])."""
    size = struct.unpack_from("<I", data)[0] & 0x00FFFFFF
    header, rest = data[4:4 + size], data[4 + size:]
    count = struct.unpack_from("<I", rest)[0]
    names = [payload[1:1 + payload[0]].decode("cp1252") for _, payload in _blocks(rest[4:])[:count]]
    return _fields(header), names


def footprint_names(data):
    """The footprints a `.PcbLib` lists, in order."""
    return _library_data(_tree(data)["Library"]["Data"])[1]


def _pads(footprint):
    """The pad designators of a footprint storage, in file order."""
    stream = footprint["Data"]
    at, pads = 4 + struct.unpack_from("<I", stream)[0], []
    while at < len(stream):
        kind, blocks = stream[at], []
        at += 1
        if kind not in _PRIMITIVE_BLOCKS:
            raise AltiumError(f"unknown primitive type {kind}")
        for _ in range(_PRIMITIVE_BLOCKS[kind]):
            size = struct.unpack_from("<I", stream, at)[0]
            blocks.append(stream[at + 4:at + 4 + size])
            at += 4 + size
        if kind == _PAD:
            pads.append(blocks[0][1:1 + blocks[0][0]])
    return pads


def _toc(data):
    """A ComponentParamsTOC Data stream: (its plain line, its UNICODE__ companions)."""
    text = data[4:4 + struct.unpack_from("<I", data)[0]].rstrip(b"\x00")
    if text.startswith(b"|UNICODE=EXISTS"):
        body = text[len(b"|UNICODE=EXISTS"):-len(b"|UNICODE=EXISTS")]
        at = body.find(b"|UNICODE__")
        return (body, b"") if at < 0 else (body[:at], body[at:])
    return text, b""


def _rename_footprint(footprint, old, new):
    footprint = dict(footprint)
    stream = footprint["Data"]
    size = struct.unpack_from("<I", stream)[0] & 0x00FFFFFF
    footprint["Data"] = _string_block(new) + stream[4 + size:]
    flags, payload = _blocks(footprint["Parameters"])[0]
    footprint["Parameters"] = _block(payload.replace(b"|PATTERN=" + old.encode() + b"|",
                                                     b"|PATTERN=" + new.encode() + b"|"), flags)
    return footprint


def merge_pcblib(libraries):
    """One `.PcbLib` from one-footprint ones (bytes each). Returns (bytes, renamed, notes):
    `renamed` maps a library's index to {old name: new} for `merge_schlib`, `notes` says
    what was renamed."""
    kept, names_pads, renamed, notes = [], {}, {}, []
    first = None
    for index, data in enumerate(libraries):
        tree = _tree(data)
        first = first or tree
        header, (name,) = _library_data(tree["Library"]["Data"])
        footprint = _component(tree, PCB_RESERVED)
        pads = _pads(footprint)
        final, n = name, 1
        while final in names_pads and names_pads[final] != pads:
            n += 1
            final = f"{name}_{n}"
        if final in names_pads:                 # the same footprint again
            if final != name:
                renamed[index] = {name: final}
            continue
        if final != name:
            renamed[index] = {name: final}
            footprint = _rename_footprint(footprint, name, final)
            notes.append(f"footprint {name}: pads differ between parts, written again as {final}")
        names_pads[final] = pads
        kept.append((final, name, header, footprint, tree["Library"]))
    if not kept:
        raise AltiumError("no footprints to merge")

    # The board header: the first library's, with a layer marked used where any library uses it.
    header = list(kept[0][2])
    for _, _, other, _, _ in kept[1:]:
        if len(other) == len(header):
            header = [(k, b"TRUE" if k.upper().endswith(b"USEDBYPRIMS") and v2 == b"TRUE" else v)
                      for (k, v), (_, v2) in zip(header, other)]
    lines, models, model_data, streams = [], 0, b"", {}
    for final, name, _, _, library in kept:
        line, companions = _toc(library["ComponentParamsTOC"]["Data"])
        if final != name:
            line = line.replace(b"Name=" + name.encode() + b"|", b"Name=" + final.encode() + b"|", 1)
        lines.append((line, companions))
        own = struct.unpack("<i", library["Models"]["Header"])[0]
        model_data += library["Models"]["Data"]
        for i in range(own):
            streams[str(models + i)] = library["Models"][str(i)]
        models += own
    toc = b"".join(line for line, _ in lines)
    if lines[-1][1]:
        toc = b"|UNICODE=EXISTS" + toc + lines[-1][1] + b"|UNICODE=EXISTS"
    toc += b"\x00"

    finals = [final for final, *_ in kept]
    library = dict(first["Library"])
    library.update({
        "Data": _text_block(header) + struct.pack("<I", len(kept)) + b"".join(_string_block(n) for n in finals),
        "Models": {"Header": struct.pack("<i", models), "Data": model_data, **streams},
        "ComponentParamsTOC": {"Header": struct.pack("<i", 1), "Data": struct.pack("<I", len(toc)) + toc},
    })
    tree = {"FileHeader": first["FileHeader"], "FileVersionInfo": first["FileVersionInfo"], "Library": library}
    keys = []
    for (final, _, _, footprint, _), storage in zip(kept, _storage_names(finals, PCB_RESERVED)):
        tree[storage] = footprint
        if storage != final:
            keys.append((final, storage))
    if keys:
        tree["SectionKeys"] = struct.pack("<i", len(keys)) + b"".join(
            _string_block(name) + _string_block(storage) for name, storage in keys)
    return write_cfb(tree), renamed, notes


def symbol_name(data):
    """The component a one-component `.SchLib` holds (its LibRef)."""
    return dict(_fields(_blocks(_tree(data)["FileHeader"])[0][1])).get(b"LibRef0", b"").decode("cp1252") or None


def merge(parts):
    """(schlib bytes, pcblib bytes, notes, links) from [(schlib bytes or None, pcblib bytes or None), ...].
    `links` is a (symbol, footprint) name pair per part, as the merged libraries name them."""
    footprints = [(i, pcb) for i, (_, pcb) in enumerate(parts) if pcb]
    pcblib, renamed, notes = (merge_pcblib([pcb for _, pcb in footprints]) if footprints else (None, {}, []))
    by_part = {footprints[k][0]: names for k, names in renamed.items()}
    symbols = [(i, sch) for i, (sch, _) in enumerate(parts) if sch]
    schlib = merge_schlib([sch for _, sch in symbols],
                          {k: by_part[i] for k, (i, _) in enumerate(symbols) if i in by_part}) if symbols else None
    links = []
    for i, (sch, pcb) in enumerate(parts):
        footprint = footprint_names(pcb)[0] if pcb else None
        links.append((symbol_name(sch) if sch else None, (by_part.get(i) or {}).get(footprint, footprint)))
    return schlib, pcblib, notes, links


# ----- CFB writer (main-api services/altium/cfb.py) ---------------------------------------

SECTOR, MINI_SECTOR, MINI_CUTOFF, ENTRY, HEADER_DIFAT = 512, 64, 4096, 128, 109
FREESECT, ENDOFCHAIN, FATSECT, DIFSECT, NOSTREAM = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFC, 0xFFFFFFFF
_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
_STORAGE, _STREAM, _ROOT = 1, 2, 5
_RED, _BLACK = 0, 1


def _key(name):
    units = name.upper().encode("utf-16-le")
    return len(name.encode("utf-16-le")), [units[i] | units[i + 1] << 8 for i in range(0, len(units), 2)]


def _pad(data, size):
    return data + bytes(-len(data) % size)


def _entries(tree):
    entries = [{"name": "Root Entry", "type": _ROOT, "color": _BLACK, "data": None}]

    def add(storage, owner):
        names = sorted(storage, key=_key)
        for a, b in zip(names, names[1:]):
            if _key(a) == _key(b):
                raise AltiumError(f"names differ only by case: {a!r}, {b!r}")
        ids = {}
        for name in names:
            if not name or len(name.encode("utf-16-le")) > 62 or set("/\\:!") & set(name):
                raise AltiumError(f"not a storage or stream name: {name!r}")
            value = storage[name]
            ids[name] = len(entries)
            entries.append({"name": name, "type": _STORAGE if isinstance(value, dict) else _STREAM,
                            "data": None if isinstance(value, dict) else bytes(value)})
        depth = max(len(names).bit_length() - 1, 0)

        def link(lo, hi, level):
            if lo >= hi:
                return NOSTREAM
            mid = (lo + hi) // 2
            entry = entries[ids[names[mid]]]
            entry["color"] = _RED if level and level == depth else _BLACK
            entry["left"] = link(lo, mid, level + 1)
            entry["right"] = link(mid + 1, hi, level + 1)
            return ids[names[mid]]

        entries[owner]["child"] = link(0, len(names), 0)
        for name in names:
            if isinstance(storage[name], dict):
                add(storage[name], ids[name])

    add(tree, 0)
    return entries


def _directory_entry(entry):
    name = entry["name"].encode("utf-16-le")
    return struct.pack("<64sHBBIII16sIQQIQ", name, len(name) + 2, entry["type"], entry["color"],
                       entry.get("left", NOSTREAM), entry.get("right", NOSTREAM), entry.get("child", NOSTREAM),
                       bytes(16), 0, 0, 0, entry.get("start", 0), entry.get("size", 0))


_UNUSED_ENTRY = struct.pack("<64sHBBIII16sIQQIQ", b"", 0, 0, 0, NOSTREAM, NOSTREAM, NOSTREAM, bytes(16), 0, 0, 0, 0, 0)


def write_cfb(tree):
    """The CFB file holding `tree`, a nested dict of `name -> bytes | dict`."""
    entries = _entries(tree)
    sectors, mini, minifat, chains = [], [], [], []
    for entry in entries[1:]:
        data = entry["data"]
        if entry["type"] != _STREAM:
            continue
        entry["size"] = len(data)
        if not data:
            entry["start"] = ENDOFCHAIN
        elif len(data) < MINI_CUTOFF:
            count = -(-len(data) // MINI_SECTOR)
            entry["start"] = len(minifat)
            minifat.extend(list(range(len(minifat) + 1, len(minifat) + count)) + [ENDOFCHAIN])
            mini.append(_pad(data, MINI_SECTOR))
        else:
            count = -(-len(data) // SECTOR)
            entry["start"] = len(sectors)
            chains.append((len(sectors), count))
            sectors.extend([None] * (count - 1))
            sectors.append(_pad(data, SECTOR))

    def place(data):
        count = len(data) // SECTOR
        if not count:
            return ENDOFCHAIN, 0
        start = len(sectors)
        chains.append((start, count))
        sectors.extend([None] * (count - 1))
        sectors.append(data)
        return start, count

    mini_stream = b"".join(mini)
    entries[0]["start"], _ = place(_pad(mini_stream, SECTOR))
    entries[0]["size"] = len(mini_stream)
    minifat += [FREESECT] * (-len(minifat) % (SECTOR // 4))
    minifat_start, minifat_count = place(struct.pack(f"<{len(minifat)}I", *minifat))
    directory = b"".join(_directory_entry(e) for e in entries)
    directory += _UNUSED_ENTRY * (-len(entries) % (SECTOR // ENTRY))
    directory_start, _ = place(directory)

    per_fat, per_difat = SECTOR // 4, SECTOR // 4 - 1
    body = len(sectors)
    fat_count = difat_count = 0
    while True:
        need_fat = -(-(body + fat_count + difat_count) // per_fat)
        need_difat = -(-max(need_fat - HEADER_DIFAT, 0) // per_difat)
        if (need_fat, need_difat) == (fat_count, difat_count):
            break
        fat_count, difat_count = need_fat, need_difat

    fat = [FREESECT] * (fat_count * per_fat)
    for start, count in chains:
        for i in range(count):
            fat[start + i] = start + i + 1 if i + 1 < count else ENDOFCHAIN
    fat_sectors = list(range(body, body + fat_count))
    difat_sectors = list(range(body + fat_count, body + fat_count + difat_count))
    for sector in fat_sectors:
        fat[sector] = FATSECT
    for sector in difat_sectors:
        fat[sector] = DIFSECT

    header = struct.pack("<8s16sHHHHH6sIIIIIIIII", _SIGNATURE, bytes(16), 0x3E, 3, 0xFFFE, 9, 6, bytes(6),
                         0, fat_count, directory_start, 0, MINI_CUTOFF, minifat_start, minifat_count,
                         difat_sectors[0] if difat_sectors else ENDOFCHAIN, difat_count)
    in_header = fat_sectors[:HEADER_DIFAT]
    header += struct.pack(f"<{HEADER_DIFAT}I", *in_header, *[FREESECT] * (HEADER_DIFAT - len(in_header)))
    out = [header]
    out.extend(s for s in sectors if s is not None)
    out.append(struct.pack(f"<{len(fat)}I", *fat))
    rest = fat_sectors[HEADER_DIFAT:]
    for i, sector in enumerate(difat_sectors):
        part = rest[i * per_difat:(i + 1) * per_difat]
        following = difat_sectors[i + 1] if i + 1 < len(difat_sectors) else ENDOFCHAIN
        out.append(struct.pack(f"<{per_difat}II", *part, *[FREESECT] * (per_difat - len(part)), following))
    return b"".join(out)
