"""dsmd.toml's `cad`: which CAD library library/ builds, "workspace" following the
workspace's CAD tool as set on the web."""
import sqlite3
import pytest

from datasheets_md import library, sync
from datasheets_md.http import ApiError


@pytest.mark.parametrize("old, cad", [
    ("kicad = true\naltium = false\n", "workspace"),
    ("kicad = true\n", "workspace"),
    ("kicad = false\naltium = true\n", "altium"),
    ("kicad = true\naltium = true\n", ["kicad", "altium"]),
    ("kicad = false\n", "none"),
])
def test_switches_from_before_2_9_2_read_as_the_choice(repo, old, cad):
    (repo.root / "dsmd.toml").write_text(f"[library]\n{old}sqlite = true\n")
    assert repo.config()["cad"] == cad


@pytest.mark.parametrize("cad", ["altium", "none", ["kicad", "altium"]])
def test_the_choice_is_written_and_read_back(repo, cad):
    repo.set_config(cad=cad)
    assert repo.config()["cad"] == cad and repo.config()["sqlite"] is True


@pytest.mark.parametrize("cad, tool, formats", [
    ("workspace", "altium", ["altium"]),
    ("workspace", "kicad", ["kicad"]),
    ("workspace", "concept_hdl", ["concept_hdl"]),
    ("workspace", "xpedition", ["kicad"]),         # not built
    ("workspace", None, ["kicad"]),
    ("none", "altium", []),
    (["altium", "kicad"], None, ["kicad", "altium"]),
    ("Altium", None, ["altium"]),
])
def test_the_formats_built(repo, cad, tool, formats):
    repo.set_config(cad=cad)
    repo.state["workspace_cad_tool"] = tool
    assert sync.library_formats(repo) == formats


def test_a_tool_changed_on_the_web_rebuilds_on_the_next_pull(repo, server, monkeypatch):
    assert not sync.library_missing(repo)
    built = []
    monkeypatch.setattr(sync, "_workspace", lambda client, workspace_id: {"cad_tool": "altium"})
    monkeypatch.setattr(library, "build", lambda client, out, formats, **kw: built.append(formats) or
                        {"files": {}, "components": 0, "tables": 0, "symbols": 0, "footprints": 0})
    said = []
    sync.pull(repo, server, say=said.append)
    assert built == [["altium"]] and "The workspace's CAD tool is now Altium" in said
    assert not sync.library_missing(repo)


def test_a_price_quantity_changed_on_the_web_rebuilds_on_the_next_pull(repo, server, monkeypatch):
    built, workspace = [], {"cad_price_quantity": 1000}
    monkeypatch.setattr(sync, "_workspace", lambda client, workspace_id: workspace)
    monkeypatch.setattr(library, "build", lambda client, out, formats, **kw: built.append(formats) or
                        {"files": {}, "components": 0, "tables": 0, "symbols": 0, "footprints": 0})
    sync.pull(repo, server, say=lambda _: None)
    assert not built
    workspace["cad_price_quantity"] = 100
    said = []
    sync.pull(repo, server, say=said.append)
    assert len(built) == 1 and "Library prices are now for 100 pcs" in said
    sync.pull(repo, server, say=lambda _: None)
    assert len(built) == 1


def test_a_library_from_2_9_1_is_not_rebuilt_for_the_new_setting(repo):
    repo.state["library_outputs"] = {"kicad": True, "altium": False, "sqlite": True}
    repo.state["workspace_cad_tool"] = "kicad"
    assert not sync.library_missing(repo)


def test_a_library_from_before_2_9_1_is_kicad(repo):
    del repo.state["library_outputs"]
    assert not sync.library_missing(repo)
    repo.set_config(cad="altium")
    assert sync.library_missing(repo)


def test_switching_format_removes_the_other_ones_files(repo, tmp_path):
    out = repo.working("library")
    assert (out / library.DBL).exists()
    (out / "datasheets.SchLib").write_bytes(b"x")
    library.build(type("C", (), {"get": lambda *a, **k: {"parts": [], "has_next": False}})(), str(out),
                  formats=(), sqlite=True, say=lambda _: None)
    assert not (out / library.DBL).exists() and not (out / "datasheets.SchLib").exists()
    assert (out / library.SQLITE).exists()


class KicadServer:
    """cad-library/files (KiCad) whose footprint names its STEP `./R0805.step`, and the file it links."""
    server = "https://api.test"

    def __init__(self):
        self.downloads = []
        self.parts = [{"uuid": "u1", "part_number": "R1", "symbol_name": "R1", "kicad_sym": "",
                       "kicad_mod": '(footprint "R0805"\n(model "./R0805.step"))\n', "footprint_ref": "datasheets:R0805",
                       "manifest": {"realization_hash": "h1"},
                       "files": [{"name": "R0805.kicad_mod", "url": "/f/R0805.kicad_mod"},
                                 {"name": "R0805.step", "url": "/f/R0805.step"}]}]

    def get(self, path, params=None, raw=False, **_):
        if path == "/workspace/components/":
            return {"components": [], "has_next": False}
        if path == "/workspace/cad-library/database/":
            raise ApiError("not found", 404)
        if path == "/workspace/cad-library/files/":
            return {"parts": self.parts, "has_next": False}
        self.downloads.append(path)
        return type("R", (), {"content": b"ISO-10303-21;"})()


