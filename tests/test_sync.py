import json

import pytest
from conftest import PART, PATH, SHEET, etag, jsonl, row

from datasheets_md import cli, sync
from datasheets_md.repo import Repo, RepoError


def states(repo):
    return {f["path"]: f["state"] for p in sync.status(repo)["parts"] for f in p["files"]}


def test_clone_writes_working_base_state(repo, server):
    for name, text in server.parts[PART]["files"].items():
        rel = f"{PATH}/{name}"
        assert repo.read(repo.working(rel)) == text == repo.read(repo.base(rel))
        assert repo.parts()[PART]["files"][name] == etag(text)
    assert repo.read(repo.working("settings/mappings/1-default.yaml")) == "name: default\n"
    assert (repo.root / ".gitignore").read_text() == ".dsmd/\n"
    assert repo.config() == {"markdown": True, "pdf": True, "cad": "workspace", "sqlite": True}
    assert repo.working(f"{SHEET}/sn74hc00.pdf").read_bytes() == b"%PDF-1"
    assert (repo.root / "library" / "datasheets.sqlite").exists()
    assert sync.status(repo)["clean"]


def test_state_round_trip(repo):
    repo.state["parts"][PART]["files"]["x"] = "R1:abc"
    repo.save()
    again = Repo.find(repo.root / "parts")
    assert again.state == repo.state


def test_lock_refuses_a_second_writer(repo):
    with repo.lock():
        with pytest.raises(RepoError):
            with Repo.find(repo.root).lock():
                pass
    (repo.dot / "lock").write_text("999999999")          # a dead pid is taken over
    with repo.lock():
        pass


def test_status_classification(repo):
    repo.write(repo.working(f"{PATH}/parameters.jsonl"), "{}\n")
    repo.write(repo.working(f"{PATH}/part.yaml"), "uuid: changed\n")
    repo.write(repo.working(f"{PATH}/pins.csv"), "<<<<<<< local\n=======\n>>>>>>> server\n")
    repo.working(f"{PATH}/cad.yaml").unlink()
    repo.write(repo.working("parts/X/Y/notes.txt"), "mine")
    repo.write(repo.working("library/sym-lib-table"), "edited")
    report = sync.status(repo)
    assert states(repo) == {f"{PATH}/parameters.jsonl": "modified", f"{PATH}/part.yaml": "read-only-edited",
                            f"{PATH}/pins.csv": "conflicted", f"{PATH}/cad.yaml": "deleted"}
    assert report["untracked"] == ["parts/X/Y"]
    assert report["generated_edited"] == ["library/sym-lib-table"]


def test_diff_and_restore(repo):
    rel = f"{PATH}/parameters.jsonl"
    repo.write(repo.working(rel), repo.read(repo.working(rel)).replace('"1.9"', '"2.0"'))
    text = sync.diff(repo, "SN74HC00N")
    assert '-{"k":"a1"' in text and '+{"k":"a1"' in text
    assert sync.restore(repo, PATH) == [rel]
    assert sync.diff(repo) == ""


def test_push_applies_and_takes_the_server_version(repo, server):
    rel = f"{PATH}/parameters.jsonl"
    edited = repo.read(repo.working(rel)).replace('"1.9"', '"2.0"')
    repo.write(repo.working(rel), edited)
    result = sync.push(repo, server, "fix VOH")
    assert [r["path"] for r in result["applied"]] == [PATH]
    sent = server.pushes[0]["parts"][0]
    assert sent["uuid"] == PART and list(sent["files"]) == ["parameters.jsonl"]
    assert sent["files"]["parameters.jsonl"]["base_etag"] != etag(edited)
    assert repo.read(repo.base(rel)) == edited and repo.parts()[PART]["files"]["parameters.jsonl"] == etag(edited)
    assert sync.status(repo)["clean"]


def test_settings_are_editable_and_pushed_first(repo, server):
    rel = "settings/mappings/1-default.yaml"
    repo.write(repo.working(rel), "name: default\ncustom_categories: [Gate drivers]\n")
    assert sync.status(repo)["settings"] == [{"path": rel, "state": "modified"}]
    result = sync.push(repo, server, "add a category")
    assert result["applied"] == [{"path": rel, "errors": []}]
    sent = server.pushes[0]
    assert sent["parts"] == [] and list(sent["settings"]) == [rel]
    assert server.settings[rel] == repo.read(repo.base(rel))
    assert sync.status(repo)["clean"]


