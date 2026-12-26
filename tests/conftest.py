import hashlib
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from datasheets_md import sync
from datasheets_md.http import ApiError

@pytest.fixture(autouse=True)
def no_update_check(monkeypatch):
    """Every command now ends with the update notice; tests never ask PyPI (the notice tests opt in)."""
    monkeypatch.setenv("DSMD_NO_UPDATE_CHECK", "1")


PART = "11111111-1111-1111-1111-111111111111"
SHEET = "parts/SN74HC00x_TI"         # the family folder: datasheet.md, images/, the PDF, the part folders
PATH = f"{SHEET}/SN74HC00N"


def etag(text):
    return "R1:" + hashlib.sha256(text.encode()).hexdigest()[:16]


def jsonl(*rows):
    return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)


def row(k, name, value, section="electrical", review="unchecked"):
    return {"k": k, "section": section, "name": name, "value": value, "review": review, "source": None}


class FakeServer:
    """The sync endpoints over an in-memory file set. A push is applied verbatim."""

    def __init__(self):
        self.server = "https://api.test"
        self.workspace_id = None
        self.parts = {PART: {"path": PATH, "files": {
            "part.yaml": "uuid: %s\ndatasheet: %s/datasheet.md\nweb_url: https://app.test/private/uuid/%s\n"
                         % (PART, SHEET, PART),
            "parameters.jsonl": jsonl(row("a1", "VOH", "1.9"), row("b2", "VOL", "0.1"),
                                      row("c3", "Icc", "20", section="power")),
            "pins.csv": "id,number,name,etype,on_symbol,description\npin-a,1,IN,input,true,\npin-b,2,OUT,output,true,\n",
            "cad.yaml": "footprint: {}\npackage_id: null\nsymbol: {}\n",
        }}}
        # One per family, downloaded through `part`.
        self.datasheets = {SHEET: {"part": PART, "images": {"ff44.png": b"PNG1"},
                                   "text": "## Page 1\n{{figure:ff44 bbox=0,0,1,1}}\n![Pinout](images/ff44.png)\n"}}
        self.pdfs = {SHEET: {"name": "sn74hc00.pdf", "part": PART, "data": b"%PDF-1"}}
        # The family folder's own files; a new ordering.csv row becomes a part.
        self.families = {SHEET: {"family.yaml": "category: Logic\npart_number_schema:\n  segments: []\n",
                                 "ordering.csv": "Part Number\nSN74HC00N\n"}}
        self.settings = {"settings/mappings/1-default.yaml": "name: default\n", "settings/symbol_style.yaml": "style: {}\n"}
        # {part folder: text}: the part's stored distributor listings (read-only, no revision)
        self.distributors = {}
        # Attached PDFs still being digitised: {uuid: {name, status, error?}}; `stored` holds the bytes PUT.
        self.pending, self.stored, self.attached, self.removed = {}, {}, [], []
        self.pushes = []
        self.feedback = []
        self.reject = None
        # A server with component revisions: a cursor, `since`, `deleted`.
        self.incremental = False
        self.changes, self.deletions, self.since_seen = [], [], []
        # Each part's revision (moved by touch) and the CAD epoch (cad_delivery.cad_epoch).
        self.revisions, self.cad_epoch = {}, "e1"
        # Open updates from the public part: {uuid: {uuid, from_revision, to_revision, rows}}.
        self.updates, self.decisions = {}, []

    def touch(self, uuid):
        self.changes.append(uuid)
        self.revisions[uuid] = self.revisions.get(uuid, 1) + 1

    def delete_part(self, uuid):
        del self.parts[uuid]
        self.deletions.append(uuid)

    def _files(self):
        out = {p: t for p, t in self.settings.items()}
        out.update({f"{folder}/{n}": t for folder, files in self.families.items() for n, t in files.items()})
        out.update({f"{folder}/distributors.yaml": t for folder, t in self.distributors.items()})
        for part in self.parts.values():
            out.update({f"{part['path']}/{n}": t for n, t in part["files"].items()})
        return out

    def get(self, path, params=None, **_):
        if path == "/workspace/sync/manifest/":
            out = {"renderer": "R1", "workspace": {"id": 7, "name": "Test"},
                   "settings": {p: etag(t) for p, t in self.settings.items()},
                   "cad_epoch": self.cad_epoch,
                   "parts": [{"uuid": u, "path": p["path"], "revision": self.revisions.get(u, 1),
                              "files": {n: etag(t) for n, t in p["files"].items()}} for u, p in self.parts.items()],
                   "datasheets": {f: {"etag": etag(d["text"]), "part": d["part"]}
                                  for f, d in self.datasheets.items() if not d.get("document")},
                   # an additional document carries its own PDF
                   "documents": {f: {"etag": etag(d["text"]), "part": d["part"], "document": d["document"],
                                     "pdf": {"name": d.get("pdf", "note.pdf"), "etag": etag(d["text"])}}
                                 for f, d in self.datasheets.items() if d.get("document")},
                   "documents_pending": {f"{SHEET}/documents/{d['name']}": {"document": u, **{
                       k: v for k, v in d.items() if k != "name"}} for u, d in self.pending.items()},
                   "pdfs": {f: {"name": d["name"], "etag": etag(d["data"].decode()), "part": d["part"]}
                            for f, d in self.pdfs.items()},
                   "families": {f: {n: etag(t) for n, t in files.items()} for f, files in self.families.items()},
                   "distributors": {f: {"distributors.yaml": etag(t)} for f, t in self.distributors.items()},
                   "upstream": {u: {"public_revision": d["to_revision"], "public_revision_base": d["to_revision"],
                                    "from_revision": d["from_revision"], "to_revision": d["to_revision"],
                                    "rows": len(d["rows"])} for u, d in self.updates.items()}}
            if not self.incremental:
                return out
            since = (params or {}).get("since")
            self.since_seen.append(since)
            out.update(cursor=f"{len(self.changes)}.{len(self.deletions)}", deleted=[], pending=0)
            if since:
                changes, deletions = (int(x) for x in since.split("."))
                changed = set(self.changes[changes:])
                out["parts"] = [p for p in out["parts"] if p["uuid"] in changed]
                out["deleted"] = self.deletions[deletions:]
            return out
        if path.endswith("/download-markdown/"):
            document = params.pop("document_uuid", None)
            assert params == {"images": "zip", "metadata": "keep", "title": "omit"}
            sheet = next((d for d in self.datasheets.values()
                          if d["part"] == path.split("/")[3] and d.get("document") == document), None)
            if sheet is None:
                raise ApiError("Component not found.", 404)
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("SN74HC00N_x.md", sheet["text"])
                for name, data in sheet["images"].items():
                    archive.writestr(f"images/{name}", data)
            return SimpleNamespace(content=buffer.getvalue())
        if path.endswith("/download-pdf/") and params:
            return SimpleNamespace(content=b"%PDF-note-" + params["document_uuid"].encode())
        if path.endswith("/download-pdf/"):
            pdf = next((d for d in self.pdfs.values() if d["part"] == path.split("/")[3]), None)
            if pdf is None:
                raise ApiError("No PDF.", 404)
            return SimpleNamespace(content=pdf["data"])
        if path == "/workspace/mappings/system-categories/":
            return {"categories": [{"id": "c1", "name": "ICs", "parent_id": None, "parts": 1},
                                   {"id": "c2", "name": "Logic", "parent_id": "c1", "parts": 0}]}
        if path == "/workspace/cad-library/files/":
            return {"parts": []}
        if path.startswith("/workspace/components/") and path.endswith("/revisions/"):
            return {"upstream_update": self.updates.get(path.split("/")[3])}
        if path == "/workspace/sync/log/":
            return {"entries": [], "next_page": None}
        raise ApiError(f"unexpected GET {path}", 404)

    def put_file(self, url, path, headers):
        assert headers == {"Content-Type": "application/pdf"}
        self.stored[url] = path.read_bytes()

    def digitised(self, uuid):
        """The upload's text is ready: it gets its folder."""
        name = self.pending.pop(uuid)["name"]
        self.datasheets[f"{SHEET}/documents/{name}"] = {
            "part": PART, "document": uuid, "images": {"aa.png": b"PNG2"}, "pdf": f"{name}.pdf",
            "text": "## Page 1\n{{para:n1 bbox=0,0,1,1}}\nOutline\n"}

    def delete(self, path, **_):
        uuid = path.rstrip("/").rsplit("/", 1)[-1]
        folder = next((f for f, d in self.datasheets.items() if d.get("document") == uuid), None)
        if uuid not in self.pending and (folder is None or self.datasheets[folder].get("public")):
            raise ApiError("HTTP 404: Document not found.", 404)
        self.pending.pop(uuid, None)
        self.datasheets.pop(folder, None)
        self.removed.append(uuid)

    def post(self, path, body=None, **_):
        if path == "/workspace/components/presign/":
            assert body["is_public"] is False
            return {"files": [{"key": f"k/{f['filename']}", "url": f"https://s3/{f['filename']}",
                               "headers": {"Content-Type": "application/pdf"}} for f in body["files"]]}
        if path == f"/workspace/components/{PART}/documents/":
            assert body["make_public"] is False
            uuid = f"up-{len(self.attached) + 1}"
            self.attached.append(body["document_key"])
            self.pending[uuid] = {"name": body["filename"].rsplit(".", 1)[0], "status": "digitising"}
            return {"uuid": uuid}
        if path == "/workspace/sync/files/":
            files = self._files()
            return {"files": {p: {"etag": etag(files[p]), "content": files[p]} for p in body["paths"] if p in files},
                    "missing": [p for p in body["paths"] if p not in files]}
        if path.startswith("/workspace/components/") and path.endswith("/upstream/"):
            uuid = path.split("/")[3]
            self.decisions.append(body)
            update = self.updates[uuid]
            update["rows"] = [r for r in update["rows"] if r["k"] not in body["take"] + body["keep"]]
            if not update["rows"]:
                del self.updates[uuid]
            return {"upstream_update": self.updates.get(uuid)}
        if path == "/mcp/feedback/":
            self.feedback.append(body)
            return {"id": 1}
        if path == "/workspace/sync/push/":
            if not (body.get("parts") or body.get("settings") or body.get("datasheets") or body.get("families")):
                # as main-api: a push carries at least one non-empty batch
                raise ApiError("parts must be a list, settings and datasheets objects, and at least one non-empty", 400)
            self.pushes.append(body)
            settings = []
            for name, f in (body.get("settings") or {}).items():
                if f["base_etag"] is None:         # a new mapping: the server names its file
                    served = f"settings/mappings/2-{name.rsplit('/', 1)[-1]}"
                    self.settings[served] = f["content"]
                    settings.append({"path": name, "status": "applied", "errors": [],
                                     "files": {served: {"etag": etag(f["content"]), "content": f["content"]}}})
                    continue
                if etag(self.settings[name]) != f["base_etag"]:
                    settings.append({"path": name, "status": "stale", "errors": [], "files": {}})
                    continue
                if f.get("delete"):
                    del self.settings[name]
                    settings.append({"path": name, "status": "applied", "errors": [], "files": {}})
                    continue
                self.settings[name] = f["content"]
                settings.append({"path": name, "status": "applied", "errors": [],
                                 "files": {name: {"etag": etag(f["content"]), "content": f["content"]}}})
            sheets = []
            for folder, f in (body.get("datasheets") or {}).items():
                sheet = self.datasheets[folder]
                if etag(sheet["text"]) != f["base_etag"]:
                    sheets.append({"path": folder, "status": "stale", "errors": []})
                elif self.reject:
                    sheets.append({"path": folder, "status": "rejected", "errors": [
                        {"file": f"{folder}/datasheet.md", "line": 3, "error": self.reject}]})
                else:
                    sheet["text"] = f["content"]
                    sheets.append({"path": folder, "status": "applied", "errors": [], "etag": etag(f["content"]),
                                   "content": f["content"]})
            families = []
            for folder, f in (body.get("families") or {}).items():
                have = self.families[folder]
                if any(etag(have[n]) != file["base_etag"] for n, file in f["files"].items()):
                    families.append({"path": folder, "status": "stale", "errors": [], "files": {}})
                    continue
                for name, file in f["files"].items():
                    if name == "ordering.csv":
                        for pn in file["content"].splitlines()[1:]:
                            if pn not in have[name].splitlines():
                                uuid = f"22222222-2222-2222-2222-{len(self.parts):012d}"
                                self.parts[uuid] = {"path": f"{folder}/{pn}", "files": {
                                    "part.yaml": f"uuid: {uuid}\n", "parameters.jsonl": "", "pins.csv": "", "cad.yaml": ""}}
                    have[name] = file["content"]
                families.append({"path": folder, "status": "applied", "errors": [],
                                 "files": {n: {"etag": etag(t), "content": t} for n, t in have.items()}})
            out = []
            for item in body.get("parts", []):
                part = self.parts[item["uuid"]]
                if any(etag(part["files"][n]) != f["base_etag"] for n, f in item["files"].items()):
                    out.append({"uuid": item["uuid"], "status": "stale", "errors": [], "files": {}})
                    continue
                if self.reject:
                    out.append({"uuid": item["uuid"], "status": "rejected", "files": {},
                                "errors": [{"file": "parameters.jsonl", "line": 2, "error": self.reject}]})
                    continue
                before = part["files"]["parameters.jsonl"].splitlines()
                for name, f in item["files"].items():
                    part["files"][name] = f["content"]
                changed = set(part["files"]["parameters.jsonl"].splitlines()) ^ set(before)
                out.append({"uuid": item["uuid"], "status": "applied", "errors": [],
                            "files": {f"{part['path']}/{n}": {"etag": etag(t), "content": t}
                                      for n, t in part["files"].items()}})
                update = self.updates.get(item["uuid"])
                if update:
                    out[-1]["upstream"] = {"from_revision": update["from_revision"], "to_revision": update["to_revision"],
                                           "rows": len(update["rows"]),
                                           "touched": [r["k"] for r in update["rows"]
                                                       if any(f'"k":"{r["k"]}"' in line for line in changed)]}
            return {"parts": out, "settings": settings, "datasheets": sheets, "families": families}
        raise ApiError(f"unexpected POST {path}", 404)


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def repo(server, tmp_path):
    sync.clone(server, "7", tmp_path / "wc")
    from datasheets_md.repo import Repo
    return Repo.find(tmp_path / "wc")
