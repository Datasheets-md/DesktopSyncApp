"""The sync engine behind `dsmd` and the GUI (Spec 27a 3.4-3.6).

Every function takes a `Repo` and/or an `http.Client` and a `say` callback
for progress lines, and returns plain data the CLI prints (or serialises with
--json) and the GUI shows. Nothing here prints by itself.
"""
import difflib
import io
import json
import os
import shutil
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml

from . import __version__, documents, library
from .http import ApiError
from .merge import has_conflict, merge
from .repo import Repo, RepoError

SYNC = "/workspace/sync"
BATCH_FILES = 100
BATCH_PARTS = 20
SETTINGS_DIR = "settings/"     # every file under it is editable; the server lists them
MAPPINGS_DIR = "settings/mappings"
EDITABLE = ("parameters.jsonl", "pins.csv", "cad.yaml")
MARKDOWN = "datasheet.md"      # one per family folder, and per additional document (<family>/documents/<pdf name>/)
IMAGES = "images"               # the figures datasheet.md links to, next to it
DOCUMENTS = documents.DOCUMENTS  # a family folder's additional documents
FAMILY_FILES = ("family.yaml", "ordering.csv")   # the family folder's own editable files
# a part's stored distributor listings: read-only, outside its revisions (manifest `distributors`)
DISTRIBUTORS = "distributors.yaml"
LIBRARY_DIR = "library"
CAD_TOOL_NAMES = {"kicad": "KiCad", "altium": "Altium", "concept_hdl": "Cadence"}


def _quiet(*_args, **_kw):
    pass


def _manifest(client, repo=None, parts=None, incremental=False):
    """The server's manifest. `incremental` (a pull of a full working copy that
    holds a cursor) asks only for the parts changed since: the answer's
    `delta` is then True and `deleted` lists the parts removed since. A server
    without revisions ignores `since` and answers the full manifest."""
    sparse = parts if parts is not None else (repo.state.get("sparse") if repo else None)
    params = {"parts": ",".join(sparse)} if sparse else {}
    since = repo.state.get("cursor") if (repo and incremental and not sparse) else None
    if since:
        params["since"] = since
    manifest = client.get(f"{SYNC}/manifest/", params=params or None)
    manifest["delta"] = bool(since) and "cursor" in manifest
    return manifest


def _say_pending(manifest, say):
    if manifest.get("pending"):
        say(f"The server is still recording {manifest['pending']} changed part(s); pull again in a minute to get them.")


def _download(client, paths, say=_quiet):
    """Yield {path: {etag, content}} for BATCH_FILES paths at a time, so a caller can
    put each batch on disk before asking for the next."""
    for start in range(0, len(paths), BATCH_FILES):
        chunk = paths[start:start + BATCH_FILES]
        yield client.post(f"{SYNC}/files/", {"paths": chunk})["files"]
        say(f"  downloaded {min(start + BATCH_FILES, len(paths))}/{len(paths)} files")


def _markdown(client, folders, say=_quiet):
    """Yield (folder, datasheet.md text, {png name: bytes}) for {folder: manifest entry}
    as each arrives: the family's document (the entry's `document`, else its main one)
    with its figures and every element-id sentinel kept, downloaded through one of its
    parts, 8 at a time. A datasheet gone since the manifest is left out. Stopping early
    drops the downloads still queued."""
    def one(folder, sheet):
        params = {"images": "zip", "metadata": "keep", "title": "omit"}
        if sheet.get("document"):
            params["document_uuid"] = sheet["document"]
        try:
            resp = client.get(f"/workspace/components/{sheet['part']}/download-markdown/", params=params, raw=True)
        except ApiError as exc:
            if exc.status == 404:
                return folder, None
            raise
        with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
            names = archive.namelist()
            md = next(n for n in names if "/" not in n and n.endswith(".md"))
            images = {n[len(IMAGES) + 1:]: archive.read(n) for n in names
                      if n.startswith(IMAGES + "/") and not n.endswith("/")}
            return folder, (archive.read(md).decode("utf-8"), images)
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        futures = {pool.submit(one, folder, sheet) for folder, sheet in folders.items()}
        for done, future in enumerate(as_completed(futures), 1):
            futures.discard(future)                 # let the images go once they are on disk
            folder, got = future.result()
            if got:
                yield (folder, *got)
            if len(folders) <= 20 or done % 10 == 0 or done == len(folders):
                say(f"  datasheets {done}/{len(folders)}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _put_images(folder, images):
    """Replace a datasheet's images/ folder with these PNGs (read-only, never merged)."""
    shutil.rmtree(folder, ignore_errors=True)
    for name, data in images.items():
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)


def _wanted(files):
    """A part's manifest files minus datasheet.md, which revisions recorded before
    the shared datasheet folders still list per part."""
    return {name: etag for name, etag in files.items() if name != MARKDOWN}


def _datasheets(repo, manifest):
    """{folder: {etag, part, document?}} the server lists -- the families' datasheets and
    their additional documents -- or {} when dsmd.toml turns markdown off."""
    if not repo.config()["markdown"]:
        return {}
    return {**(manifest.get("datasheets") or {}), **(manifest.get("documents") or {})}


def _sheets(repo):
    """{folder: etag} of the datasheets in the working copy."""
    return repo.state.setdefault("datasheets", {})


def _family_files(repo):
    """{folder: {name: etag}} of the family files in the working copy."""
    return repo.state.setdefault("families", {})


def _family_todo(repo, manifest):
    """{path: etag} of the family files (manifest `families`) the working copy lacks or holds older."""
    have = _family_files(repo)
    return {f"{folder}/{name}": etag for folder, names in (manifest.get("families") or {}).items()
            for name, etag in names.items() if have.get(folder, {}).get(name) != etag}


def _distributor_files(repo):
    """{path: etag} of the distributors.yaml files in the working copy."""
    return repo.state.setdefault("distributors", {})


def _listed_distributors(manifest):
    """{path: etag} of the distributors.yaml files the server lists; {} from an older server."""
    return {f"{folder}/{name}": etag for folder, names in (manifest.get("distributors") or {}).items()
            for name, etag in names.items()}


def _drop_family_files(repo, manifest, report):
    """Family files the server no longer lists; an edited one stays, untracked."""
    listed, have = manifest.get("families") or {}, _family_files(repo)
    for folder in list(have):
        for name in [n for n in have[folder] if n not in listed.get(folder, {})]:
            rel = f"{folder}/{name}"
            unmodified = _unmodified(repo, rel)
            if not unmodified:
                report["warnings"].append(f"{rel} has local edits; kept, untracked")
            repo.remove(rel, working=unmodified)
            del have[folder][name]
        if not have[folder]:
            del have[folder]