def test_every_listed_mapping_is_pulled_and_editable(repo, server):
    rel = "settings/mappings/9-intel-key-only.yaml"
    server.settings[rel] = "name: Intel (Key only)\nactive_for: [kicad_export]\n"
    sync.pull(repo, server)
    assert "kicad_export" in repo.read(repo.working(rel))
    repo.write(repo.working(rel), "name: Intel (Key only)\nactive_for: [kicad_export]\ncustom_units: []\n")
    assert sync.status(repo)["settings"] == [{"path": rel, "state": "modified"}]
    assert sync.push(repo, server, "edit")["applied"] == [{"path": rel, "errors": []}]
    assert list(server.pushes[0]["settings"]) == [rel]


def test_setting_gone_from_server_is_removed_unless_edited(repo, server):
    clean, edited = "settings/mappings/1-default.yaml", "settings/mapping.yaml"
    server.settings[edited] = "name: old layout\n"
    sync.pull(repo, server)
    repo.write(repo.working(edited), "name: old layout\ncustom_units: []\n")
    del server.settings[clean], server.settings[edited]
    report = sync.pull(repo, server)
    assert not repo.working(clean).exists() and not repo.working(edited).exists()
    assert "custom_units" in repo.read(repo.working(edited + ".local"))
    assert edited in report["warnings"][0] and "local edits" in report["warnings"][0]
    assert not ({clean, edited} & set(repo.state["settings"]))
    assert sync.status(repo)["settings"] == []


def test_new_mapping_file_is_pushed_and_takes_the_servers_name(repo, server):
    rel, served = "settings/mappings/mine.yaml", "settings/mappings/2-mine.yaml"
    repo.write(repo.working(rel), "name: Mine\n")
    assert sync.status(repo)["settings"] == [{"path": rel, "state": "new"}]
    assert "+name: Mine" in sync.diff(repo)
    assert sync.push(repo, server, "add")["applied"] == [{"path": rel, "errors": []}]
    assert server.pushes[0]["settings"][rel] == {"base_etag": None, "content": "name: Mine\n"}
    assert not repo.working(rel).exists() and repo.read(repo.working(served)) == "name: Mine\n"
    assert served in repo.state["settings"] and rel not in repo.state["settings"]
    assert sync.status(repo)["clean"]


def test_deleting_a_mapping_file_deletes_on_push_and_restore_undoes_it(repo, server):
    rel = "settings/mappings/9-old.yaml"
    server.settings[rel] = "name: Old\n"
    sync.pull(repo, server)
    repo.working(rel).unlink()
    assert sync.status(repo)["settings"] == [{"path": rel, "state": "deleted"}]
    sync.restore(repo, rel)
    assert sync.status(repo)["clean"]
    repo.working(rel).unlink()
    assert sync.push(repo, server, "drop")["applied"] == [{"path": rel, "errors": []}]
    assert server.pushes[0]["settings"][rel]["delete"] is True and rel not in server.settings
    assert rel not in repo.state["settings"] and sync.status(repo)["clean"]


def test_deleting_the_symbol_style_sends_nothing(repo, server):
    repo.working("settings/symbol_style.yaml").unlink()
    sync.push(repo, server, "nothing")
    assert server.pushes == []


def test_rejected_new_mapping_stays_new(repo, server, monkeypatch):
    rel = "settings/mappings/bad.yaml"
    repo.write(repo.working(rel), "description: no name\n")
    monkeypatch.setattr(server, "post", lambda path, body=None, **_: {"parts": [], "settings": [
        {"path": rel, "status": "rejected", "errors": [{"file": rel, "error": "a new mapping needs a name"}], "files": {}}]})
    assert sync.push(repo, server, "add")["rejected"][0]["path"] == rel
    assert repo.working(rel).exists()
    assert sync.status(repo)["settings"] == [{"path": rel, "state": "new"}]


def test_a_kept_edit_of_a_gone_mapping_does_not_read_as_new(repo, server):
    rel = "settings/mappings/9-old.yaml"
    server.settings[rel] = "name: Old\n"
    sync.pull(repo, server)
    repo.write(repo.working(rel), "name: Old\ncustom_units: []\n")
    del server.settings[rel]
    sync.pull(repo, server)
    assert sync.status(repo)["settings"] == []