def test_the_footprints_step_model_is_written_next_to_it_and_cached(tmp_path):
    server, out, cache = KicadServer(), tmp_path / "library", tmp_path / "cache"
    result = library.build(server, str(out), sqlite=False, cache_dir=str(cache), say=lambda _: None)
    assert (out / "datasheets.pretty" / "R0805.step").read_bytes() == b"ISO-10303-21;"
    assert "datasheets.pretty/R0805.step" in result["files"]
    assert server.downloads == ["https://api.test/f/R0805.step"]
    library.build(server, str(out), sqlite=False, cache_dir=str(cache), say=lambda _: None)
    assert len(server.downloads) == 1 and (out / "datasheets.pretty" / "R0805.step").exists()


def test_each_category_table_carries_only_the_parameters_its_parts_fill(tmp_path):
    def part(pn, category, **params):
        return {"part_number": pn, "description": "", "kicad_symbol": "", "kicad_footprint": "", "manufacturer": "",
                "package": "", "category": category, "parameters": [{"key": k, "value": v} for k, v in params.items()]}
    components = [part("C1", "Capacitors", Capacitance="100 nF", Tolerance=""),
                  part("D1", "Diodes", Forward_Voltage="0.7 V")]
    columns = library.param_columns(components)
    path = tmp_path / library.SQLITE
    tables = library.write_sqlite(str(path), components, columns, {}, altium=True)
    assert tables == {"Capacitors": ["Capacitance"], "Diodes": ["Forward_Voltage"]}
    conn = sqlite3.connect(path)
    capacitor_columns = [row[1] for row in conn.execute('PRAGMA table_info("Capacitors")')]
    assert "Capacitance" in capacitor_columns and "Library Ref" in capacitor_columns
    assert "Forward_Voltage" not in capacitor_columns and "Tolerance" not in capacitor_columns
    dblib = library.dblib_document(tables, str(path))
    assert "FieldNameOnly=Capacitance|" in dblib and "FieldName=Capacitors.Forward_Voltage|" not in dblib
    dbl = library.dbl_document(tables)
    assert [f["column"] for f in dbl["libraries"][1]["fields"]][-1] == "Forward_Voltage"


class MappedServer:
    """workspace/cad-library/database/ under a CAD mapping: KiCad's and Altium's are `kicad` and `altium`."""
    server = "https://api.test"

    def __init__(self, altium_mapping=1):
        self.mappings = {"kicad": 1, "altium": altium_mapping}

    def get(self, path, params=None, **_):
        if path == "/workspace/cad-library/database/":
            ecad = params["ecad"]
            mapping = {"id": self.mappings[ecad], "name": f"m{self.mappings[ecad]}",
                       "tables": {"Resistors": ["Tolerance", "Price", "Stock"]}}
            table = "Resistors" if ecad == "kicad" or self.mappings["altium"] == 1 else "Passives"
            return {"mapping": mapping, "tables": mapping.pop("tables"), "has_next": False,
                    "parts": [{"part_number": "RC0603", "description": "10k 1%", "manufacturer": "Yageo",
                               "package": "0603", "table": table, "value": "10k",
                               "values": {"Stock": "900", "Price": "0.02", "Tolerance": "1%"}}]}
        if path == "/workspace/cad-library/files/":
            return {"parts": [], "has_next": False}
        raise ApiError("unexpected", 404)


def test_the_rows_come_from_the_server_under_the_cad_mapping(tmp_path):
    out = tmp_path / "library"
    result = library.build(MappedServer(), str(out), say=lambda _: None)
    assert result["tables"] == 1
    conn = sqlite3.connect(out / library.SQLITE)
    columns = [row[1] for row in conn.execute('PRAGMA table_info("Resistors")')]
    assert columns[-3:] == ["Tolerance", "Price", "Stock"]  # the mapping's order
    assert "Price_USD" not in columns
    value, stock = conn.execute('SELECT "Value", "Stock" FROM "Resistors"').fetchone()
    assert (value, stock) == ("10k", "900")


def test_altium_gets_its_own_database_only_under_another_mapping(tmp_path):
    out = tmp_path / "library"
    library.build(MappedServer(), str(out), formats=("kicad", "altium"), say=lambda _: None)
    assert not (out / library.ALTIUM_SQLITE).exists()
    library.build(MappedServer(altium_mapping=2), str(out), formats=("kicad", "altium"), say=lambda _: None)
    conn = sqlite3.connect(out / library.ALTIUM_SQLITE)
    assert [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")] == ["Passives"]


def test_a_parts_datasheet_is_its_link_in_altium_and_a_field_in_kicad(tmp_path):
    url = "https://datasheets.md/part/u1"

    def rows(client, *_args, **_kw):
        part = {"description": "", "manufacturer": "", "package": "", "table": "Resistors", "value": "", "values": {}}
        return {"mapping": None, "has_next": False,
                "parts": [{**part, "part_number": "R1", "datasheet": url}, {**part, "part_number": "R2"}]}
    components, _ = library.fetch_rows(type("C", (), {"get": rows})(), "altium", say=lambda _: None)
    path = tmp_path / library.SQLITE
    tables = library.write_sqlite(str(path), components, [], {}, altium=True)
    found = sqlite3.connect(path).execute(
        'SELECT IPN, Datasheet, ComponentLink1Description, ComponentLink1URL FROM Resistors ORDER BY IPN').fetchall()
    assert found == [("R1", url, "Datasheet", url), ("R2", "", "", "")]
    dblib = library.dblib_document(tables, str(path))
    for name in ("ComponentLink1Description", "ComponentLink1URL"):
        assert f"FieldName=Resistors.{name}|" in dblib and f"|ParameterName={name}|" in dblib
    library.write_sqlite(str(path), components, [], {})
    columns = [row[1] for row in sqlite3.connect(path).execute('PRAGMA table_info("Resistors")')]
    assert "Datasheet" in columns and "ComponentLink1URL" not in columns
