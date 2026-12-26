"""`dsmd package`: local package-line edits -> the server's stateless preview -> package.png."""
import json

import pytest
from PIL import Image

from conftest import PATH, jsonl
from datasheets_md import cli, package_view, sync
from datasheets_md.repo import RepoError


def line(key, name, symbol=None, review="unchecked", **values):
    return {"k": f"package:{key}", "section": "package_dimensions", "name": name,
            **({"symbol": symbol} if symbol else {}), **values, "review": review, "source": None}


def span(axis, a, b, prefer):
    return [{"axis": axis, "from": a, "to": b, "measures": "body", "terminals": [], "drag": None, "prefer": prefer}]


def geometry(width=3.0):
    """A two-row, four-terminal gull-wing package; `width` is the body's x extent."""
    terminals = [{"id": f"{side}:{i}", "group": side, "number": str(n), "pin": {"id": f"p{n}", "number": str(n), "name": f"P{n}"},
                  "kind": "gullwing", "side": side, "shape": "rect", "at": [x, y], "size": [0.5, 0.3],
                  "z": [0, 0.15], "reach": 2.4, "absent": False, "assumed": ["leadThickness"]}
                 for i, (side, n, x, y) in enumerate((("left", 1, -2.2, -0.4), ("left", 2, -2.2, 0.4),
                                                      ("right", 3, 2.2, 0.4), ("right", 4, 2.2, -0.4)))]
    dims = [
        {"key": "bodyWidth", "letter": "E1", "label": "Body width", "value": width, "nominal": width, "state": "read",
         "spans": span("x", [-width / 2, -1.5, 1], [width / 2, -1.5, 1], ["top"])},
        {"key": "height", "letter": "A", "label": "Height", "value": {"max": 1.1}, "nominal": 1.1, "state": "read",
         "spans": span("z", [1.5, 0, 0], [1.5, 0, 1.1], ["front", "side"])},
        {"key": "leadCount", "letter": "N", "label": "Lead count", "value": 4, "nominal": 4, "state": "read", "spans": []},
    ]
    return {"version": 1, "mode": "family", "pattern": "sop", "pattern_read": None, "level": "full",
            "body": {"shape": "box", "size": [width, 3.0], "z": [0.1, 1.1], "assumed": [], "source": "drawing"},
            "terminals": terminals, "dimensions": dims,
            "marks": [{"kind": "pin1", "at": [-2.2, -0.4], "terminal": "left:0", "placed": "terminal"}],
            "checks": [{"severity": "warning", "code": "SPAN_INSIDE_BODY", "message": "The lead span is not wider than the body."},
                       {"severity": "info", "code": "ASSUMED", "message": "assumed: leadThickness"}]}


@pytest.fixture
def previews(server, monkeypatch):
    """The preview endpoint: records each body, answers the geometry with bodyWidth as typed."""
    sent, post = [], server.post

    def fake(path, body=None, **kw):
        if path.endswith("/cad/package/preview/"):
            sent.append((path, body))
            width = (body or {}).get("housing", {}).get("bodyWidth", 3.0)
            return geometry(width if isinstance(width, (int, float)) else 3.0)
        return post(path, body, **kw)
    monkeypatch.setattr(server, "post", fake)
    return sent


@pytest.fixture
def rel(repo):
    rel = f"{PATH}/parameters.jsonl"
    repo.put(rel, repo.read(repo.working(rel)) + jsonl(line("pattern", "Package type", value="sop"),
                                                       line("bodyWidth", "Body width", "E1", value=3.0, unit="mm"),
                                                       line("height", "Height", "A", max=1.1, unit="mm")))
    return rel


def edit(repo, rel, key, shown=True, **values):
    rows = [json.loads(raw) for raw in repo.read(repo.working(rel)).splitlines()]
    for r in rows:
        if r.get("k") == f"package:{key}":
            for column in ("value", "min", "nom", "max", "shown"):
                r.pop(column, None)
            r.update(values)
            if not shown:
                r["shown"] = False
    repo.write(repo.working(rel), jsonl(*rows))


def test_unedited_part_previews_as_stored_and_draws_next_to_its_files(repo, server, rel, previews):
    done = package_view.draw(repo, server, "SN74HC00N")
    assert previews == [(f"/workspace/components/{repo.resolve('SN74HC00N')}/cad/package/preview/", {})]
    assert done["png"] == str(repo.working(f"{PATH}/package.png")) and done["edits"] == {}
    width, height = Image.open(done["png"]).size
    assert width >= 640 and height > 300
    assert any("SPAN_INSIDE_BODY" in c["code"] for c in done["checks"])
    assert sync.status(repo)["clean"]                   # the drawing is no tracked file


def test_local_edits_are_sent_as_the_push_would_store_them(repo, server, rel, previews):
    edit(repo, rel, "bodyWidth", value=2.5)
    edit(repo, rel, "height", min=0.9, max=1.2)
    done = package_view.draw(repo, server, "SN74HC00N")
    assert previews[-1][1] == {"mode": "family", "housing": {"bodyWidth": 2.5, "height": {"min": 0.9, "max": 1.2}}}
    assert {d["key"]: d["state"] for d in done["dimensions"]}["bodyWidth"] == "typed"
    assert not server.pushes                            # a preview, nothing stored
    package_view.draw(repo, server, "SN74HC00N", saved=True)
    assert previews[-1][1] == {}