def _sync_pdfs(repo, client, manifest, say=_quiet):
    """Keep each family's PDF in its folder while dsmd.toml says `pdf = true`, else remove the
    ones it kept. The PDFs are read-only copies, never merged. Returns how many it holds."""
    listed = {}
    if repo.config()["pdf"]:
        listed = {**(manifest.get("pdfs") or {}),
                  **{folder: {**doc["pdf"], "part": doc["part"], "document": doc["document"]}
                     for folder, doc in (manifest.get("documents") or {}).items() if doc.get("pdf")}}
    have = repo.state.setdefault("pdfs", {})
    for folder in [f for f, kept in have.items() if listed.get(f, {}).get("name") != kept["name"]]:
        repo.working(f"{folder}/{have.pop(folder)['name']}").unlink(missing_ok=True)
    todo = {f: pdf for f, pdf in listed.items() if have.get(f, {}).get("etag") != pdf["etag"]}
    for done, (folder, pdf) in enumerate(todo.items(), 1):
        try:
            resp = client.get(f"/workspace/components/{pdf['part']}/download-pdf/", raw=True,
                              params={"document_uuid": pdf["document"]} if pdf.get("document") else None)
        except ApiError as exc:
            if exc.status == 404:
                continue
            raise
        target = repo.working(f"{folder}/{pdf['name']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(resp.content)
        have[folder] = {"name": pdf["name"], "etag": pdf["etag"]}
        if len(todo) <= 20 or done % 10 == 0 or done == len(todo):
            say(f"  PDFs {done}/{len(todo)}")
            repo.save()
    repo.save()
    return len(have)


# ----- clone ---------------------------------------------------------------------------

def resolve_workspace(client, ident):
    """A workspace by id or (case-insensitive) name among the caller's memberships."""
    if str(ident).isdigit():
        return {"id": int(ident), "name": None}
    workspaces = client.get("/workspaces/", workspace=False)
    hits = [w for w in workspaces if (w.get("name") or "").lower() == str(ident).lower()]
    if len(hits) != 1:
        names = ", ".join(f"{w['id']} {w.get('name')}" for w in workspaces)
        raise RepoError(f"no single workspace named {ident!r}; yours are: {names}")
    return hits[0]


def _cad_tool(client, workspace):
    """The workspace's CAD tool (`kicad`, `altium`, ...), which `cad = "workspace"` in
    dsmd.toml builds; None when the server does not say."""
    return (workspace if "cad_tool" in workspace else _workspace(client, workspace["id"])).get("cad_tool")


def _workspace(client, workspace_id):
    """The workspace as `/workspaces/` lists it; {} when the server does not say."""
    try:
        return next((w for w in client.get("/workspaces/", workspace=False) or [] if w.get("id") == workspace_id), {})
    except ApiError:
        return {}


def clone(client, workspace_ident, directory, parts=None, say=_quiet, cad=None):
    """`cad`: the CAD library to build, kept in dsmd.toml (None leaves what it says). Files reach the disk as they arrive and the state records them, so a clone
    that stops keeps its work: the same call on the same folder continues it. The
    cursor is set only at the end, and the working copy refuses fetch and push
    until then. A failed library step leaves a finished clone (`library_error`)."""
    say("Reading the workspace...")
    workspace = resolve_workspace(client, workspace_ident)
    client.workspace_id = workspace["id"]
    manifest = _manifest(client, parts=parts)
    cad_settings = {"cad_tool": _cad_tool(client, workspace), "cad_price_quantity": workspace.get("cad_price_quantity")}
    workspace = {**manifest["workspace"]}
    repo = Repo.unfinished(directory, client.server, workspace["id"])
    if repo:
        say(f"Continuing the clone in {repo.root}")
    else:
        repo = Repo.create(directory, client.server, {**workspace, **cad_settings})
    if cad is not None:
        repo.set_config(cad=cad)
    with repo.lock():
        repo.state.update(renderer=manifest["renderer"], sparse=parts or None, incomplete=True)
        repo.save()
        _say_pending(manifest, say)
        try:
            files, sheets = _clone_files(repo, client, manifest, say)
        except (ApiError, KeyboardInterrupt):
            say("Stopped; everything downloaded so far is kept. Run the same dsmd clone command to continue.")
            raise
        del repo.state["incomplete"]
        repo.state["cursor"] = manifest.get("cursor")
        repo.state["cad_epoch"] = manifest.get("cad_epoch")
        _remember_upstream(repo, manifest)
        repo.save()
        error = _try_library(repo, client, say)
    return {"root": str(repo.root), "workspace": workspace, "parts": len(manifest["parts"]), "files": files,
            "datasheets": sheets, "library_error": error}


def _clone_files(repo, client, manifest, say):
    """Bring the working copy to the manifest, skipping what an earlier try already
    wrote. Returns how many files and datasheets it now holds."""
    _drop_stale(repo, manifest)
    parts = repo.parts()
    wanted = {}
    for part in manifest["parts"]:
        entry = parts.setdefault(part["uuid"], {"path": part["path"], "files": {}})
        entry.update(path=part["path"], revision=part.get("revision"))
        for name, etag in _wanted(part["files"]).items():
            wanted[f"{part['path']}/{name}"] = (part["uuid"], name, etag)
    wanted.update({path: (None, path, etag) for path, etag in manifest["settings"].items()})

    def recorded(uuid, name):
        return parts[uuid]["files"].get(name) if uuid else repo.state["settings"].get(name)
    todo = [path for path, (uuid, name, etag) in wanted.items() if recorded(uuid, name) != etag]
    listed, have = _datasheets(repo, manifest), _sheets(repo)
    sheets = {folder: sheet for folder, sheet in listed.items() if have.get(folder) != sheet["etag"]}
    say(f"Cloning {repo.state.get('workspace_name')} ({len(manifest['parts'])} parts, {len(todo)} files, "
        f"{len(sheets)} datasheets) into {repo.root}")
    for batch in _download(client, todo, say):
        for path, got in batch.items():
            uuid, name, _ = wanted[path]
            repo.put(path, got["content"])
            (parts[uuid]["files"] if uuid else repo.state["settings"])[name] = got["etag"]
        repo.save()
    for done, (folder, text, images) in enumerate(_markdown(client, sheets, say), 1):
        repo.put(f"{folder}/{MARKDOWN}", text)
        shutil.rmtree(repo.working(folder) / IMAGES, ignore_errors=True)
        _put_images(repo.working(folder) / IMAGES, images)
        have[folder] = listed[folder]["etag"]
        if done % 10 == 0:
            repo.save()
    repo.save()
    family = _family_files(repo)
    for batch in _download(client, list(_family_todo(repo, manifest)), say):
        for path, got in batch.items():
            repo.put(path, got["content"])
            folder, name = path.rsplit("/", 1)
            family.setdefault(folder, {})[name] = got["etag"]
        repo.save()
    _sync_pdfs(repo, client, manifest, say)
    documents.pulled(repo, manifest, {"warnings": []})
    files = sum(recorded(uuid, name) is not None for uuid, name, _ in wanted.values())
    files += sum(len(names) for names in family.values())
    return files, sum(folder in have for folder in listed)


def _drop_stale(repo, manifest):
    """What an earlier try of a clone wrote that the server has since moved or removed."""
    parts, report = repo.parts(), {"warnings": []}
    listed = {part["uuid"]: part for part in manifest["parts"]}
    for uuid, entry in list(parts.items()):
        part = listed.get(uuid)
        if part and entry["path"] != part["path"] and repo.move(entry["path"], part["path"]):
            entry["path"] = part["path"]
            continue
        wanted = _wanted(part["files"]) if part and entry["path"] == part["path"] else {}
        for name in [n for n in entry["files"] if n not in wanted]:
            repo.remove(f"{entry['path']}/{name}")
            del entry["files"][name]
        if not part:
            del parts[uuid]
    sheets, have = _datasheets(repo, manifest), _sheets(repo)
    for folder in [f for f in have if f not in sheets]:
        _drop_datasheet(repo, folder, report)
        del have[folder]
    _drop_family_files(repo, manifest, report)


# ----- fetch / pull ----------------------------------------------------------------------

def fetch(repo, client, say=_quiet):
    """Download what changed on the server into .dsmd/incoming/ (not the working copy)."""
    _require_finished(repo)
    say("Checking the server for changes...")
    manifest = _manifest(client, repo, incremental=True)
    _say_pending(manifest, say)
    known = repo.parts()
    wanted = {}
    for part in manifest["parts"]:
        have = known.get(part["uuid"], {}).get("files", {})
        for name, etag in _wanted(part["files"]).items():
            if have.get(name) != etag:
                wanted[f"{part['path']}/{name}"] = f"{part['uuid']}/{name}"
    for path, etag in manifest["settings"].items():
        if repo.state["settings"].get(path) != etag:
            wanted[path] = path
    incoming = repo.dot / "incoming"
    shutil.rmtree(incoming, ignore_errors=True)
    pending = {}
    for batch in _download(client, list(wanted), say):
        for path, got in batch.items():
            repo.write(repo.incoming(wanted[path]), got["content"])
            pending[wanted[path]] = got["etag"]
    sheets, have = _datasheets(repo, manifest), _sheets(repo)
    changed = {folder: sheet for folder, sheet in sheets.items() if have.get(folder) != sheet["etag"]}
    pending_sheets = {}
    for folder, text, images in _markdown(client, changed, say):
        repo.write(repo.incoming(f"{folder}/{MARKDOWN}"), text)
        _put_images(repo.incoming(f"{folder}/{IMAGES}"), images)
        pending_sheets[folder] = sheets[folder]["etag"]
    pending_families = {}
    for batch in _download(client, list(_family_todo(repo, manifest)), say):
        for path, got in batch.items():
            repo.write(repo.incoming(path), got["content"])
            pending_families[path] = got["etag"]
    have_distributors, pending_distributors = _distributor_files(repo), {}
    changed_distributors = [path for path, etag in _listed_distributors(manifest).items()
                            if have_distributors.get(path) != etag]
    for batch in _download(client, changed_distributors, say):
        for path, got in batch.items():
            repo.write(repo.incoming(path), got["content"])
            pending_distributors[path] = got["etag"]
    repo.write(incoming / "manifest.json", json.dumps({"manifest": manifest, "pending": pending,
                                                       "datasheets": pending_sheets, "families": pending_families,
                                                       "distributors": pending_distributors}))
    _remember_upstream(repo, manifest)
    repo.save()
    new = [p for p in manifest["parts"] if p["uuid"] not in known]
    gone = _gone(manifest, known)
    moved = [p for p in manifest["parts"] if p["uuid"] in known and known[p["uuid"]]["path"] != p["path"]]
    changed_parts = {key.split("/", 1)[0] for key in pending if "/" in key and not key.startswith("settings/")}
    return {"changed_files": len(pending) + len(pending_families), "changed_parts": len(changed_parts - {p["uuid"] for p in new}),
            "new_parts": len(new), "removed_parts": len(gone), "moved_parts": len(moved),
            "changed_datasheets": len(pending_sheets), "changed_family_files": len(pending_families),
            "changed_distributor_files": len(pending_distributors),
            "upstream": upstream_notes(repo)}


def _remember_upstream(repo, manifest):
    """The manifest's `upstream` (whole on every answer): the parts whose public part moved,
    with the rows waiting for a decision. Kept in the state for an offline dsmd status.
    A server without it leaves nothing to show."""
    repo.state["upstream"] = manifest.get("upstream") or {}


def upstream_notes(repo):
    """[{uuid, path, public_revision, public_revision_base, from_revision, to_revision, rows}]
    for the tracked parts the last fetch said have news from their public part."""
    parts = repo.parts()
    return sorted(({"uuid": uuid, "path": parts[uuid]["path"], **note}
                   for uuid, note in (repo.state.get("upstream") or {}).items() if uuid in parts),
                  key=lambda note: note["path"])


def _gone(manifest, known):
    """The known parts the server no longer has: listed in `deleted` by an
    incremental manifest, absent from a full one."""
    if manifest.get("delta"):
        return [u for u in manifest.get("deleted", []) if u in known]
    listed = {p["uuid"] for p in manifest["parts"]}
    return [u for u in known if u not in listed]


def _merge_into(repo, rel, name, server_text, editable, report):
    """Bring one pulled file into the working copy and base (3.5)."""
    base, local = repo.read(repo.base(rel)), repo.read(repo.working(rel))
    if local is None or local == base or local == server_text:
        repo.put(rel, server_text)
        return
    if not editable:
        repo.write(repo.working(rel + ".local"), local)
        repo.put(rel, server_text)
        report["saved_local"].append(rel + ".local")
        return
    text, conflicts = merge(name, base, local, server_text)
    repo.write(repo.working(rel), text)
    repo.write(repo.base(rel), server_text)
    if conflicts:
        report["conflicts"].append({"path": rel, "conflicts": conflicts})
    elif text != server_text:
        report["merged"].append(rel)


def _unmodified(repo, rel):
    return repo.read(repo.working(rel)) == repo.read(repo.base(rel))


def pull(repo, client, *, rebuild_library=False, say=_quiet):
    report_ = status(repo)
    conflicted = [f["path"] for p in report_["parts"] for f in p["files"] if f["state"] == "conflicted"]
    conflicted += [f["path"] for f in report_["families"] if f["state"] == "conflicted"]
    if conflicted:
        raise RepoError("resolve the conflict markers first (or dsmd restore the file):\n  " + "\n  ".join(conflicted))
    summary = fetch(repo, client, say)
    saved = json.loads(repo.read(repo.dot / "incoming" / "manifest.json"))
    manifest, pending = saved["manifest"], saved["pending"]
    report = {**summary, "conflicts": [], "merged": [], "saved_local": [], "kept": [], "warnings": []}
    parts = repo.parts()
    # the parts whose CAD may have moved: a new revision (a file, the datasheet link, ...)
    revised = {p["uuid"] for p in manifest["parts"] if (parts.get(p["uuid"]) or {}).get("revision") != p.get("revision")}
    gone = _gone(manifest, parts)
    _drop_part_copies(repo, report)
    for part in manifest["parts"]:
        uuid = part["uuid"]
        entry = parts.get(uuid)
        if entry is not None and entry["path"] != part["path"]:
            if repo.move(entry["path"], part["path"]):
                say(f"  moved {entry['path']} -> {part['path']}")
                entry["path"] = part["path"]
            else:
                report["warnings"].append(f"{part['path']} exists locally; {entry['path']} was not moved")
                continue
        if entry is None:
            entry = parts[uuid] = {"path": part["path"], "files": {}}
        entry["revision"] = part.get("revision")
        wanted = _wanted(part["files"])
        for name in list(entry["files"]):
            if name not in wanted:                          # the server no longer has this file
                rel = f"{entry['path']}/{name}"
                repo.remove(rel, working=_unmodified(repo, rel))
                del entry["files"][name]
        for name in wanted:
            key = f"{uuid}/{name}"
            if key not in pending:
                continue
            rel = f"{entry['path']}/{name}"
            _merge_into(repo, rel, name, repo.read(repo.incoming(key)), name in EDITABLE, report)
            entry["files"][name] = pending[key]
    for path in manifest["settings"]:
        if path in pending:
            _merge_into(repo, path, path, repo.read(repo.incoming(path)), True, report)
            repo.state["settings"][path] = pending[path]
    dropped = [path for path in repo.state["settings"] if path not in manifest["settings"]]
    for path in dropped:
        _drop_setting(repo, path, report)
    _pull_datasheets(repo, _datasheets(repo, manifest), saved.get("datasheets") or {}, report)
    family = _family_files(repo)
    for path, etag in (saved.get("families") or {}).items():
        folder, name = path.rsplit("/", 1)
        _merge_into(repo, path, name, repo.read(repo.incoming(path)), True, report)
        family.setdefault(folder, {})[name] = etag
    _drop_family_files(repo, manifest, report)
    pdfs_before = json.dumps(repo.state.get("pdfs") or {}, sort_keys=True)
    report["pdfs"] = _sync_pdfs(repo, client, manifest, say)
    documents.pulled(repo, manifest, report)
    for uuid in gone:
        entry = parts.pop(uuid)
        dirty = [n for n in entry["files"] if not _unmodified(repo, f"{entry['path']}/{n}")]
        if not dirty:                       # dsmd package's drawing goes with the folder
            repo.working(f"{entry['path']}/package.png").unlink(missing_ok=True)
        for name in entry["files"]:
            repo.remove(f"{entry['path']}/{name}", working=not dirty)
        if dirty:
            report["kept"].append(entry["path"])
            report["warnings"].append(f"{entry['path']} was removed on the server but has local edits; kept, untracked")
    # distributors.yaml is the server's, never pushed: written as sent, dropped once unlisted
    have = _distributor_files(repo)
    for path, etag in (saved.get("distributors") or {}).items():
        repo.put(path, repo.read(repo.incoming(path)))
        have[path] = etag
    listed = _listed_distributors(manifest)
    for path in [p for p in have if p not in listed]:
        repo.remove(path)
        del have[path]
    repo.state["renderer"] = manifest["renderer"]
    repo.state["cursor"] = manifest.get("cursor")
    repo.state["cad_epoch"] = manifest.get("cad_epoch")
    # a delta lists only what moved; a full manifest (sparse copy, older server) re-reads every part's CAD
    _mark_library(repo, revised if manifest["delta"] else None, gone)
    repo.save()
    shutil.rmtree(repo.dot / "incoming", ignore_errors=True)
    changed = summary["changed_files"] or summary["new_parts"] or summary["removed_parts"] or dropped
    _refresh_cad_settings(repo, client, say)
    report["library_built"] = bool(changed or rebuild_library or library_missing(repo) or revised or gone
                                   or repo.state.get("cad_epoch") != repo.state.get("library_epoch"))
    if report["library_built"]:
        if rebuild_library:
            _mark_library(repo, None)
        report["library_error"] = _try_library(repo, client, say)
        if report["library_error"]:
            report["warnings"].append(report["library_error"])
    report["up_to_date"] = not (changed or report["library_built"] or summary["changed_datasheets"]
                                or summary["moved_parts"] or report["conflicts"]
                                or json.dumps(repo.state.get("pdfs") or {}, sort_keys=True) != pdfs_before)
    return report


def _drop_setting(repo, path, report):
    """A settings file the server no longer lists (a mapping renamed or deleted,
    or the single settings/mapping.yaml of older versions). Edits move to a
    .local file: left in place, a mapping file would read as a new mapping."""
    text = repo.read(repo.working(path))
    if text is not None and not _unmodified(repo, path):
        repo.write(repo.working(path + ".local"), text)
        report["warnings"].append(f"{path} is gone from the server but had local edits; saved as {path}.local. "
                                  f"Redo them in the matching file under {SETTINGS_DIR}")
    repo.remove(path)
    del repo.state["settings"][path]


def _drop_datasheet(repo, folder, report):
    """Remove a datasheet.md and its images/; an edited datasheet.md stays, untracked."""
    rel = f"{folder}/{MARKDOWN}"
    unmodified = _unmodified(repo, rel)
    if unmodified:
        shutil.rmtree(repo.working(f"{folder}/{IMAGES}"), ignore_errors=True)
    else:
        report["warnings"].append(f"{rel} has local edits; kept, untracked")
    repo.remove(rel, working=unmodified)


def _drop_part_copies(repo, report):
    """Clones made before the shared datasheet folders hold a datasheet.md and an
    images/ folder in every part folder: remove them (once; the state forgets them)."""
    for entry in repo.parts().values():
        if entry["files"].pop(MARKDOWN, None) is not None:
            _drop_datasheet(repo, entry["path"], report)


def _pull_datasheets(repo, listed, pending, report):
    """Bring the fetched datasheets in and drop the ones the server no longer lists."""
    have = _sheets(repo)
    for folder, etag in pending.items():
        rel = f"{folder}/{MARKDOWN}"
        _merge_into(repo, rel, MARKDOWN, repo.read(repo.incoming(rel)), True, report)
        shutil.rmtree(repo.working(folder) / IMAGES, ignore_errors=True)
        if repo.incoming(f"{folder}/{IMAGES}").is_dir():
            shutil.copytree(repo.incoming(f"{folder}/{IMAGES}"), repo.working(folder) / IMAGES)
        have[folder] = etag
    for folder in [f for f in have if f not in listed]:
        _drop_datasheet(repo, folder, report)
        del have[folder]


def _refresh_cad_settings(repo, client, say):
    """Re-read the workspace's CAD tool and the quantity its library prices are for, so a
    change made on the web reaches the next pull."""
    workspace = _workspace(client, repo.state["workspace_id"])
    tool, quantity = workspace.get("cad_tool"), workspace.get("cad_price_quantity")
    if quantity and quantity != repo.state.get("price_quantity", 1000):     # 1000: before it was a setting
        repo.state["library_pending"] = True
        say(f"Library prices are now for {quantity:,} pcs")
    if quantity:
        repo.state["price_quantity"] = quantity
        repo.save()
    if tool and tool != repo.state.get("workspace_cad_tool"):
        repo.state["workspace_cad_tool"] = tool
        repo.save()
        if repo.config()["cad"] == "workspace":
            say(f"The workspace's CAD tool is now {CAD_TOOL_NAMES.get(tool, tool)}")


def library_formats(repo):
    """The CAD formats library/ builds: dsmd.toml's `cad`, with "workspace" read as the
    workspace's CAD tool as last seen. A tool dsmd cannot build yet, or none known, is KiCad."""
    cad = repo.config()["cad"]
    if cad == "workspace":
        tool = repo.state.get("workspace_cad_tool")
        return [tool if tool in library.CAD_FORMATS else "kicad"]
    picked = {str(name).lower() for name in ([cad] if isinstance(cad, str) else cad)}
    return [name for name in library.CAD_FORMATS if name in picked]


def _mark_library(repo, changed, gone=()):
    """Note the parts whose CAD the next library build re-reads (None: all of them). Kept in the
    state until a build finishes, so a pull whose build failed loses none."""
    dirty = repo.state.get("library_dirty") or {"changed": [], "gone": []}
    if changed is None or dirty["changed"] is None:
        dirty["changed"] = None
    else:
        dirty["changed"] = sorted(set(dirty["changed"]) | set(changed))
    dirty["gone"] = sorted(set(dirty["gone"]) | set(gone))
    repo.state["library_dirty"] = dirty


def build_library(repo, client, say=_quiet):
    """`library_pending` stays set until a build finishes, so the next pull tries again. Only
    the parts `_mark_library` noted are re-read, unless the server's cad_epoch moved since the
    last build or none finished (Redmine #1240)."""
    cfg, formats = repo.config(), library_formats(repo)
    tool = repo.state.get("workspace_cad_tool")
    if cfg["cad"] == "workspace" and tool and tool not in library.CAD_FORMATS:
        say(f"The workspace's CAD tool is {CAD_TOOL_NAMES.get(tool, tool)}, which dsmd cannot build yet; "
            "building the KiCad library")
    repo.state["library_pending"] = True
    repo.save()
    dirty = repo.state.get("library_dirty") or {"changed": [], "gone": []}
    # the SQLite rows come from the pulled part files (the base copy, the server's version)
    components = [library.read_component(repo.read(repo.base(f"{entry['path']}/part.yaml")),
                                         repo.read(repo.base(f"{entry['path']}/parameters.jsonl")))
                  for entry in repo.parts().values()]
    result = library.build(client, str(repo.working(LIBRARY_DIR)), components=components,
                           formats=formats, sqlite=cfg["sqlite"],
                           cache_dir=str(repo.dot / "cache"), say=say,
                           delta={"epoch": repo.state.get("cad_epoch"), **dirty})
    repo.state["library"] = result["files"]
    repo.state["library_outputs"] = {"cad": formats, "sqlite": cfg["sqlite"]}
    repo.state["library_epoch"] = repo.state.get("cad_epoch")
    for key in ("library_pending", "library_dirty"):
        repo.state.pop(key, None)
    repo.save()
    return result


def _try_library(repo, client, say):
    """Build library/; a server failure is a message, not an error: the parts and datasheets are in place."""
    try:
        build_library(repo, client, say)
    except ApiError as exc:
        return f"library/ was not built ({exc}); the parts and datasheets are in place, retry with dsmd pull --library"
    return None


def library_missing(repo):
    """library/ should exist and does not, its last build did not finish, or the outputs
    chosen in dsmd.toml are not the ones it holds."""
    cfg, formats = repo.config(), library_formats(repo)
    if not (formats or cfg["sqlite"]):
        return False
    folder = repo.working(LIBRARY_DIR)
    # what the last build made: before 2.9.1 always KiCad; 2.9.1 kept a switch per format
    built = repo.state.get("library_outputs") or {"cad": ["kicad"], "sqlite": cfg["sqlite"]}
    if "cad" not in built:
        built = {"cad": [name for name in library.CAD_FORMATS if built.get(name)], "sqlite": built.get("sqlite")}
    return (bool(repo.state.get("library_pending")) or not folder.is_dir() or not any(folder.iterdir())
            or built["cad"] != formats or bool(built["sqlite"]) != cfg["sqlite"])


def _resume_command(repo):
    return f"dsmd clone {repo.state['workspace_id']} {repo.root} --server {repo.state['server']}"


def _require_finished(repo):
    if repo.state.get("incomplete"):
        raise RepoError(f"this clone did not finish; continue it with: {_resume_command(repo)}")


# ----- status / diff / restore ----------------------------------------------------------------

def _file_state(repo, rel, name):
    local, base = repo.read(repo.working(rel)), repo.read(repo.base(rel))
    if local is None:
        return "deleted"
    if local == base:
        return None
    if has_conflict(local):
        return "conflicted"
    return "modified" if name in (*EDITABLE, MARKDOWN, *FAMILY_FILES) or name.startswith(SETTINGS_DIR) \
        else "read-only-edited"


def _new_mappings(repo):
    """Mapping files the user added: the server has not seen them, so it has not named them."""
    tracked = repo.state.get("settings", {})
    folder = repo.working(MAPPINGS_DIR)
    found = sorted(f"{MAPPINGS_DIR}/{p.name}" for p in folder.glob("*.yaml")) if folder.is_dir() else []
    return [rel for rel in found if rel not in tracked]


def status(repo):
    parts, tracked = [], set()
    for uuid, entry in sorted(repo.parts().items(), key=lambda kv: kv[1]["path"]):
        tracked.add(entry["path"])
        files = []
        for name in sorted(entry["files"]):
            rel = f"{entry['path']}/{name}"
            state = _file_state(repo, rel, name)
            if state:
                files.append({"name": name, "path": rel, "state": state})
            if repo.working(rel + ".local").exists():
                files.append({"name": name + ".local", "path": rel + ".local", "state": "saved-local-copy"})
        if files:
            parts.append({"uuid": uuid, "path": entry["path"], "files": files})
    settings = []
    for rel in sorted(repo.state.get("settings", {})):
        state = _file_state(repo, rel, rel)
        if state:
            settings.append({"path": rel, "state": state})
    settings += [{"path": rel, "state": "new"} for rel in _new_mappings(repo)]
    extra = documents.status(repo)
    removed = {d["path"] for d in extra if d["state"] == "deleted"}
    datasheets = []
    for folder in sorted(f for f in repo.state.get("datasheets", {}) if f not in removed):
        rel = f"{folder}/{MARKDOWN}"
        state = _file_state(repo, rel, MARKDOWN)
        if state:
            datasheets.append({"path": rel, "state": state})
        if repo.working(rel + ".local").exists():
            datasheets.append({"path": rel + ".local", "state": "saved-local-copy"})
    families = []
    for folder in sorted(_family_files(repo)):
        for name in sorted(_family_files(repo)[folder]):
            rel = f"{folder}/{name}"
            state = _file_state(repo, rel, name)
            if state:
                families.append({"path": rel, "state": state})
    untracked = []
    parts_dir = repo.working("parts")
    if parts_dir.is_dir():
        # parts/<family>/<part>; the family folder's own images/ and documents/ hold its datasheets
        for family in sorted(p for p in parts_dir.iterdir() if p.is_dir()):
            for folder in sorted(p for p in family.iterdir() if p.is_dir() and p.name not in (IMAGES, DOCUMENTS)):
                rel = f"parts/{family.name}/{folder.name}"
                if rel not in tracked:
                    untracked.append(rel)
    generated = [f"{LIBRARY_DIR}/{rel}" for rel in library.edited(str(repo.working(LIBRARY_DIR)), repo.state.get("library"))]
    to_push = documents.to_push(extra)
    incomplete, missing = bool(repo.state.get("incomplete")), library_missing(repo)
    return {"workspace": {"id": repo.state["workspace_id"], "name": repo.state.get("workspace_name")},
            "server": repo.state["server"], "parts": parts, "settings": settings, "datasheets": datasheets,
            "families": families, "documents": extra, "untracked": untracked, "generated_edited": generated,
            "upstream": upstream_notes(repo), "incomplete": _resume_command(repo) if incomplete else None,
            "library_missing": missing,
            "nothing_to_push": not (parts or settings or datasheets or families or to_push or generated),
            "clean": not (parts or settings or datasheets or families or to_push or generated or incomplete or missing)}


def _selected(repo, target):
    """Tracked file paths matching a part identifier or a path prefix (all when target is None)."""
    paths = [f"{e['path']}/{n}" for e in repo.parts().values() for n in e["files"]]
    paths += list(repo.state.get("settings", {})) + _new_mappings(repo)
    paths += [f"{folder}/{MARKDOWN}" for folder in repo.state.get("datasheets", {})]
    paths += [f"{folder}/{name}" for folder, names in _family_files(repo).items() for name in names]
    paths += [d["path"] for d in documents.to_push(documents.status(repo))]
    if not target:
        return paths
    rel = os.path.relpath(os.path.abspath(target), repo.root) if os.path.exists(target) else target.rstrip("/")
    hits = [p for p in paths if p == rel or p.startswith(rel + "/")]
    if hits:
        return hits
    uuid = repo.resolve(target)
    folder = repo.parts()[uuid]["path"]
    return [p for p in paths if p.startswith(folder + "/")]


def diff(repo, target=None):
    out, extra = [], {d["path"]: d["state"] for d in documents.status(repo)}
    for rel in _selected(repo, target):
        if rel in extra:
            sides = ("/dev/null", f"b/{rel}") if extra[rel] == "new" else (f"a/{rel}", "/dev/null")
            out.append("Binary files {} and {} differ\n".format(*sides))
            continue
        local, base = repo.read(repo.working(rel)), repo.read(repo.base(rel))
        if local == base:
            continue
        out.extend(difflib.unified_diff((base or "").splitlines(keepends=True), (local or "").splitlines(keepends=True),
                                        f"a/{rel}", f"b/{rel}"))
    return "".join(line if line.endswith("\n") else line + "\n" for line in out)


def restore(repo, target=None):
    restored, extra = [], {d["path"]: d["state"] for d in documents.status(repo)}
    for rel in _selected(repo, target):
        if rel in extra:
            if extra[rel] == "deleted" and rel not in repo.state.get("uploads", {}):
                documents.restore(repo, rel)
                repo.save()
                restored.append(f"{rel} (dsmd pull brings its figures and PDF back)")
            continue
        base = repo.read(repo.base(rel))
        if base is not None and repo.read(repo.working(rel)) != base:
            repo.write(repo.working(rel), base)
            restored.append(rel)
    return restored


# ----- push ---------------------------------------------------------------------------------

class PushRefused(RepoError):
    pass


def push(repo, client, message, say=_quiet):
    _require_finished(repo)
    report = status(repo)
    blocked = [f["path"] for p in report["parts"] for f in p["files"] if f["state"] in ("read-only-edited", "conflicted")]
    blocked += [s["path"] for s in report["datasheets"] if s["state"] == "deleted"]
    blocked += [s["path"] for s in report["settings"] + report["datasheets"]
                if s["state"] in ("read-only-edited", "conflicted")]
    blocked += [f["path"] for f in report["families"] if f["state"] in ("conflicted", "deleted")]
    if blocked:
        raise PushRefused("nothing was pushed; fix these first (dsmd restore <path> for read-only files, "
                          "resolve the conflict markers otherwise):\n  " + "\n  ".join(blocked))
    items = []
    for part in report["parts"]:
        entry = repo.parts()[part["uuid"]]
        files = {}
        for f in part["files"]:
            if f["state"] == "modified":
                files[f["name"]] = {"base_etag": entry["files"][f["name"]],
                                    "content": repo.read(repo.working(f["path"]))}
        if files:
            items.append({"uuid": part["uuid"], "files": files})
    settings = {}
    for s in report["settings"]:
        path, state = s["path"], s["state"]
        if state == "modified":
            settings[path] = {"base_etag": repo.state["settings"][path], "content": repo.read(repo.working(path))}
        elif state == "new":
            settings[path] = {"base_etag": None, "content": repo.read(repo.working(path))}
        elif state == "deleted" and path.startswith(MAPPINGS_DIR + "/"):
            settings[path] = {"base_etag": repo.state["settings"][path], "delete": True}
    sheets = {s["path"][:-len(MARKDOWN) - 1]: s["path"] for s in report["datasheets"] if s["state"] == "modified"}
    datasheets = {folder: {"base_etag": _sheets(repo)[folder], "content": repo.read(repo.working(rel))}
                  for folder, rel in sheets.items()}
    families = {}
    for f in report["families"]:
        if f["state"] == "modified":
            folder, name = f["path"].rsplit("/", 1)
            families.setdefault(folder, {"files": {}})["files"][name] = {
                "base_etag": _family_files(repo)[folder][name], "content": repo.read(repo.working(f["path"]))}
    result = {"applied": [], "stale": [], "rejected": []}
    extra = documents.to_push(report["documents"])
    if not items and not settings and not datasheets and not families and not extra:
        return result
    cad_changed, cad_parts = False, set()
    # one request when only settings changed; none when only datasheets did (an empty push is a 400)
    for start in range(0, len(items) or (1 if settings else 0), BATCH_PARTS):
        batch = items[start:start + BATCH_PARTS]
        body = {"message": message, "parts": batch}
        if start == 0 and settings:
            body["settings"] = settings          # applied before the parts, so new categories exist for them
        response = client.post(f"{SYNC}/push/", body)
        for outcome in response.get("settings") or []:
            path = outcome["path"]
            result.setdefault(outcome["status"], []).append({"path": path, "errors": outcome.get("errors") or []})
            if outcome["status"] == "applied":
                served_files = outcome.get("files") or {}
                if path not in served_files:    # deleted, or the server named it: renamed or new
                    repo.remove(path)
                    repo.state["settings"].pop(path, None)
                for served, file in served_files.items():
                    repo.put(served, file["content"])
                    repo.state["settings"][served] = file["etag"]
                cad_changed = True               # the mapping and symbol style feed the KiCad library
                cad_parts = None
        sent = {item["uuid"]: item for item in batch}
        for outcome in response["parts"]:
            uuid = outcome["uuid"]
            entry = repo.parts().get(uuid, {"path": uuid, "files": {}})
            line = {"uuid": uuid, "path": entry["path"], "errors": outcome.get("errors") or []}
            if outcome.get("upstream"):
                line["upstream"] = outcome["upstream"]
            result.setdefault(outcome["status"], []).append(line)
            if outcome["status"] != "applied":
                continue
            for path, body in (outcome.get("files") or {}).items():
                name = path.rsplit("/", 1)[-1]
                repo.put(f"{entry['path']}/{name}", body["content"])
                entry["files"][name] = body["etag"]
            if {"pins.csv", "cad.yaml"} & set(sent[uuid]["files"]):
                cad_changed = True
                if cad_parts is not None:
                    cad_parts.add(uuid)
    folders = sorted(datasheets)
    for start in range(0, len(folders), BATCH_PARTS):      # after the parts: a part edit can rename a folder
        batch = {folder: datasheets[folder] for folder in folders[start:start + BATCH_PARTS]}
        response = client.post(f"{SYNC}/push/", {"message": message, "datasheets": batch})
        for outcome in response.get("datasheets") or []:
            rel = f"{outcome['path']}/{MARKDOWN}"
            result.setdefault(outcome["status"], []).append({"path": rel, "errors": outcome.get("errors") or []})
            if outcome["status"] == "applied":
                repo.put(rel, outcome["content"])
                _sheets(repo)[outcome["path"]] = outcome["etag"]
    added_parts = False
    folders = sorted(families)
    for start in range(0, len(folders), BATCH_PARTS):      # last, like the datasheets
        batch = {folder: families[folder] for folder in folders[start:start + BATCH_PARTS]}
        response = client.post(f"{SYNC}/push/", {"message": message, "families": batch})
        for outcome in response.get("families") or []:
            folder = outcome["path"]
            result.setdefault(outcome["status"], []).append({"path": folder, "errors": outcome.get("errors") or []})
            if outcome["status"] != "applied":
                continue
            for name, file in (outcome.get("files") or {}).items():
                repo.put(f"{folder}/{name}", file["content"])
                _family_files(repo).setdefault(folder, {})[name] = file["etag"]
            added_parts |= "ordering.csv" in batch[folder]["files"]
    documents.push(repo, client, extra, result, say)
    repo.save()
    if added_parts:                 # a new ordering row is a new part: bring its folder in
        result["pull"] = pull(repo, client, say=say)
    elif cad_changed:
        _mark_library(repo, cad_parts)
        build_library(repo, client, say)
    return result


# ----- upstream: the public part moved -----------------------------------------------------------

def upstream_show(repo, client, ident):
    """The part's open update from its public part ({uuid, from_revision, to_revision, rows}) or None."""
    uuid = repo.resolve(ident)
    update = client.get(f"/workspace/components/{uuid}/revisions/").get("upstream_update")
    _note_rows(repo, uuid, update)
    repo.save()
    return {"uuid": uuid, "path": repo.parts()[uuid]["path"], "upstream_update": update}


def upstream_decide(repo, client, ident, take=(), keep=(), say=_quiet):
    """Take the public value of rows (`k`) or keep the part's own. Taken rows change the
    part on the server, so a pull follows."""
    _require_finished(repo)
    shown = upstream_show(repo, client, ident)
    update, uuid = shown["upstream_update"], shown["uuid"]
    if update is None:
        raise RepoError(f"{shown['path']} has no update from its public part to decide")
    offered = [row["k"] for row in update["rows"]]
    take, keep = (offered if take == "all" else list(take)), (offered if keep == "all" else list(keep))
    unknown = sorted((set(take) | set(keep)) - set(offered))
    if unknown:
        raise RepoError(f"not offered for {shown['path']}: {', '.join(unknown)}; dsmd upstream {ident} lists them")
    left = client.post(f"/workspace/components/{uuid}/upstream/", {"take": take, "keep": keep}).get("upstream_update")
    _note_rows(repo, uuid, left)
    repo.save()
    out = {**shown, "taken": take, "kept": keep, "upstream_update": left}
    if take:
        out["pull"] = pull(repo, client, say=say)
    return out


def _note_rows(repo, uuid, update):
    """Bring the remembered note of one part up to date with what the server just said."""
    notes = repo.state.setdefault("upstream", {})
    if update is None:
        notes.pop(uuid, None)
    else:
        notes[uuid] = {**notes.get(uuid, {}), "from_revision": update["from_revision"],
                       "to_revision": update["to_revision"], "rows": len(update["rows"])}


# ----- log / parts / pdf / open ------------------------------------------------------------------

def log(repo, client, target=None, page=1):
    params = {"page": page}
    if target:
        params["part"] = repo.resolve(target)
    return client.get(f"{SYNC}/log/", params=params)


def part_add(repo, client, part_number, manufacturer=None, say=_quiet):
    _require_finished(repo)
    found = client.get("/public/search/", params={"q": part_number, "limit": 50}, workspace=False)
    rows = [r for r in found.get("components") or [] if (r.get("part_number") or "").lower() == part_number.lower()]
    if manufacturer:
        rows = [r for r in rows if manufacturer.lower() in (r.get("manufacturer") or "").lower()]
    if not rows:
        raise RepoError(f"{part_number} is not in the public catalogue"
                        + (f" for manufacturer {manufacturer}" if manufacturer else ""))
    if len(rows) > 1:
        options = ", ".join(sorted({r.get("manufacturer") or "?" for r in rows}))
        raise RepoError(f"{part_number} exists for several manufacturers ({options}); pass --manufacturer")
    created = client.post("/workspace/components/", {"public_component_uuid": rows[0]["uuid"]})
    uuid = (created or {}).get("uuid")
    say(f"Added {part_number} ({rows[0].get('manufacturer')}) to the workspace")
    if repo.state.get("sparse") and uuid:
        repo.state["sparse"].append(uuid)
        repo.save()
    return {"uuid": uuid, "public_uuid": rows[0]["uuid"], "pull": pull(repo, client, say=say)}


def part_add_like(repo, client, like, part_numbers, publish=True, say=_quiet):
    """More part numbers of `like`'s datasheet as parts of their own in its family (the web's
    Add part numbers): no digitisation, each starts from `like`'s parameters. With `publish` a
    part number the catalogue lacks joins the public family too (only the number). Pulls after."""
    _require_finished(repo)
    uuid = repo.resolve(like)
    result = client.post(f"/workspace/components/{uuid}/siblings/", {"part_numbers": list(part_numbers), "publish": publish})
    created = result.get("created") or []
    if repo.state.get("sparse"):
        repo.state["sparse"] += [row["private_component_uuid"] for row in created if row.get("private_component_uuid")]
        repo.save()
    for row in created:
        say(f"Added {row['part_number']} to the family of {repo.parts()[uuid]['path'].rsplit('/', 1)[-1]}")
    return {**result, "pull": pull(repo, client, say=say) if created else None}


def part_rm(repo, client, ident, say=_quiet):
    _require_finished(repo)
    uuid = repo.resolve(ident)
    client.delete(f"/workspace/components/{uuid}/")
    say(f"Removed {repo.parts()[uuid]['path']} from the workspace")
    if repo.state.get("sparse") and uuid in repo.state["sparse"]:
        repo.state["sparse"].remove(uuid)
        repo.save()
    return {"uuid": uuid, "pull": pull(repo, client, say=say)}


def flag_removal(repo, client, part_number, family_of=None, reason=""):
    """Suggest removing a part number from the public library, as the web's flag on
    an ordering row; an instance admin decides. `family_of` names a workspace part
    of its family when the part number has no part of its own here."""
    uuid = repo.resolve(family_of or part_number)
    if not family_of:
        path = repo.parts()[uuid]["path"]
        part_number = repo._part_number(path) or path.rsplit("/", 1)[-1]
    done = client.post(f"/workspace/components/{uuid}/removal-requests/",
                       {"part_number": part_number, "reason": reason or ""})
    return {"part_number": part_number, **(done or {})}


def pdf(repo, client, ident):
    uuid = repo.resolve(ident)
    family = repo.parts()[uuid]["path"].rsplit("/", 1)[0]
    kept = repo.state.get("pdfs", {}).get(family)
    if kept and repo.working(f"{family}/{kept['name']}").exists():
        return str(repo.working(f"{family}/{kept['name']}"))
    resp = client.get(f"/workspace/components/{uuid}/download-pdf/", raw=True)
    name = repo.parts()[uuid]["path"].rsplit("/", 1)[-1]
    target = repo.dot / "cache" / f"{name}.pdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(resp.content)
    return str(target)


def categories(client):
    """The catalogue's categories -- the ids a mapping file's category_map is keyed by."""
    return client.get("/workspace/mappings/system-categories/")["categories"]


FEEDBACK_KINDS = ("bug", "suggestion", "praise", "other")


def feedback(client, message, kind="other"):
    """Send a note to the datasheets.md team -- the channel the MCP's send_feedback uses."""
    return client.post("/mcp/feedback/", {"message": message, "kind": kind, "tool": "dsmd",
                                          "context": {"client": f"dsmd {__version__}"}})


REVIEW_SECTION, REVIEW_PREFIX = "cad_review", "cad:"


def _line(obj):
    """A parameters.jsonl line as the server writes it, so a confirm diffs as one word."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def confirm(repo, ident, items=(), undo=False):
    """Mark review items of a part `confirmed` (or `unchecked` with `undo`) in its working
    parameters.jsonl; `dsmd push` sends them. An item is a CAD review item (`pin_map` or
    `cad:pin_map`) or a parameter row's `k`. No items: list the part's CAD review items."""
    uuid = repo.resolve(ident)
    rel = f"{repo.parts()[uuid]['path']}/parameters.jsonl"
    text = repo.read(repo.working(rel))
    if text is None:
        raise RepoError(f"{rel} is missing; run dsmd restore {rel}")
    if has_conflict(text):
        raise RepoError(f"{rel} has conflict markers; resolve them first")
    lines = text.splitlines()
    rows = {}
    for index, raw in enumerate(lines):
        try:
            obj = json.loads(raw) if raw.strip() else None
        except ValueError:
            raise RepoError(f"{rel}:{index + 1} is not valid JSON; fix it first") from None
        if isinstance(obj, dict) and obj.get("k"):
            rows[obj["k"]] = (index, obj)
    review = [obj for _, obj in rows.values() if obj.get("section") == REVIEW_SECTION]
    if not items:
        return {"path": rel, "items": [{"item": obj["k"][len(REVIEW_PREFIX):], **obj} for obj in review], "changed": []}
    want = "unchecked" if undo else "confirmed"
    changed = []
    for item in items:
        key = item if item in rows else REVIEW_PREFIX + item
        if key not in rows:
            names = ", ".join(obj["k"][len(REVIEW_PREFIX):] for obj in review) or "none (no CAD, or run dsmd pull)"
            raise RepoError(f"{rel} has no item {item!r}; CAD review items: {names}")
        index, obj = rows[key]
        if obj.get("review") == "edited":
            if undo:
                raise RepoError(f"{key} was edited, which confirms it; it cannot be unchecked")
            continue
        if obj.get("review") != want:
            obj["review"] = want
            lines[index] = _line(obj)
            changed.append(key)
    if changed:
        repo.write(repo.working(rel), "\n".join(lines) + "\n")
    return {"path": rel, "items": [{"item": obj["k"][len(REVIEW_PREFIX):], **obj} for obj in review], "changed": changed}


def web_url(repo, ident):
    uuid = repo.resolve(ident)
    text = repo.read(repo.base(f"{repo.parts()[uuid]['path']}/part.yaml")) or "{}"
    return (yaml.safe_load(text) or {}).get("web_url")


def open_part(repo, ident):
    url = web_url(repo, ident)
    if not url:
        raise RepoError("this part has no web page recorded; run dsmd pull")
    webbrowser.open(url)
    return url


__all__ = ["ApiError", "RepoError", "PushRefused", "clone", "fetch", "pull", "status", "diff", "restore",
           "push", "log", "part_add", "part_rm", "confirm", "pdf", "open_part", "build_library", "resolve_workspace", "feedback", "categories"]
