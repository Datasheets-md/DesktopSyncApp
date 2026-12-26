"""The Altium library: per-part files from main-api (tests/fixtures/altium, written by its
services/altium for three dev parts) joined into datasheets.SchLib + datasheets.PcbLib."""
import io
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace

import olefile
import pytest

from datasheets_md import altium, library, sync
from datasheets_md.http import ApiError
from datasheets_md.repo import Repo

FIXTURES = Path(__file__).parent / "fixtures" / "altium"
CAPS = ("0402B473K250CT", "04026D104KAT2A")     # two parts on one footprint name
DIODE = "1N914BWT"


def part(pn):
    folder = FIXTURES / pn
    return (next(folder.glob("*.SchLib")).read_bytes(), next(folder.glob("*.PcbLib")).read_bytes())


def streams(data):
    ole = olefile.OleFileIO(io.BytesIO(data))
    return {"/".join(path): ole.openstream(path).read() for path in ole.listdir()}


def header(data):
    return dict(altium._fields(altium._blocks(streams(data)["FileHeader"])[0][1]))


def with_pad_renamed(pcblib, old, new):
    """The footprint of a one-footprint PcbLib with its first pad `old` renamed `new` (same length)."""
    tree = altium._tree(pcblib)
    footprint = altium._component(tree, altium.PCB_RESERVED)
    data = footprint["Data"]
    at = 4 + struct.unpack_from("<I", data)[0]          # past the name: the first primitive
    assert data[at] == altium._PAD and data[at + 5:at + 6 + len(old)] == bytes([len(old)]) + old.encode()
    footprint["Data"] = data[:at + 6] + new.encode() + data[at + 6 + len(old):]
    return altium.write_cfb(tree)


def footprint_link(component):
    """The footprint a component's record 45 names."""
    for flags, payload in altium._blocks(component["Data"]):
        fields = dict(altium._fields(payload)) if not flags else {}
        if fields.get(b"RECORD") == b"45":
            return fields[b"ModelName"].decode()


def test_each_part_keeps_its_component_and_one_footprint_per_name():
    parts = [part(pn) for pn in (*CAPS, DIODE)]
    schlib, pcblib, notes, _ = altium.merge(parts)
    assert notes == []
    merged, values = streams(schlib), header(schlib)
    assert values[b"CompCount"] == b"3"
    assert [values[f"LibRef{i}".encode()] for i in range(3)] == [b"0402B473K250CT_818c9411",
                                                                  b"04026D104KAT2A_4f83ec68", b"1N914BWT_1b7e7e2d"]
    weights = [int(header(sch)[b"Weight"]) - 1 for sch, _ in parts]
    assert values[b"Weight"] == str(sum(weights) + 1).encode()
    for sch, _ in parts:                         # every component's streams as written
        for path, data in streams(sch).items():
            if path not in ("FileHeader", "Storage"):
                assert merged[path] == data

    assert altium.footprint_names(pcblib) == ["fpr_capacitor-smd-c-0402-1005metric", "fpr_diode-smd-d-sod-523"]
    merged = streams(pcblib)
    assert struct.unpack("<i", merged["Library/Models/Header"])[0] == 2
    assert merged["Library/Models/0"] == streams(parts[0][1])["Library/Models/0"]
    assert merged["Library/Models/1"] == streams(parts[2][1])["Library/Models/0"]
    toc = merged["Library/ComponentParamsTOC/Data"]
    assert toc.count(b"\r\n") == 2 and b"Name=fpr_diode-smd-d-sod-523|" in toc


def test_a_footprint_name_with_other_pads_is_written_again_and_its_symbol_follows():
    (sch_a, pcb_a), (sch_b, pcb_b) = part(CAPS[0]), part(CAPS[1])
    schlib, pcblib, notes, _ = altium.merge([(sch_a, pcb_a), (sch_b, with_pad_renamed(pcb_b, "1", "A"))])
    name = "fpr_capacitor-smd-c-0402-1005metric"
    assert altium.footprint_names(pcblib) == [name, f"{name}_2"]
    assert notes == [f"footprint {name}: pads differ between parts, written again as {name}_2"]
    (renamed,) = [v for v in altium._tree(pcblib).values()
                  if isinstance(v, dict) and f"|PATTERN={name}_2|".encode() in v.get("Parameters", b"")]
    assert altium._pads(renamed)[0] == b"A"
    links = {key: footprint_link(component) for key, component in altium._tree(schlib).items()
             if isinstance(component, dict)}
    assert links == {"0402B473K250CT_818c9411": name, "04026D104KAT2A_4f83ec68": f"{name}_2"}


def test_the_merged_files_read_back_as_cfb():
    schlib, pcblib, _, _ = altium.merge([part(pn) for pn in (*CAPS, DIODE)])
    for data in (schlib, pcblib):
        assert data[:8] == bytes.fromhex("D0CF11E0A1B11AE1") and olefile.isOleFile(io.BytesIO(data))


