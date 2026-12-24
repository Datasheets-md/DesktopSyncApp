"""library/cadence/: cells, Allegro footprints with their STEP models, and the .ptf part table."""
import io
import zipfile
from types import SimpleNamespace

import pytest

from datasheets_md import cadence, library
from datasheets_md.http import ApiError


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buf.getvalue()


def _cell(name):
    prt = f"FILE_TYPE=LIBRARY_PARTS;\nprimitive '{name.upper()}';\n  body\n    PART_NAME='{name.upper()}';\n  end_body;\n"
    return _zip({f"{name}/chips/chips.prt": prt, f"{name}/sym_1/symbol.css": "C 0 0"})


class CadenceServer:
    server = "https://api.test"

    def __init__(self):
        self.files, self.parts, self.rows, self.downloads = {}, [], [], []

    def add(self, pn, cell, footprint, key="k1", drawing=True, **values):
        named = {f"{cell}.concept_hdl.zip": _cell(cell),
                 "fp.allegro.zip": _zip({f"{footprint.lower()}.dra": f"dra {key}", f"{footprint.lower()}.psm": b"psm",
                                         "r1x1.pad": b"pad", "readme.txt": "how to"} if drawing else {"build.scr": "x"}),
                 f"{footprint.lower()}.step": f"step {key}".encode()}
        entries = []
        for name, data in named.items():
            url = f"/api/v1/{pn}/{name}"
            self.files[self.server + url] = data
            entries.append({"name": name, "url": url})
        self.parts.append({"uuid": pn, "part_number": pn, "files": entries, "footprint_ref": footprint if drawing else "",
                           "footprint_key": key if drawing else None, "manifest": {"realization_hash": f"h-{pn}"}})
        self.rows.append({"part_number": pn, "description": "", "manufacturer": "ACME", "package": "0402",
                          "table": "Resistors", "value": "10 kΩ", "values": values})

    def get(self, path, params=None, raw=False, **_):
        if path == "/workspace/cad-library/database/":
            return {"parts": self.rows, "mapping": None, "has_next": False}
        if path == "/workspace/cad-library/files/":
            assert params["ecad"] == "concept_hdl"
            return {"parts": self.parts, "total_count": len(self.parts), "has_next": False}
        self.downloads.append(path)
        return SimpleNamespace(content=self.files[path])


def _build(server, tmp_path, formats=("concept_hdl",)):
    said = []
    result = library.build(server, str(tmp_path / "library"), formats=formats, sqlite=False,
                           cache_dir=str(tmp_path / "cache"), say=said.append)
    return result, tmp_path / "library" / "cadence", "\n".join(said)


def test_the_library_holds_the_cells_the_footprints_with_their_models_and_the_part_table(tmp_path):
    server = CadenceServer()
    server.add("RC-1", "res", "R0402", Tolerance="±1 %", Size="0402")
    server.add("RC-2", "res", "R0402", Tolerance="±5 %")
    server.add("U'1", "opamp", "SOT23")
    result, folder, _ = _build(server, tmp_path)
    assert (result["symbols"], result["footprints"]) == (2, 2)
    assert (folder / "cds.lib").read_text() == "DEFINE datasheets ./datasheets\n"
    assert (folder / "datasheets/res/chips/chips.prt").exists() and (folder / "datasheets/opamp/sym_1/symbol.css").exists()
    assert sorted(p.name for p in (folder / "footprints").iterdir()) == [
        "r0402.dra", "r0402.psm", "r0402.step", "r1x1.pad", "sot23.dra", "sot23.psm", "sot23.step"]
    assert (folder / "datasheets.ptf").read_text() == """FILE_TYPE = MULTI_PHYS_TABLE;

PART 'OPAMP'
:PART_NUMBER = JEDEC_TYPE | VALUE | MANUFACTURER | PACKAGE | CATEGORY;
 'U 1'(!) = 'SOT23' | '10 kOhm' | 'ACME' | '0402' | 'Resistors'
END_PART

PART 'RES'
:PART_NUMBER = JEDEC_TYPE | VALUE | MANUFACTURER | PACKAGE | CATEGORY | TOLERANCE | PARAM_SIZE;
 'RC-1'(~RC_1) = 'R0402' | '10 kOhm' | 'ACME' | '0402' | 'Resistors' | '+/-1 %' | '0402'
 'RC-2'(~RC_2) = 'R0402' | '10 kOhm' | 'ACME' | '0402' | 'Resistors' | '+/-5 %' | ''
END_PART

END.
"""
    assert {"cadence/cds.lib", "cadence/datasheets.ptf", "cadence/footprints/r0402.dra"} <= set(result["files"])


def test_a_second_build_downloads_nothing_rewrites_nothing_and_drops_a_part_that_left(tmp_path):
    server = CadenceServer()
    server.add("RC-1", "res", "R0402")
    server.add("U1", "opamp", "SOT23")
    _, folder, _ = _build(server, tmp_path)
    before = (folder / "footprints/r0402.dra").stat().st_mtime_ns
    server.downloads.clear()
    server.parts.pop()
    _build(server, tmp_path)
    assert server.downloads == [] and (folder / "footprints/r0402.dra").stat().st_mtime_ns == before
    assert not (folder / "datasheets/opamp").exists() and not (folder / "footprints/sot23.dra").exists()
    _build(server, tmp_path, formats=())
    assert not folder.exists()


def test_a_footprint_that_is_not_the_parts_own_is_never_named(tmp_path):
    server = CadenceServer()
    server.add("A", "a", "SOT23", key="k1")
    server.add("B", "b", "SOT23", key="k2")
    server.add("C", "c", "QFN", drawing=False)
    _, folder, said = _build(server, tmp_path)
    assert (folder / "footprints/sot23.dra").read_text() == "dra k1"
    assert (folder / "footprints/sot23.step").read_text() == "step k1"
    table = (folder / "datasheets.ptf").read_text()
    assert " 'A'(!) = 'SOT23' |" in table and "'QFN'" not in table
    assert "'B'(!) = '10 kOhm'" in table and "'C'(!) = '10 kOhm'" in table
    assert "with other pads" in said and ": B" in said and "build scripts): C" in said


@pytest.mark.parametrize("name", ["../x", "/etc/x", "a/../../x", "C:x", "a\\..\\x"])
def test_an_archive_that_leaves_its_folder_is_refused(name):
    with pytest.raises(ApiError, match="unexpected path"):
        cadence.members(_zip({name: "x"}))


def test_a_server_without_cadence_export_is_said(tmp_path):
    server = CadenceServer()
    real = server.get

    def get(path, **kw):
        if path == "/workspace/cad-library/files/":
            raise ApiError("bad ecad", 400)
        return real(path, **kw)
    server.get = get
    with pytest.raises(ApiError, match="does not export Cadence"):
        _build(server, tmp_path)


def test_a_server_whose_rows_know_no_cadence_is_said(tmp_path):
    class Older(CadenceServer):
        def get(self, path, params=None, raw=False, **_):
            raise ApiError("ecad must be kicad or altium.", 400)
    with pytest.raises(ApiError, match="does not export Cadence"):
        _build(Older(), tmp_path)


def test_both_ohm_characters_reach_the_part_table():
    assert cadence.text_of("10 \u2126") == cadence.text_of("10 \u03a9") == "10 Ohm"
