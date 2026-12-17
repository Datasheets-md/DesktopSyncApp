"""What the desktop app shows, from sync's reports: no Qt needed."""
from conftest import PATH, SHEET

from datasheets_md import sync
from datasheets_md.gui import model
from datasheets_md.repo import Repo


def test_changes_lists_every_changed_file_with_its_badge(repo):
    params = repo.working(f"{PATH}/parameters.jsonl")
    params.write_text(params.read_text().replace('"1.9"', '"2.1"'))
    repo.working(f"{PATH}/pins.csv").unlink()
    sheet = repo.working(f"{SHEET}/datasheet.md")
    sheet.write_text(sheet.read_text() + "more\n")
    rows = model.changes(sync.status(Repo.find(repo.root)))
    by_file = {r["file"]: r for r in rows}
    assert by_file["parameters.jsonl"]["badge"] == "mod"
    assert by_file["parameters.jsonl"]["part"] == "SN74HC00N"
    assert by_file["parameters.jsonl"]["uuid"]
    assert by_file["pins.csv"]["badge"] == "del"
    assert by_file["datasheet.md"]["part"] == "SN74HC00x_TI" and by_file["datasheet.md"]["uuid"] is None
    assert model.can_push(rows)


def test_a_conflict_blocks_the_push():
    rows = [{"state": "modified"}, {"state": "conflicted"}]
    assert not model.can_push(rows)
    assert not model.can_push([{"state": "generated"}])


def test_diff_rows_number_both_sides():
    text = ("--- a/x\n+++ b/x\n@@ -4,3 +4,3 @@ ## 7.5\n keep\n-old\n+new\n same\n"
            "\\ No newline at end of file\n")
    assert model.diff_rows(text) == [("hunk", "", "", "@@ -4,3 +4,3 @@ ## 7.5"), ("same", 4, 4, "keep"),
                                     ("del", 5, "", "old"), ("add", "", 5, "new"), ("same", 6, 6, "same")]


def test_initials_and_names():
    assert model.initials({"first_name": "Ada", "last_name": "Lovelace"}) == "AL"
    assert model.initials({"email": "dennis.y@example.com"}) == "DY"
    assert model.display_name({"email": "a@b.c"}) == "a@b.c"


def test_ago():
    assert model.ago(1000, now=1030) == "just now"
    assert model.ago(0, now=12 * 60) == "12 minutes ago"
    assert model.ago(0, now=3600) == "1 hour ago"


def test_web_origin():
    assert model.web_origin("https://api.datasheets.md") == "https://datasheets.md"
    assert model.web_origin("https://dev.example.net") == "https://dev.example.net"
    assert model.web_origin("https://api.x", "https://app.x/private/uuid/1") == "https://app.x"


def test_many_upstream_parts_make_one_notice_line():
    report = {"parts": [], "generated_edited": [], "upstream": [
        {"path": f"parts/F/P{i}", "rows": 3} for i in range(40)] + [{"path": "parts/F/Q", "rows": None}]}
    assert model.notices(report) == ["40 parts changed publicly; 120 rows wait for your decision."]
    assert model.upstream(report)[0] == ("P0", 3) and len(model.upstream(report)) == 40