def test_push_of_a_rename_moves_the_file(repo, server, monkeypatch):
    old, new = "settings/mappings/1-default.yaml", "settings/mappings/1-renamed.yaml"
    repo.write(repo.working(old), "name: renamed\n")
    real_post = server.post

    def post(path, body=None, **kwargs):
        response = real_post(path, body, **kwargs)
        if path.endswith("/push/"):
            server.settings[new] = server.settings.pop(old)
            for outcome in response["settings"]:
                outcome["files"] = {new: outcome["files"][old]}
        return response
    monkeypatch.setattr(server, "post", post)
    sync.push(repo, server, "rename")
    assert not repo.working(old).exists() and repo.read(repo.working(new)) == "name: renamed\n"
    assert list(repo.state["settings"]).count(new) == 1 and old not in repo.state["settings"]
    assert sync.status(repo)["clean"]


def test_settings_merge_by_key_on_pull(repo, server):
    rel = "settings/symbol_style.yaml"
    repo.write(repo.working(rel), "style: {}\nreference_designators: {ICs: U}\n")
    server.settings[rel] = "style: {pin_length: 2}\n"
    report = sync.pull(repo, server)
    assert report["conflicts"] == [] and report["merged"] == [rel]
    text = repo.read(repo.working(rel))
    assert "pin_length: 2" in text and "ICs: U" in text


    repo.write(repo.working(f"{PATH}/part.yaml"), "mine\n")
    repo.write(repo.working(f"{PATH}/datasheet.md"), "mine\n")
    repo.write(repo.working(f"{PATH}/pins.csv"), "changed\n")
    with pytest.raises(sync.PushRefused):
        sync.push(repo, server, "x")
    assert server.pushes == []


def test_push_reports_stale_and_rejected(repo, server):
    rel = f"{PATH}/parameters.jsonl"
    repo.write(repo.working(rel), repo.read(repo.working(rel)).replace('"1.9"', '"2.0"'))
    server.reject = "unconfirm is not supported"
    assert sync.push(repo, server, "x")["rejected"][0]["errors"][0]["line"] == 2
    server.reject = None
    server.parts[PART]["files"]["parameters.jsonl"] += '{"k":"z","section":"power","name":"P","value":"1"}\n'
    assert len(sync.push(repo, server, "x")["stale"]) == 1
    assert states(repo) == {rel: "modified"}


def test_pull_merges_rows_and_conflicts_on_the_same_row(repo, server):
    rel = f"{PATH}/parameters.jsonl"
    repo.write(repo.working(rel), repo.read(repo.working(rel)).replace('"VOL","value":"0.1"', '"VOL","value":"L"'))
    files = server.parts[PART]["files"]
    files["parameters.jsonl"] = files["parameters.jsonl"].replace('"VOH","value":"1.9"', '"VOH","value":"S"')
    report = sync.pull(repo, server)
    assert report["conflicts"] == [] and report["merged"] == [rel]
    text = repo.read(repo.working(rel))
    assert '"S"' in text and '"L"' in text
    assert repo.read(repo.base(rel)) == files["parameters.jsonl"]
    # now the same row on both sides
    files["parameters.jsonl"] = files["parameters.jsonl"].replace('"VOL","value":"0.1"', '"VOL","value":"S2"')
    report = sync.pull(repo, server)
    assert report["conflicts"] == [{"path": rel, "conflicts": 1}]
    assert states(repo) == {rel: "conflicted"}
    with pytest.raises(RepoError):
        sync.pull(repo, server)                         # resolve first


def test_pull_saves_a_read_only_edit_aside(repo, server):
    rel = f"{PATH}/part.yaml"
    repo.write(repo.working(rel), "mine\n")
    server.parts[PART]["files"]["part.yaml"] += "cad_revision: 2\n"
    report = sync.pull(repo, server)
    assert report["saved_local"] == [rel + ".local"]
    assert repo.read(repo.working(rel + ".local")) == "mine\n"
    assert repo.read(repo.working(rel)) == server.parts[PART]["files"]["part.yaml"]


def test_pull_moves_a_renamed_part_and_drops_a_removed_one(repo, server):
    server.parts[PART]["path"] = "parts/Texas_Instruments/SN74HC00N"
    report = sync.pull(repo, server)
    assert report["moved_parts"] == 1
    assert repo.working("parts/Texas_Instruments/SN74HC00N/pins.csv").exists()
    assert not repo.working(PATH).exists() and not repo.base(PATH).exists()
    assert repo.parts()[PART]["path"] == "parts/Texas_Instruments/SN74HC00N"
    server.parts.clear()
    sync.pull(repo, server)
    assert repo.parts() == {} and not repo.working("parts/Texas_Instruments").exists()


