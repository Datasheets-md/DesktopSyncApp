"""Redmine #1240: a pull re-reads only the CAD of the parts that moved, and a pull with
nothing new builds nothing and says so."""
import json

from conftest import PART

from datasheets_md import library, sync


class CadServer:
    """cad-export over {uuid: part_number}; records which parts each call asked for."""
    server = "https://api.test"

    def __init__(self, parts):
        self.parts, self.asked, self.version = dict(parts), [], 1

    def get(self, path, params=None, **_):
        assert path == "/workspace/components/cad-export/"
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
