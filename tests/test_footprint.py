"""`dsmd footprint`, `dsmd table`, `dsmd figure` (#1322): a land pattern drawn with letters only."""
import json

import pytest

from conftest import PATH, SHEET, jsonl
from datasheets_md import cli, footprint_view
from datasheets_md.repo import RepoError


def land(letter, name, review="unchecked", table=None, **values):
    return {"k": f"land:{letter}", "section": "land_pattern", "name": name, "symbol": letter,
            **(values or {"value": None}), "unit": "mm", **({"table": table} if table else {}),
            "review": review, "source": {"element_id": "t1"}}


LAND = {"usable": False, "reason": "its drawing prints letters only; give the pad width (X), ...", "keys": {},
        "pads": [], "figure": "15.1", "page": 15}


@pytest.fixture
def styles(server, monkeypatch):
    asked, get = [], server.get

    def fake(path, params=None, **kw):
        if path.endswith("/cad/footprint/style/"):
            asked.append(path)
            return {"calculation": {"source": "ipc", "land": LAND, "rows": []}}
        return get(path, params, **kw)
    monkeypatch.setattr(server, "get", fake)
    return asked


@pytest.fixture
def rel(repo):
    rel = f"{PATH}/parameters.jsonl"
    repo.put(rel, repo.read(repo.working(rel)) + jsonl(
        land("X", "Pad width", table="table L1 'untitled table, page 15' row X", nom=0.55),
        land("Y", "Pad length"), land("C1", "Row span")))
    return rel


def fill(repo, rel, letter, **values):
    rows = [json.loads(raw) for raw in repo.read(repo.working(rel)).splitlines()]
    for r in rows:
        if r.get("k") == f"land:{letter}":
            for column in ("value", "min", "nom", "max"):
                r.pop(column, None)
            r.update(values)
    repo.write(repo.working(rel), jsonl(*rows))


def test_footprint_lists_the_letters_the_needed_ones_and_the_local_edits(repo, server, rel, styles):
    done = footprint_view.footprint(repo, server, "SN74HC00N")
    assert styles == [f"/workspace/components/{repo.resolve('SN74HC00N')}/cad/footprint/style/"]
    assert done["source"] == "ipc" and done["needed"] == ["Y", "C1"] and done["edits"] == {}
    fill(repo, rel, "Y", nom=0.8)
    done = footprint_view.footprint(repo, server, "SN74HC00N")
    assert done["needed"] == ["C1"] and done["edits"] == {"Y": {"nom": 0.8}}
    text = "\n".join(footprint_view.summary(done))
    assert "calculated (IPC-7351B)" in text and "not usable (figure 15.1)" in text
    assert "land:X" in text and "nom 0.55" in text and "row X" in text
    assert "land:Y" in text and "(local, not pushed)" in text and "needed    C1" in text
    assert not server.pushes


def test_a_line_keyed_otherwise_is_refused(repo, server, rel, styles):
    repo.write(repo.working(rel), repo.read(repo.working(rel)) + jsonl({**land("Z", "Span"), "k": "pad:Z"}))
    with pytest.raises(RepoError, match="land:<letter>"):
        footprint_view.footprint(repo, server, "SN74HC00N")


def test_table_and_figure_print_the_cited_block(repo):
    sheet = f"{SHEET}/datasheet.md"
    repo.put(sheet, repo.read(repo.working(sheet)) + "{{para:p1}}\nSuggested Pad Layout\n\n"
             "{{table:t1 header_rows=1}}\n| Dimensions | Value (in mm) |\n| --- | --- |\n"
             "| {{row:r1 table=t1 idx=1}} Z | 3.20 |\n\n{{para:p2}}\nafter\n")
    table = footprint_view.block(repo, "SN74HC00N", "t1", "table")
    assert table["text"].startswith("{{table:t1") and "| 3.20 |" in table["text"] and "after" not in table["text"]
    assert footprint_view.block(repo, "SN74HC00N", "r1", "table")["id"] == "r1", "a row's id finds its table"
    figure = footprint_view.block(repo, "SN74HC00N", "ff44", "figure")
    assert figure["image"].endswith("images/ff44.png") and "Pinout" in figure["text"]
    with pytest.raises(RepoError, match="no"):
        footprint_view.block(repo, "SN74HC00N", "nope", "table")


def test_cli(repo, server, rel, styles, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_repo_client", lambda args: (repo, server))
    assert cli.main(["-C", str(repo.root), "footprint", "SN74HC00N"]) == 0
    assert "needed    Y, C1" in capsys.readouterr().out
    assert cli.main(["--json", "-C", str(repo.root), "figure", "SN74HC00N", "ff44"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "figure"