def test_pull_keeps_a_removed_part_with_local_edits(repo, server):
    rel = f"{PATH}/pins.csv"
    repo.write(repo.working(rel), "edited\n")
    server.parts.clear()
    report = sync.pull(repo, server)
    assert report["kept"] == [PATH] and repo.read(repo.working(rel)) == "edited\n"
    assert sync.status(repo)["untracked"] == [PATH]


def test_markdown_off_drops_the_datasheets(repo, server):
    repo.set_config(markdown=False)
    sync.pull(repo, server)
    assert not repo.working("datasheets").exists() and repo.state["datasheets"] == {}


def test_datasheet_is_one_folder_shared_by_the_family(repo, server):
    images = repo.working(f"{SHEET}/images")
    assert (images / "ff44.png").read_bytes() == b"PNG1"
    assert "{{figure:ff44" in repo.read(repo.working(f"{SHEET}/datasheet.md"))
    assert not repo.working(f"{PATH}/datasheet.md").exists() and not repo.working(f"{PATH}/images").exists()
    assert sync.status(repo)["clean"]
    sheet = server.datasheets[SHEET]
    sheet["text"] += "{{figure:aa11 bbox=0,0,1,1}}\n![Pins](images/aa11.png)\n"
    sheet["images"] = {"aa11.png": b"PNG2"}
    assert sync.pull(repo, server)["changed_datasheets"] == 1
    assert sorted(p.name for p in images.iterdir()) == ["aa11.png"]
    assert "aa11" in repo.read(repo.working(f"{SHEET}/datasheet.md"))
    assert sync.pull(repo, server)["changed_datasheets"] == 0
    server.datasheets.clear()
    sync.pull(repo, server)
    assert not repo.working("datasheets").exists() and not repo.base("datasheets").exists()


def test_edited_datasheet_is_pushed_and_takes_the_servers_text(repo, server):
    rel = f"{SHEET}/datasheet.md"
    repo.write(repo.working(rel), repo.read(repo.working(rel)).replace("Pinout", "Pin layout"))
    assert sync.status(repo)["datasheets"] == [{"path": rel, "state": "modified"}]
    base = etag(server.datasheets[SHEET]["text"])
    pushes = len(server.pushes)
    result = sync.push(repo, server, "fix OCR")
    assert [r["path"] for r in result["applied"]] == [rel]
    assert len(server.pushes) == pushes + 1, "only the datasheet request: no empty parts batch first"
    assert server.pushes[-1] == {"message": "fix OCR", "datasheets": {SHEET: {
        "base_etag": base, "content": server.datasheets[SHEET]["text"]}}}
    assert "Pin layout" in server.datasheets[SHEET]["text"]
    assert sync.status(repo)["datasheets"] == [] and sync._sheets(repo)[SHEET] == etag(server.datasheets[SHEET]["text"])


def test_rejected_datasheet_stays_modified(repo, server):
    rel = f"{SHEET}/datasheet.md"
    repo.write(repo.working(rel), "## Page 9\n")
    server.reject = "only the text under a {{para:...}} line can change"
    assert sync.push(repo, server, "x")["rejected"][0]["errors"][0]["line"] == 3
    assert sync.status(repo)["datasheets"] == [{"path": rel, "state": "modified"}]


def test_datasheet_merges_by_block_on_pull(repo, server):
    rel = f"{SHEET}/datasheet.md"
    two = "## Page 1\n{{para:p1 bbox=0,0,1,1}}\nOne\n\n{{para:p2 bbox=0,0,1,1}}\nTwo\n"
    server.datasheets[SHEET]["text"] = two
    sync.pull(repo, server)
    repo.write(repo.working(rel), two.replace("One", "Uno"))
    server.datasheets[SHEET]["text"] = two.replace("Two", "Dos")
    report = sync.pull(repo, server)
    assert report["conflicts"] == [] and report["merged"] == [rel]
    assert repo.read(repo.working(rel)) == two.replace("One", "Uno").replace("Two", "Dos")
    repo.write(repo.working(rel), two.replace("One", "Uno").replace("Dos", "Deux"))
    server.datasheets[SHEET]["text"] = two.replace("Two", "Zwei")
    assert sync.pull(repo, server)["conflicts"][0]["conflicts"] == 1


