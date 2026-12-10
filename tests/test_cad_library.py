"""dsmd.toml's `cad`: which CAD library library/ builds, "workspace" following the
workspace's CAD tool as set on the web."""
import pytest

from datasheets_md import library, sync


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
    ("workspace", "concept_hdl", ["kicad"]),       # not built yet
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
    monkeypatch.setattr(sync, "_cad_tool", lambda client, workspace: "altium")
    monkeypatch.setattr(library, "build", lambda client, out, formats, **kw: built.append(formats) or
                        {"files": {}, "components": 0, "tables": 0, "symbols": 0, "footprints": 0})
    said = []
    sync.pull(repo, server, say=said.append)
    assert built == [["altium"]] and "The workspace's CAD tool is now Altium" in said
    assert not sync.library_missing(repo)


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
    library.build(type("C", (), {"get": lambda *a, **k: {"components": [], "has_next": False}})(), str(out),
                  formats=(), sqlite=True, say=lambda _: None)
    assert not (out / library.DBL).exists() and not (out / "datasheets.SchLib").exists()
    assert (out / library.SQLITE).exists()
