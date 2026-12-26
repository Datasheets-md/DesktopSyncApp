"""A PDF put in a family's documents/ folder is a document once pushed; removing its folder removes it."""
import shutil

import pytest
from conftest import SHEET

from datasheets_md import cli, sync
from datasheets_md.gui import model
from datasheets_md.http import ApiError

DOCS = f"{SHEET}/documents"
OUTLINE = f"{DOCS}/outline"


def drop(repo, rel, data=b"%PDF-1.7 outline"):
    path = repo.working(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def documents(repo):
    return {d["path"]: d["state"] for d in sync.status(repo)["documents"]}


def add(repo, server, rel=f"{DOCS}/outline.pdf"):
    drop(repo, rel)
    sync.push(repo, server, "add")
    server.digitised("up-1")
    return sync.pull(repo, server)


@pytest.mark.parametrize("rel", [f"{DOCS}/outline.pdf", f"{OUTLINE}/outline.pdf", f"{DOCS}/my note/outline.PDF"])
def test_a_dropped_pdf_is_pushed_and_comes_back_as_a_document(repo, server, rel):
    drop(repo, rel)
    assert documents(repo) == {rel: "new"} and not sync.status(repo)["clean"]
    assert sync.diff(repo) == f"Binary files /dev/null and b/{rel} differ\n"
    result = sync.push(repo, server, "add")
    assert result["applied"] == [{"path": rel, "errors": [], "document": "uploaded"}] and not result["rejected"]
    assert list(server.stored.values()) == [b"%PDF-1.7 outline"]
    assert documents(repo) == {rel: "digitising"} and sync.status(repo)["clean"]
    sync.push(repo, server, "again")
    sync.pull(repo, server)
    assert len(server.attached) == 1 and repo.working(rel).exists()        # nothing to do until it has text
    server.digitised("up-1")
    sync.pull(repo, server)
    assert repo.read(repo.working(f"{OUTLINE}/datasheet.md")).endswith("Outline\n")
    held = sorted(p.relative_to(repo.working(DOCS)).as_posix() for p in repo.working(DOCS).rglob("*") if p.is_file())
    assert held == ["outline/datasheet.md", "outline/images/aa.png", "outline/outline.pdf"]
    assert documents(repo) == {} and sync.status(repo)["clean"]


def test_several_at_once_and_one_refused(repo, server):
    drop(repo, f"{DOCS}/a.pdf")
    drop(repo, f"{DOCS}/b.pdf", b"<html>not found</html>")
    drop(repo, "parts/Gone_TI/documents/c.pdf")
    result = sync.push(repo, server, "add")
    assert [r["path"] for r in result["applied"]] == [f"{DOCS}/a.pdf"]
    errors = {r["path"]: r["errors"][0]["error"] for r in result["rejected"]}
    assert errors[f"{DOCS}/b.pdf"] == "not a PDF" and "not a family" in errors["parts/Gone_TI/documents/c.pdf"]
    assert documents(repo)[f"{DOCS}/b.pdf"] == "new"


def test_without_pdfs_kept_the_dropped_file_goes_once_digitised(repo, server):
    repo.set_config(pdf=False)
    add(repo, server)
    assert not list(repo.working(DOCS).rglob("*.pdf")) and documents(repo) == {}
    assert repo.working(f"{OUTLINE}/datasheet.md").exists()


def test_a_failed_document_says_why_and_can_be_removed(repo, server):
    rel = f"{DOCS}/outline.pdf"
    drop(repo, rel)
    sync.push(repo, server, "add")
    server.pending["up-1"].update(status="failed", error="it has 900 pages")
    assert "it has 900 pages" in sync.pull(repo, server)["warnings"][0]
    assert documents(repo) == {rel: "failed"}
    repo.working(rel).unlink()
    assert documents(repo) == {rel: "deleted"}
    assert sync.push(repo, server, "drop")["applied"][0]["document"] == "removed"
    assert server.removed == ["up-1"] and documents(repo) == {}


def test_an_upload_the_server_dropped_goes_here_too(repo, server):
    drop(repo, f"{DOCS}/outline.pdf")
    sync.push(repo, server, "add")
    server.pending.clear()
    assert "already holds" in sync.pull(repo, server)["warnings"][0]
    assert not repo.working(DOCS).exists() and documents(repo) == {}


def test_removing_the_folder_removes_the_document(repo, server):
    add(repo, server)
    shutil.rmtree(repo.working(OUTLINE))
    assert documents(repo) == {OUTLINE: "deleted"} and sync.status(repo)["datasheets"] == []
    sync.restore(repo, OUTLINE)
    assert sync.status(repo)["clean"]
    sync.pull(repo, server)
    assert repo.working(f"{OUTLINE}/images/aa.png").exists() and repo.working(f"{OUTLINE}/outline.pdf").exists()
    shutil.rmtree(repo.working(OUTLINE))
    assert sync.push(repo, server, "drop")["applied"] == [{"path": OUTLINE, "errors": [], "document": "removed"}]
    assert server.removed == ["up-1"] and sync.status(repo)["clean"]
    sync.pull(repo, server)
    assert not repo.working(OUTLINE).exists()


def test_a_public_document_is_not_removed(repo, server):
    add(repo, server)
    server.datasheets[OUTLINE]["public"] = True
    shutil.rmtree(repo.working(OUTLINE))
    assert "public library" in sync.push(repo, server, "drop")["rejected"][0]["errors"][0]["error"]
    assert documents(repo) == {OUTLINE: "deleted"}


def test_a_missing_family_folder_removes_no_document(repo, server):
    add(repo, server)
    shutil.rmtree(repo.working(SHEET))
    assert documents(repo) == {}
    with pytest.raises(sync.PushRefused):
        sync.push(repo, server, "x")
    assert server.removed == []


def test_a_failed_upload_stays_new(repo, server, monkeypatch):
    def fail(*_):
        raise ApiError("the upload failed: HTTP 503", 503)
    monkeypatch.setattr(server, "put_file", fail)
    drop(repo, f"{DOCS}/outline.pdf")
    assert sync.push(repo, server, "add")["rejected"][0]["errors"][0]["error"].endswith("503")
    assert documents(repo) == {f"{DOCS}/outline.pdf": "new"}


def test_status_line_and_desktop_rows(repo, server, capsys):
    drop(repo, f"{DOCS}/outline.pdf")
    assert cli.main(["-C", str(repo.root), "status"]) == 0
    assert f"new                    {DOCS}/outline.pdf" in capsys.readouterr().out
    rows = model.changes(sync.status(repo))
    assert [(r["part"], r["file"], r["badge"]) for r in rows] == [("SN74HC00x_TI", "outline.pdf", "add")]
    assert model.can_push(rows)
    sync.push(repo, server, "add")
    assert not model.can_push(model.changes(sync.status(repo)))