def test_additional_documents_have_folders_of_their_own(repo, server):
    note = f"{SHEET}/documents/AN-1"
    server.datasheets[note] = {"part": PART, "document": "doc-2", "images": {"aa.png": b"PNG2"},
                               "text": "## Page 1\n{{para:n1 bbox=0,0,1,1}}\nApp note\n"}
    assert sync.pull(repo, server)["changed_datasheets"] == 1
    assert repo.read(repo.working(f"{note}/datasheet.md")).endswith("App note\n")
    assert repo.working(f"{note}/images/aa.png").read_bytes() == b"PNG2"
    assert repo.working(f"{note}/note.pdf").read_bytes() == b"%PDF-note-doc-2"
    assert "{{figure:ff44" in repo.read(repo.working(f"{SHEET}/datasheet.md"))
    assert sync.status(repo)["untracked"] == []
    repo.write(repo.working(f"{note}/datasheet.md"), repo.read(repo.working(f"{note}/datasheet.md")).replace("App", "Application"))
    assert [r["path"] for r in sync.push(repo, server, "x")["applied"]] == [f"{note}/datasheet.md"]
    assert server.datasheets[note]["text"].endswith("Application note\n")
    del server.datasheets[note]
    sync.pull(repo, server)
    assert not repo.working(f"{note}/datasheet.md").exists() and not repo.working(f"{note}/note.pdf").exists()


def test_pull_drops_the_per_part_copies_of_an_older_clone(repo, server):
    rel = f"{PATH}/datasheet.md"
    repo.put(rel, "old copy\n")
    repo.write(repo.working(f"{PATH}/images/ff44.png"), "PNG")
    repo.state["parts"][PART]["files"]["datasheet.md"] = "R1:mdk"
    repo.save()
    sync.pull(repo, server)
    assert not repo.working(rel).exists() and not repo.base(rel).exists()
    assert not repo.working(f"{PATH}/images").exists()
    assert "datasheet.md" not in repo.parts()[PART]["files"] and repo.working(f"{PATH}/pins.csv").exists()


def test_cli_status_json(repo, capsys):
    assert cli.main(["--json", "-C", str(repo.root), "status"]) == 0
    assert json.loads(capsys.readouterr().out)["clean"] is True
    assert cli.main(["status", "--json", "-C", str(repo.root)]) == 0
    assert json.loads(capsys.readouterr().out)["clean"] is True


def test_cli_outside_a_working_copy(tmp_path, capsys):
    assert cli.main(["-C", str(tmp_path), "status"]) == 1
    assert "not a dsmd working copy" in capsys.readouterr().err


def test_categories_and_feedback(server):
    assert [c["name"] for c in sync.categories(server)] == ["ICs", "Logic"]
    sync.feedback(server, "need a footprint style setting", "suggestion")
    sent = server.feedback[0]
    assert sent["kind"] == "suggestion" and sent["tool"] == "dsmd" and sent["message"].startswith("need")


def test_incremental_pull_reads_only_changes_and_deletions(tmp_path, server):
    server.incremental = True
    repo = Repo.find(sync.clone(server, "7", tmp_path / "wc")["root"])
    assert repo.state["cursor"] == "0.0"
    sync.pull(repo, server)
    assert server.since_seen[-1] == "0.0" and PART in repo.parts()  # absent from a delta is not deleted
    server.parts[PART]["files"]["pins.csv"] += "pin-c,3,EN,input,true,\n"
    server.touch(PART)
    report = sync.pull(repo, server)
    assert report["changed_files"] == 1 and "pin-c" in repo.read(repo.working(f"{PATH}/pins.csv"))
    assert repo.state["cursor"] == "1.0"
    server.delete_part(PART)
    assert sync.pull(repo, server)["removed_parts"] == 1
    assert repo.parts() == {} and repo.state["cursor"] == "1.1"


def _review_rows(repo):
    rel = f"{PATH}/parameters.jsonl"
    pin_map = {**row("cad:pin_map", "Pin mapping", "2 symbol pins, 0 pads", section="cad_review"),
               "sources": [{"element_id": "ff44", "kind": "pinout", "label": "Pinout figure"}]}
    text = repo.read(repo.working(rel)) + jsonl(pin_map,
                                                row("cad:symbol", "Symbol", "Generated", section="cad_review"))
    repo.put(rel, text)
    return rel