def test_a_package_type_and_an_added_line_go_to_the_preview_as_a_push_sends_them(repo, server, rel, previews):
    edit(repo, rel, "pattern", value="oscillator")
    repo.write(repo.working(rel), repo.read(repo.working(rel)) + jsonl(line("pitch", "Pitch", "e", value=2.0)))
    done = package_view.draw(repo, server, "SN74HC00N")
    assert previews[-1][1] == {"mode": "family", "pattern": "oscillator", "housing": {"pitch": 2.0}}
    assert done["pattern"] == "oscillator" and done["edits"] == {"pitch": 2.0}
    edit(repo, rel, "pattern", value="")
    with pytest.raises(RepoError, match="names a package type"):
        package_view.draw(repo, server, "SN74HC00N")


def test_summary_lists_terminals_dimensions_and_open_checks():
    text = "\n".join(package_view.summary(geometry()))
    assert "terminals 4" in text and "#1    P1" in text and "at (-2.2, -0.4)" in text
    assert "E1    bodyWidth" in text and "max 1.1" in text
    assert "warning   The lead span" in text and "assumed: leadThickness" not in text


def test_cli_package(repo, server, rel, previews, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_repo_client", lambda args: (repo, server))
    edit(repo, rel, "bodyWidth", value=2.5)
    assert cli.main(["-C", str(repo.root), "package", "SN74HC00N"]) == 0
    out = capsys.readouterr().out
    assert "package.png" in out and "bodyWidth=2.5 (local, not pushed)" in out
    edit(repo, rel, "pattern", value="oscillator")
    assert cli.main(["-C", str(repo.root), "package", "SN74HC00N"]) == 0
    assert "pattern=oscillator, bodyWidth=2.5" in capsys.readouterr().out
    target = repo.root / "p.png"
    assert cli.main(["--json", "-C", str(repo.root), "package", "SN74HC00N", "--saved", "--out", str(target)]) == 0
    assert json.loads(capsys.readouterr().out)["edits"] == {} and target.is_file()


def test_removed_part_takes_its_drawing_along(repo, server, rel, previews):
    package_view.draw(repo, server, "SN74HC00N")
    uuid = repo.resolve("SN74HC00N")
    sync.restore(repo, rel)
    server.delete_part(uuid)
    sync.pull(repo, server)
    assert not repo.working(PATH).exists()


def test_a_hidden_line_and_an_own_dimension_go_to_the_preview_as_an_annotate_edit(repo, server, rel, previews):
    edit(repo, rel, "bodyWidth", value=3.0, shown=False)
    package_view.draw(repo, server, "SN74HC00N")
    assert previews[-1][1] == {"mode": "annotate", "hidden": ["bodyWidth"]}
    own = {"section": "package_drawing", "name": "S1", "role": "reference", "axis": "x", "side": "top",
           "from": "body min", "to": "body max", "review": "unchecked", "source": None}
    repo.write(repo.working(rel), repo.read(repo.working(rel)) + jsonl(own))
    package_view.draw(repo, server, "SN74HC00N")
    body = previews[-1][1]
    assert body["mode"] == "annotate" and body["hidden"] == ["bodyWidth"]
    assert body["constraints"]["dimensions"] == [{"id": "u1", "letter": "S1", "role": "reference", "axis": "x", "side": "top",
                                                  "a": {"item": "body", "at": "min"}, "b": {"item": "body", "at": "max"},
                                                  "value": None}]
    edit(repo, rel, "bodyWidth", value=2.5, shown=False)
    package_view.draw(repo, server, "SN74HC00N")
    assert previews[-1][1]["mode"] == "family" and previews[-1][1]["housing"] == {"bodyWidth": 2.5}
    assert previews[-1][1]["constraints"]["dimensions"][0]["letter"] == "S1"


def test_own_dimensions_are_drawn_marked_ref_and_hidden_ones_are_not(tmp_path):
    g = geometry()
    g["user_dimensions"] = [
        {"id": "u1", "key": "user:u1", "letter": "S1", "role": "reference", "axis": "x", "side": "top",
         "a": {"item": "body", "at": "min"}, "b": {"item": "body", "at": "max"},
         "from": [-1.5, 0, 0], "to": [1.5, 0, 0], "measured": 3.0, "value": 3.0, "hidden": False},
        {"id": "u2", "key": "user:u2", "letter": "S2", "role": "reference", "axis": "y", "side": "left",
         "a": {"item": "body", "at": "min"}, "b": {"item": "body", "at": "max"},
         "from": [0, -1.5, 0], "to": [0, 1.5, 0], "measured": 3.0, "value": 3.0, "hidden": True}]
    g["dimensions"][1]["hidden"] = True
    rows = package_view.own_rows(g)
    assert package_view._label(rows[0]) == "S1 3 REF"
    package_view.render(g, str(tmp_path / "p.png"), "own")
    text = "\n".join(package_view.summary(g))
    assert "S1    user:u1" in text and "reference  body min -> body max along x" in text
    assert "(hidden)" in text
