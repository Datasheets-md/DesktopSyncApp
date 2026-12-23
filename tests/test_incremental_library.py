"""Redmine #1240: a pull re-reads only the CAD of the parts that moved, and a pull with
nothing new builds nothing and says so. #1329: the SQLite comes from the pulled part files."""
import json
import sqlite3

from conftest import PART, jsonl, row

from datasheets_md import library, sync


class CadServer:
    """cad-library/files over {uuid: part_number}; records which parts each call asked for."""
    server = "https://api.test"

    def __init__(self, parts):
        self.parts, self.asked, self.version = dict(parts), [], 1

    def get(self, path, params=None, **_):
        assert path == "/workspace/cad-library/files/"
        wanted = params["parts"].split(",") if "parts" in params else sorted(self.parts)
        self.asked.append(params.get("parts"))
        return {"parts": [{"uuid": u, "part_number": self.parts[u], "kicad_sym": f"v{self.version}"}
                          for u in wanted if u in self.parts], "has_next": False}


def entries(server, cache, delta):
    return [(p["part_number"], p["kicad_sym"]) for p in library.cad_entries(server, str(cache), "kicad", delta,
                                                                             say=lambda _: None)]


def test_only_the_changed_parts_are_read_again(tmp_path):
    server = CadServer({"a": "R2", "b": "R1", "c": "C1"})
    delta = {"epoch": "e1", "changed": [], "gone": []}
    assert entries(server, tmp_path, delta) == [("C1", "v1"), ("R1", "v1"), ("R2", "v1")]
    assert server.asked == [None]                              # no cache yet: every part

    server.version = 2
    server.parts["d"] = "D1"
    del server.parts["c"]
    got = entries(server, tmp_path, {"epoch": "e1", "changed": ["a", "d"], "gone": ["c"]})
    assert server.asked[-1] == "a,d"
    assert got == [("D1", "v2"), ("R1", "v1"), ("R2", "v2")]   # b kept, c dropped, in part-number order

    entries(server, tmp_path, {"epoch": "e2", "changed": [], "gone": []})
    assert server.asked[-1] is None                            # a style or writer change: every part
    entries(server, tmp_path, {"epoch": "e2", "changed": None, "gone": []})
    assert server.asked[-1] is None                            # `dsmd pull --library`


def test_a_pull_with_nothing_new_is_up_to_date_and_builds_nothing(repo, server, monkeypatch):
    built = []
    monkeypatch.setattr(library, "build", lambda client, out, **kw: built.append(kw["delta"]) or
                        {"files": {}, "components": 0, "tables": 0, "symbols": 0, "footprints": 0})
    report = sync.pull(repo, server)
    assert report["up_to_date"] and not report["library_built"] and built == []


def test_a_part_that_moved_rebuilds_with_only_its_cad(tmp_path, server, monkeypatch):
    server.incremental = True
    repo = sync.Repo.find(sync.clone(server, "7", tmp_path / "wc")["root"])
    built = []
    monkeypatch.setattr(library, "build", lambda client, out, **kw: built.append(kw["delta"]) or
                        {"files": {}, "components": 0, "tables": 0, "symbols": 0, "footprints": 0})
    server.touch(PART)                  # a new revision with the same files (a datasheet link, say)
    report = sync.pull(repo, server)
    assert not report["up_to_date"] and built == [{"epoch": "e1", "changed": [PART], "gone": []}]
    assert "library_dirty" not in repo.state

    server.cad_epoch = "e2"             # a style or mapping edit on the web
    sync.pull(repo, server)
    assert built[-1] == {"epoch": "e2", "changed": [], "gone": []}
    assert sync.pull(repo, server)["up_to_date"]


def test_a_failed_build_keeps_the_parts_for_the_next_pull(tmp_path, server, monkeypatch):
    server.incremental = True
    repo = sync.Repo.find(sync.clone(server, "7", tmp_path / "wc")["root"])

    def fail(client, out, **kw):
        raise library.ApiError("down", 504)
    monkeypatch.setattr(library, "build", fail)
    server.touch(PART)
    assert sync.pull(repo, server)["library_error"]
    assert repo.state["library_dirty"] == {"changed": [PART], "gone": []}
    built = []
    monkeypatch.setattr(library, "build", lambda client, out, **kw: built.append(kw["delta"]) or
                        {"files": {}, "components": 0, "tables": 0, "symbols": 0, "footprints": 0})
    sync.pull(repo, server)
    assert built == [{"epoch": "e1", "changed": [PART], "gone": []}]
    json.dumps(repo.state)              # the state stays JSON


def test_the_sqlite_is_built_from_the_pulled_part_files(tmp_path, server):
    # The fake server has no parts list: a build that asked for one would fail.
    server.incremental = True
    files = server.parts[PART]["files"]
    files["part.yaml"] = "uuid: x\npart_number: SN74HC00N\nmanufacturer: TI\ncategory: Logic\ndescription: Quad NAND\n"
    files["parameters.jsonl"] = jsonl(row("a1", "VOH", "1.9"), row("p1", "Package / Case", "DIP-14", section="package"),
                                      row("cad:pin_map", "Pin map", None, section="cad_review"))
    repo = sync.Repo.find(sync.clone(server, "7", tmp_path / "wc")["root"])

    def logic():
        conn = sqlite3.connect(repo.working("library") / library.SQLITE)
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM Logic")]
    [part] = logic()
    assert (part["IPN"], part["Description"], part["Manufacturer"], part["Package"], part["VOH"]) == \
        ("SN74HC00N", "Quad NAND", "TI", "DIP-14", "1.9")
    assert "Pin map" not in part                               # the CAD review is not a parameter

    files["parameters.jsonl"] = jsonl(row("a1", "VOH", "2.1"))
    server.touch(PART)
    assert sync.pull(repo, server)["library_built"]
    assert logic()[0]["VOH"] == "2.1"