def test_confirm_lists_and_flips_only_the_review_word(repo):
    rel = _review_rows(repo)
    listed = sync.confirm(repo, "SN74HC00N")
    assert [i["item"] for i in listed["items"]] == ["pin_map", "symbol"] and not listed["changed"]
    done = sync.confirm(repo, "SN74HC00N", ["pin_map", "a1"])
    assert done["changed"] == ["cad:pin_map", "a1"]
    changed = [line for line in sync.diff(repo).splitlines() if line[:1] in "+-" and line[1:2] == "{"]
    assert sorted(line.replace("confirmed", "unchecked")[1:] for line in changed if line[0] == "+") == \
        sorted(line[1:] for line in changed if line[0] == "-")
    assert sync.confirm(repo, "SN74HC00N", ["pin_map"])["changed"] == []
    sync.confirm(repo, "SN74HC00N", ["pin_map", "a1"], undo=True)
    assert sync.diff(repo) == "" and repo.read(repo.working(rel)) == repo.read(repo.base(rel))


def test_confirm_names_the_items_it_knows(repo):
    _review_rows(repo)
    with pytest.raises(RepoError, match="pin_map, symbol"):
        sync.confirm(repo, "SN74HC00N", ["footprint"])


def test_cli_confirm(repo, capsys):
    _review_rows(repo)
    assert cli.main(["-C", str(repo.root), "confirm", "SN74HC00N", "symbol"]) == 0
    assert "confirmed cad:symbol" in capsys.readouterr().out.replace("  ", " ").replace("  ", " ")
    assert cli.main(["-C", str(repo.root), "confirm", "SN74HC00N"]) == 0
    assert "Pinout figure: ff44" in capsys.readouterr().out
    assert cli.main(["--json", "-C", str(repo.root), "confirm", "SN74HC00N"]) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert {i["item"]: i["review"] for i in items} == {"pin_map": "unchecked", "symbol": "confirmed"}


def test_pdf_lives_in_the_family_folder_unless_turned_off(repo, server):
    report = sync.pull(repo, server)
    target = repo.working(f"{SHEET}/sn74hc00.pdf")
    assert report["pdfs"] == 1 and target.read_bytes() == b"%PDF-1"
    assert sync.pdf(repo, server, "SN74HC00N") == str(target)
    status = sync.status(repo)
    assert status["clean"] and status["untracked"] == []
    server.pdfs[SHEET].update(name="sn74hc00-rev2.pdf", data=b"%PDF-2")
    sync.pull(repo, server)
    assert not target.exists() and repo.working(f"{SHEET}/sn74hc00-rev2.pdf").read_bytes() == b"%PDF-2"
    repo.set_config(pdf=False)
    assert "pdf = false" in (repo.root / "dsmd.toml").read_text()
    assert sync.pull(repo, server)["pdfs"] == 0
    assert not repo.working(f"{SHEET}/sn74hc00-rev2.pdf").exists()
    assert repo.working(f"{SHEET}/datasheet.md").exists()


def test_an_older_layout_moves_into_family_folders(tmp_path, server):
    old_part, old_sheet = "parts/TI/SN74HC00N", "datasheets/TI/sn74hc00"
    server.parts[PART]["path"] = old_part
    server.datasheets = {old_sheet: server.datasheets.pop(SHEET)}
    repo = Repo.find(sync.clone(server, "7", str(tmp_path / "wc"))["root"])
    assert repo.working(f"{old_sheet}/datasheet.md").exists()
    server.parts[PART]["path"] = PATH
    server.datasheets = {SHEET: server.datasheets.pop(old_sheet)}
    sync.pull(repo, server)
    assert repo.working(f"{PATH}/pins.csv").exists() and repo.working(f"{SHEET}/datasheet.md").exists()
    assert repo.working(f"{SHEET}/images/ff44.png").exists()
    assert not repo.working("parts/TI").exists() and not repo.working("datasheets").exists()
    assert sync.status(repo)["clean"]


# ----- the public part moved (#1284) -------------------------------------------------------------

def _offer(server):
    server.updates[PART] = {"uuid": "u1", "from_revision": 1, "to_revision": 4, "rows": [
        {"k": "a1", "section": "electrical", "op": "edit", "reason": "conflict",
         "base": row("a1", "VOH", "1.9"), "current": row("a1", "VOH", "1.9"), "proposed": row("a1", "VOH", "2.1")},
        {"k": "b2", "section": "electrical", "op": "edit", "reason": "confirmed",
         "base": row("b2", "VOL", "0.1"), "current": row("b2", "VOL", "0.1"), "proposed": row("b2", "VOL", "0.2")}]}