class AltiumServer:
    """cad-library/files?ecad=altium and the file downloads it links."""

    def __init__(self, pns):
        self.server = "https://api.test"
        self.components = []
        self.files, self.parts, self.downloads = {}, [], []
        for pn in pns:
            folder = FIXTURES / pn
            entries = []
            for path in folder.iterdir():
                url = f"/api/v1/workspace/components/{pn}/cad/files/h-{pn}/{path.name}"
                self.files[f"{self.server}{url}"] = path.read_bytes()
                entries.append({"name": path.name, "url": url})
            self.parts.append({"uuid": pn, "part_number": pn, "files": entries,
                               "manifest": {"realization_hash": f"h-{pn}"}})

    def get(self, path, params=None, raw=False, **_):
        if path == "/workspace/components/":
            return {"components": self.components, "has_next": False}
        if path == "/workspace/cad-library/database/":
            raise ApiError("not found", 404)  # a server before #1325: the part files are the rows
        if path == "/workspace/cad-library/files/":
            assert params["ecad"] == "altium"
            return {"parts": self.parts, "total_count": len(self.parts), "has_next": False}
        self.downloads.append(path)
        return SimpleNamespace(content=self.files[path])


def test_build_writes_the_library_and_downloads_only_what_changed(tmp_path):
    server = AltiumServer((*CAPS, DIODE))
    out, cache = tmp_path / "library", tmp_path / "cache"
    result = library.build(server, str(out), formats=("altium",), sqlite=False, cache_dir=str(cache), say=print)
    assert set(result["files"]) == set(library.ALTIUM_FILES)
    assert (result["symbols"], result["footprints"]) == (3, 2)
    assert len(server.downloads) == 6
    first = (out / "datasheets.PcbLib").read_bytes()

    server.downloads.clear()
    server.parts = server.parts[:2]              # the diode left the workspace
    library.build(server, str(out), formats=("altium",), sqlite=False, cache_dir=str(cache), say=print)
    assert server.downloads == [] and (out / "datasheets.PcbLib").read_bytes() != first
    assert sorted(p.name for p in (cache / "altium").iterdir()) == sorted(f"h-{pn}" for pn in CAPS)


def test_the_database_names_each_parts_symbol_and_footprint_and_altium_gets_a_dblib(tmp_path):
    server = AltiumServer((*CAPS, DIODE))
    components = [library.read_component(f"part_number: {pn}\ncategory: {'Capacitors' if pn in CAPS else 'Diodes'}\n",
                                         "") for pn in (*CAPS, DIODE)]
    out = tmp_path / "library"
    result = library.build(server, str(out), components=components, formats=("altium",), sqlite=True,
                           cache_dir=str(tmp_path / "c"), say=print)
    assert library.DBLIB in result["files"]
    conn = sqlite3.connect(out / library.SQLITE)
    rows = conn.execute('SELECT IPN, "Library Ref", "Library Path", "Footprint Ref", "Footprint Path" '
                        'FROM Capacitors ORDER BY IPN').fetchall()
    assert rows == [("04026D104KAT2A", "04026D104KAT2A_4f83ec68", "datasheets.SchLib",
                     "fpr_capacitor-smd-c-0402-1005metric", "datasheets.PcbLib"),
                    ("0402B473K250CT", "0402B473K250CT_818c9411", "datasheets.SchLib",
                     "fpr_capacitor-smd-c-0402-1005metric", "datasheets.PcbLib")]
    dblib = (out / library.DBLIB).read_bytes().decode()
    assert f"Database={out / library.SQLITE};" in dblib
    assert "[Table1]\r\nSchemaName=\r\nTableName=Capacitors\r\n" in dblib and "TableName=Diodes" in dblib
    assert "UserWhereText=[IPN] = '{IPN}'" in dblib
    assert ("FieldName=Diodes.Footprint Ref|TableNameOnly=Diodes|FieldNameOnly=Footprint Ref|FieldType=1"
            "|ParameterName=[Footprint Ref]|") in dblib
    assert ("FieldName=Diodes.Value|TableNameOnly=Diodes|FieldNameOnly=Value|FieldType=1"
            "|ParameterName=Value|VisibleOnAdd=True|") in dblib
    assert "ParameterName=Comment|" not in dblib

    library.build(type("C", (), {"get": lambda *a, **k: {"parts": [], "has_next": False}})(), str(out),
                  formats=(), sqlite=True, say=lambda _: None)
    assert not (out / library.DBLIB).exists()


def test_a_server_without_altium_export_is_said(tmp_path):
    server = AltiumServer(CAPS)
    for p in server.parts:
        p["files"] = []
    with pytest.raises(library.ApiError, match="no Altium files"):
        library.build(server, str(tmp_path), formats=("altium",), sqlite=False, say=print)


def test_an_altium_workspace_clones_with_the_altium_library(server, tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "_workspace", lambda client, workspace_id: {"cad_tool": "altium"})
    sync.clone(server, "7", tmp_path / "wc")
    repo = Repo.find(tmp_path / "wc")
    assert (repo.config()["cad"], sync.library_formats(repo)) == ("workspace", ["altium"])
    assert repo.state["library_outputs"] == {"cad": ["altium"], "sqlite": True}
