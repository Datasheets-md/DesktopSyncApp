"""A family's additional documents (app notes, package outlines, errata) as files.

A PDF put under parts/<family>/documents/ is `new`, and a push uploads it to the
workspace. While the server digitises it the PDF stays where it was dropped; the
pull that brings its text replaces it with documents/<pdf name>/. Removing that
whole folder removes the document on the next push.

State: `documents` {folder: document uuid} of the pulled ones, `uploads`
{path: {document, error?}} of the PDFs pushed and not digitised yet.
"""
from .http import ApiError

DOCUMENTS = "documents"
PDF = ".pdf"
# as sync.MARKDOWN
MARKDOWN = "datasheet.md"


def _uploads(repo):
    return repo.state.setdefault("uploads", {})


def _pulled(repo):
    return repo.state.setdefault("documents", {})


def _kept_pdfs(repo):
    """The PDFs the server put into the working copy."""
    return [f"{folder}/{pdf['name']}" for folder, pdf in (repo.state.get("pdfs") or {}).items()]


def _family(path):
    return path.split(f"/{DOCUMENTS}/", 1)[0]


def _new(repo):
    """The PDFs in documents/, or in a folder of it, that neither a pull nor a push knows."""
    # case-insensitively: on Windows and macOS X.PDF and the server's X.pdf are one file
    known = {path.lower() for path in [*_uploads(repo), *_kept_pdfs(repo)]}
    found = []
    for pattern in (f"parts/*/{DOCUMENTS}/*", f"parts/*/{DOCUMENTS}/*/*"):
        found += [p.relative_to(repo.root).as_posix() for p in repo.root.glob(pattern)
                  if p.suffix.lower() == PDF and not p.name.startswith(".") and p.is_file()]
    return sorted(path for path in found if path.lower() not in known)


def _removed(repo):
    """The pulled documents whose whole folder was removed. A missing family folder is no
    request to remove its documents, nor is a document dsmd.toml keeps out of the working copy."""
    held = {*repo.state.get("datasheets", {}), *(repo.state.get("pdfs") or {})}
    return sorted(folder for folder in _pulled(repo) if folder in held
                  and not repo.working(folder).exists() and repo.working(_family(folder)).is_dir())


def status(repo):
    """[{path, state, error?}]: `new`, `deleted` (both pushed), `digitising`, `failed`."""
    rows = [{"path": path, "state": "new"} for path in _new(repo)]
    rows += [{"path": folder, "state": "deleted"} for folder in _removed(repo)]
    for path, upload in sorted(_uploads(repo).items()):
        if not repo.working(path).exists():
            rows.append({"path": path, "state": "deleted"})
        elif upload.get("error"):
            rows.append({"path": path, "state": "failed", "error": upload["error"]})
        else:
            rows.append({"path": path, "state": "digitising"})
    return rows


def to_push(rows):
    return [row for row in rows if row["state"] in ("new", "deleted")]


def _upload(repo, client, part, path):
    """Attach one PDF to the part's family, in this workspace only. Returns its uuid."""
    target = repo.working(path)
    with open(target, "rb") as fh:
        if b"%PDF-" not in fh.read(1024):
            raise ApiError("not a PDF")
    presigned = client.post("/workspace/components/presign/", {
        "files": [{"filename": target.name, "size": target.stat().st_size}], "is_public": False})["files"][0]
    client.put_file(presigned["url"], target, presigned["headers"])
    return client.post(f"/workspace/components/{part}/documents/",
                       {"document_key": presigned["key"], "filename": target.name, "make_public": False})["uuid"]


def push(repo, client, rows, result, say):
    """Upload the new PDFs and remove the deleted documents, one by one; the state is saved
    after each, so a push that stops does not upload one twice."""
    for row in rows:
        path = row["path"]
        family = _family(path)
        part = next((uuid for uuid, entry in repo.parts().items() if entry["path"].rsplit("/", 1)[0] == family), None)
        line = {"path": path, "errors": []}
        try:
            if part is None:
                raise ApiError(f"{family} is not a family of this working copy; put the PDF in the "
                               f"{DOCUMENTS}/ folder of one (dsmd pull may have renamed it)")
            if row["state"] == "new":
                say(f"Uploading {path}...")
                _uploads(repo)[path] = {"document": _upload(repo, client, part, path)}
                line["document"] = "uploaded"
            else:
                _remove(repo, client, part, path)
                line["document"] = "removed"
        except (ApiError, OSError) as exc:
            result["rejected"].append({"path": path, "errors": [{"error": str(exc)}]})
            continue
        result["applied"].append(line)
        repo.save()


def _remove(repo, client, part, path):
    upload = _uploads(repo).get(path)
    document = upload["document"] if upload else _pulled(repo)[path]
    try:
        client.delete(f"/workspace/components/{part}/documents/{document}/")
    except ApiError as exc:
        if exc.status != 404:
            raise
        if not upload:      # listed by its public row: not the workspace's own upload
            raise ApiError("this document comes from the public library, so dsmd does not remove it; "
                           "dsmd restore brings it back") from None
        # an upload the server dropped or someone removed: gone either way
    if upload:
        del _uploads(repo)[path]
        return
    repo.remove(f"{path}/{MARKDOWN}")
    for kept in ("datasheets", "pdfs", "documents"):
        repo.state.get(kept, {}).pop(path, None)


def pulled(repo, manifest, report):
    """After a pull wrote the server's documents: remember them, and settle the uploads the
    server has digitised, given up on or dropped."""
    listed = manifest.get("documents") or {}
    repo.state["documents"] = {folder: doc["document"] for folder, doc in listed.items()}
    ready = set(repo.state["documents"].values())
    pending = manifest.get("documents_pending")
    waiting = {doc["document"]: doc for doc in (pending or {}).values()}
    for path, upload in list(_uploads(repo).items()):
        document = upload["document"]
        if document in waiting:
            if waiting[document]["status"] == "failed":
                upload["error"] = waiting[document].get("error") or "the PDF could not be digitised"
                report["warnings"].append(f"{path} was not digitised: {upload['error']}")
            else:
                upload.pop("error", None)
            continue
        if document not in ready:
            if pending is None:         # a server that does not list them
                continue
            report["warnings"].append(f"{path}: the server no longer has this upload (the family already holds "
                                      "the same PDF, or someone removed it); removed here too")
        del _uploads(repo)[path]
        target = repo.working(path)
        kept = [repo.working(p) for p in _kept_pdfs(repo)]
        if target.exists() and not any(k.exists() and k.samefile(target) for k in kept):
            repo.remove(path)


def restore(repo, folder):
    """Have the next pull download a removed document's figures and PDF again."""
    if folder in repo.state.get("datasheets", {}):
        repo.state["datasheets"][folder] = None
    (repo.state.get("pdfs") or {}).pop(folder, None)