@pytest.fixture
def online(repo, server, monkeypatch):
    """The CLI talking to the fake server."""
    monkeypatch.setattr(cli, "_repo_client", lambda args: (Repo.find(args.C), server))


def test_status_and_pull_show_rows_to_decide(repo, server, capsys, online):
    assert sync.status(repo)["upstream"] == []
    _offer(server)
    assert cli.main(["-C", str(repo.root), "pull"]) == 0
    assert "public part moved v1 -> v4, 2 rows to decide (dsmd upstream SN74HC00N)" in capsys.readouterr().out
    [note] = sync.status(Repo.find(repo.root))["upstream"]
    assert note["path"] == PATH and note["rows"] == 2
    assert cli.main(["-C", str(repo.root), "status"]) == 0
    assert "2 rows to decide" in capsys.readouterr().out


def test_push_warns_and_names_the_offered_rows_it_changed(repo, server, capsys, online):
    _offer(server)
    rel = f"{PATH}/parameters.jsonl"
    repo.write(repo.working(rel), repo.read(repo.working(rel)).replace('"20"', '"25"'))
    assert cli.main(["-C", str(repo.root), "push", "-m", "Icc"]) == 0
    text = capsys.readouterr().out
    assert "warning" in text and "2 rows wait for your decision" in text and "WARNING" not in text
    server.updates[PART]["rows"][0]["k"] = "c3"     # the row this push edits is offered now
    repo.write(repo.working(rel), repo.read(repo.working(rel)).replace('"25"', '"30"'))
    assert cli.main(["-C", str(repo.root), "push", "-m", "Icc"]) == 0
    assert "WARNING" in capsys.readouterr().out


def test_upstream_lists_then_takes_and_keeps(repo, server, capsys, online):
    _offer(server)
    assert cli.main(["-C", str(repo.root), "upstream", "SN74HC00N"]) == 0
    text = capsys.readouterr().out
    assert "conflict  a1" in text and "public  name=VOH, value=2.1" in text
    with pytest.raises(sync.RepoError):
        sync.upstream_decide(repo, server, "SN74HC00N", take=["zz"])
    done = sync.upstream_decide(repo, server, "SN74HC00N", take=["a1"])
    assert server.decisions == [{"take": ["a1"], "keep": []}] and "pull" in done
    assert sync.status(Repo.find(repo.root))["upstream"][0]["rows"] == 1
    assert cli.main(["-C", str(repo.root), "upstream", "SN74HC00N", "--keep-all"]) == 0
    assert "nothing left to decide" in capsys.readouterr().out
    assert server.decisions[-1] == {"take": [], "keep": ["b2"]} and sync.status(Repo.find(repo.root))["upstream"] == []


def test_part_add_like_adds_part_numbers_to_the_family_and_pulls(repo, server, monkeypatch, capsys):
    from conftest import PART
    sent, post = [], server.post

    def fake(path, body=None, **kw):
        if path.endswith("/siblings/"):
            sent.append((path, body))
            return {"created": [{"part_number": "SN74HC00D", "private_component_uuid": "u2", "public_component_uuid": None}],
                    "already_in_family": [], "conflicts": [{"part_number": "LM358", "reason": "IN_ANOTHER_FAMILY"}]}
        return post(path, body, **kw)
    monkeypatch.setattr(server, "post", fake)
    monkeypatch.setattr(cli, "_repo_client", lambda args: (repo, server))
    assert cli.main(["-C", str(repo.root), "part", "add", "SN74HC00D", "LM358", "--like", "SN74HC00N", "--private"]) == 2
    assert sent == [(f"/workspace/components/{PART}/siblings/", {"part_numbers": ["SN74HC00D", "LM358"], "publish": False})]
    out = capsys.readouterr().out
    assert "added     SN74HC00D" in out and "conflict  LM358: IN_ANOTHER_FAMILY" in out
    assert cli.main(["-C", str(repo.root), "part", "add", "A", "B"]) == 1, "several part numbers need --like"


def test_a_part_number_with_a_space_resolves_by_its_part_yaml(repo):
    from conftest import PART
    rel = f"{PATH}/part.yaml"
    repo.put(rel, repo.read(repo.base(rel)) + "part_number: SN74HC00 N-B6\n")
    assert repo.resolve("sn74hc00 n-b6") == PART
    with pytest.raises(RepoError, match="no part matches"):
        repo.resolve("SN74HC00 N-B7")


def test_family_files_clone_push_and_pull(repo, server):
    folder = server.families[SHEET]
    assert repo.read(repo.working(f"{SHEET}/family.yaml")) == folder["family.yaml"]
    assert repo.read(repo.working(f"{SHEET}/ordering.csv")) == "Part Number\nSN74HC00N\n"
    assert sync.status(repo)["clean"]

    schema = folder["family.yaml"].replace("segments: []", "segments:\n  - {key: series}")
    repo.write(repo.working(f"{SHEET}/family.yaml"), schema)
    assert sync.status(repo)["families"] == [{"path": f"{SHEET}/family.yaml", "state": "modified"}]
    assert "+  - {key: series}" in sync.diff(repo)
    result = sync.push(repo, server, "schema")
    assert result["applied"] == [{"path": SHEET, "errors": []}] and "pull" not in result
    assert server.pushes[-1]["families"][SHEET]["files"]["family.yaml"]["content"] == schema
    assert server.families[SHEET]["family.yaml"] == schema and sync.status(repo)["clean"]

    # A new ordering row is a new part: the push pulls its folder in.
    repo.write(repo.working(f"{SHEET}/ordering.csv"), "Part Number\nSN74HC00N\nSN74HC00D\n")
    result = sync.push(repo, server, "add a part number")
    assert result["pull"]["new_parts"] == 1
    assert repo.working(f"{SHEET}/SN74HC00D/part.yaml").exists()

    # A server-side change merges in on pull.
    server.families[SHEET]["ordering.csv"] = "Part Number\nSN74HC00N\nSN74HC00D\nSN74HC00PW\n"
    assert sync.pull(repo, server)["changed_files"] >= 1
    assert repo.read(repo.working(f"{SHEET}/ordering.csv")).endswith("SN74HC00PW\n")


def test_a_stale_family_file_is_reported(repo, server):
    server.families[SHEET]["family.yaml"] = "category: Logic\npart_number_schema:\n  segments: [x]\n"
    repo.write(repo.working(f"{SHEET}/family.yaml"), "category: Logic\npart_number_schema:\n  segments: [y]\n")
    assert sync.push(repo, server, "late")["stale"] == [{"path": SHEET, "errors": []}]


def test_flag_removal_posts_the_part_number_to_its_part_or_a_family_member(repo, server, monkeypatch, capsys):
    from conftest import PART
    sent = []

    def fake(path, body=None, **kw):
        sent.append((path, body))
        return {"uuid": "r1", "status": "open", "part_number": body["part_number"], "flags": 1}
    monkeypatch.setattr(server, "post", fake)
    monkeypatch.setattr(cli, "_repo_client", lambda args: (repo, server))
    assert cli.main(["-C", str(repo.root), "flag-removal", PART[:8], "-m", "never sold"]) == 0
    assert cli.main(["-C", str(repo.root), "flag-removal", "SN74HC00X", "--family-of", "SN74HC00N"]) == 0
    url = f"/workspace/components/{PART}/removal-requests/"
    assert sent == [(url, {"part_number": "SN74HC00N", "reason": "never sold"}),
                    (url, {"part_number": "SN74HC00X", "reason": ""})]
    assert "Removal of SN74HC00X suggested" in capsys.readouterr().out
    assert cli.main(["-C", str(repo.root), "flag-removal", "SN74HC00X"]) == 1, "no part of its own needs --family-of"


def test_distributors_yaml_follows_the_server_and_never_rebuilds_the_library(repo, server):
    """A part's stored distributor listings: downloaded when their etag moves, written as sent,
    dropped once the server stops listing them, and never a reason to rebuild the CAD library."""
    path = f"{PATH}/distributors.yaml"
    assert not repo.working(path).exists()
    server.distributors[PATH] = "checked_at: '2026-12-22'\nstock: 1200\n"
    report = sync.pull(repo, server)
    assert report["changed_distributor_files"] == 1 and not report["library_built"]
    assert repo.read(repo.working(path)) == server.distributors[PATH]
    assert sync.status(repo)["clean"]
    assert sync.pull(repo, server)["changed_distributor_files"] == 0
    server.distributors[PATH] = "checked_at: '2026-12-23'\nstock: 900\n"
    sync.pull(repo, server)
    assert "stock: 900" in repo.read(repo.working(path))
    server.distributors.clear()
    sync.pull(repo, server)
    assert not repo.working(path).exists() and not repo.state["distributors"]
