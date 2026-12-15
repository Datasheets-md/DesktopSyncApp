"""`dsmd` -- a git-like working copy of a datasheets.md workspace.

Exit codes: 0 ok; 1 error; 2 completed, but with conflicts, stale/rejected parts or no library/.
"""
import argparse
import json
import os
import sys
from importlib import resources

import requests

from . import __version__, auth, footprint_view, package_view, sync, update
from .http import ApiError, Client
from .repo import Repo, RepoError

EXIT_OK, EXIT_ERROR, EXIT_PARTIAL = 0, 1, 2


class Output:
    def __init__(self, as_json=False, quiet=False):
        self.as_json, self.quiet = as_json, quiet

    def say(self, *lines):
        """Progress: stderr, so --json stdout stays one document."""
        if not self.quiet:
            for line in lines:
                print(line, file=sys.stderr)

    def result(self, data, text=None):
        if self.as_json:
            print(json.dumps(data, indent=2, default=str))
        elif text and not self.quiet:
            print(text)


def _client(server=None, workspace_id=None):
    server = auth.default_server(server)
    return Client(server, auth.Credentials(server), workspace_id)


def _repo_client(args):
    repo = Repo.find(args.C or ".")
    return repo, _client(repo.state["server"], repo.state["workspace_id"])


def _part_name(path):
    return path.rsplit("/", 1)[-1]


def _upstream_line(note):
    """`parts/F/X: public part moved v1 -> v4, 7 rows to decide (dsmd upstream X)`."""
    if note.get("rows"):
        return (f"upstream  {note['path']}: public part moved v{note.get('from_revision') or '?'} -> "
                f"v{note['to_revision']}, {note['rows']} rows to decide (dsmd upstream {_part_name(note['path'])})")
    return (f"upstream  {note['path']}: public part moved v{note.get('public_revision_base') or '?'} -> "
            f"v{note['public_revision']}; the server is still bringing the part along, pull again shortly")


def _line_text(line):
    if not line:
        return "(none)"
    return ", ".join(f"{key}={value}" for key, value in line.items()
                     if key not in ("k", "section") and value not in (None, "", [], {}))


# ----- commands ----------------------------------------------------------------------

def cmd_login(args, out):
    server = auth.default_server(args.server)
    done = auth.login(server, open_browser=not args.no_browser, say=out.say)
    me = _client(server).get("/users/me/", workspace=False)
    out.result({**done, "email": me.get("email")}, f"Signed in to {server} as {me.get('email')}")


def cmd_logout(args, out):
    server = auth.default_server(args.server)
    had = auth.logout(server)
    out.result({"server": server, "signed_out": had}, f"Signed out of {server}" if had else f"Not signed in to {server}")


def cmd_whoami(args, out):
    client = _client(args.server)
    me = client.get("/users/me/", workspace=False)
    via = "DSMD_TOKEN" if os.environ.get("DSMD_TOKEN") else "dsmd login"
    out.result({"server": client.server, "email": me.get("email"), "username": me.get("username"), "via": via},
               f"{me.get('email')} on {client.server} (via {via})")


def cmd_workspaces(args, out):
    rows = _client(args.server).get("/workspaces/", workspace=False)
    text = "\n".join(f"{w['id']:>6}  {w.get('name')}{'  (default)' if w.get('is_default') else ''}  [{w.get('user_role')}]"
                     for w in rows)
    out.result(rows, text or "No workspaces.")


def cmd_clone(args, out):
    client = _client(args.server)
    parts = [p.strip() for p in args.parts.split(",") if p.strip()] if args.parts else None
    directory = args.dir or str(args.workspace).replace(" ", "-").lower()
    done = sync.clone(client, args.workspace, os.path.join(args.C or ".", directory), parts=parts, say=out.say)
    lines = [f"Cloned {done['parts']} parts into {done['root']}"]
    lines += [f"warning   {done['library_error']}"] if done["library_error"] else []
    out.result(done, "\n".join(lines))
    return EXIT_PARTIAL if done["library_error"] else EXIT_OK


def cmd_fetch(args, out):
    repo, client = _repo_client(args)
    with repo.lock():
        got = sync.fetch(repo, client, say=out.say)
    out.result(got, (f"{got['changed_files']} files and {got['changed_datasheets']} datasheets changed on the server "
                     f"({got['new_parts']} new parts, {got['removed_parts']} removed, {got['moved_parts']} moved); "
                     "run dsmd pull to merge them" + "".join("\n" + _upstream_line(n) for n in got["upstream"])))


def cmd_pull(args, out):
    repo, client = _repo_client(args)
    with repo.lock():
        report = sync.pull(repo, client, rebuild_library=args.library, say=out.say)
    lines = [f"Pulled: {report['changed_files']} files, {report['changed_datasheets']} datasheets, "
             f"{report['new_parts']} new parts, "
             f"{report['removed_parts']} removed, {report['moved_parts']} moved"]
    lines += [f"merged    {p}" for p in report["merged"]]
    lines += [f"CONFLICT  {c['path']} ({c['conflicts']} rows)" for c in report["conflicts"]]
    lines += [f"saved     {p} (your edit of a read-only file)" for p in report["saved_local"]]
    lines += [f"warning   {w}" for w in report["warnings"]]
    lines += [_upstream_line(n) for n in report["upstream"]]
    out.result(report, "\n".join(lines))
    return EXIT_PARTIAL if report["conflicts"] or report.get("library_error") else EXIT_OK


def cmd_status(args, out):
    repo = Repo.find(args.C or ".")
    report = sync.status(repo)
    lines = [f"Workspace {report['workspace']['name']} ({report['workspace']['id']}) on {report['server']}"]
    for part in report["parts"]:
        lines.append(f"{part['path']}/")
        lines += [f"    {f['state']:<18} {f['name']}" for f in part["files"]]
    lines += [f"{s['state']:<22} {s['path']}" for s in report["settings"] + report["datasheets"] + report["families"]]
    lines += [f"generated, will be overwritten: {p}" for p in report["generated_edited"]]
    lines += [f"untracked, ignored: {p}/" for p in report["untracked"]]
    lines += [_upstream_line(n) for n in report["upstream"]]
    if report["incomplete"]:
        lines.append(f"The clone did not finish; continue it with: {report['incomplete']}")
    elif report["library_missing"]:
        lines.append("library/ is not built; run dsmd pull --library")
    if report["clean"]:
        lines.append("Nothing to push; working copy clean.")
    elif report["nothing_to_push"]:
        lines.append("Nothing to push.")
    out.result(report, "\n".join(lines))


def cmd_diff(args, out):
    repo = Repo.find(args.C or ".")
    text = sync.diff(repo, args.target)
    out.result({"diff": text}, text.rstrip("\n") if text else "No local changes.")


def cmd_restore(args, out):
    repo = Repo.find(args.C or ".")
    with repo.lock():
        done = sync.restore(repo, args.target)
    out.result({"restored": done}, "\n".join(f"restored {p}" for p in done) or "Nothing to restore.")


def _where(path, error):
    """`parts/X/Y/pins.csv:3` for a part's file, `settings/symbol_style.yaml:3` for a settings file."""
    name = error.get("file")
    where = path if not name or name == path else f"{path}/{name}"
    return where + (f":{error['line']}" if error.get("line") else "")


def cmd_push(args, out):
    repo, client = _repo_client(args)
    with repo.lock():
        result = sync.push(repo, client, args.message, say=out.say)
    lines = []
    for r in result["applied"]:
        lines.append(f"applied   {r['path']}")
        note = r.get("upstream")
        if note and note["touched"]:
            lines.append(f"WARNING   {r['path']}: this push changed rows its public part also changed and that wait "
                         f"for your decision ({', '.join(note['touched'])}); compare: dsmd upstream {_part_name(r['path'])}")
        elif note:
            lines.append(f"warning   {r['path']}: its public part moved v{note.get('from_revision') or '?'} -> "
                         f"v{note['to_revision']}; {note['rows']} rows wait for your decision: "
                         f"dsmd upstream {_part_name(r['path'])}")
    lines += [f"stale     {r['path']}: changed on the server; run dsmd pull, then push again" for r in result["stale"]]
    for r in result["rejected"]:
        lines += [f"rejected  {_where(r['path'], e)}: {e['error']}" for e in r["errors"]] or [f"rejected  {r['path']}"]
    if result.get("pull"):
        pulled = result["pull"]
        lines.append(f"pulled    {pulled['new_parts']} new parts (rows added to ordering.csv)")
        lines += [f"warning   {w}" for w in pulled["warnings"]]
    out.result(result, "\n".join(lines) or "Nothing to push.")
    return EXIT_PARTIAL if result["stale"] or result["rejected"] else EXIT_OK


def cmd_upstream(args, out):
    repo, client = _repo_client(args)
    take = "all" if args.take_all else args.take or []
    keep = "all" if args.keep_all else args.keep or []
    with repo.lock():
        if not (take or keep):
            shown = sync.upstream_show(repo, client, args.part)
            update = shown["upstream_update"]
            if update is None:
                out.result(shown, f"{shown['path']}: nothing to decide; it follows its public part")
                return
            lines = [f"{shown['path']}: public part moved v{update.get('from_revision') or '?'} -> "
                     f"v{update['to_revision']}, {len(update['rows'])} rows to decide"]
            for row in update["rows"]:
                lines += [f"  {row['reason']:<9} {row['k']}  ({row['section']}, {row['op']})",
                          f"      base    {_line_text(row.get('base'))}",
                          f"      yours   {_line_text(row.get('current'))}",
                          f"      public  {_line_text(row.get('proposed'))}"]
            lines.append(f"Decide: dsmd upstream {args.part} --take <k>... | --keep <k>... | --take-all | --keep-all")
            out.result(shown, "\n".join(lines))
            return
        done = sync.upstream_decide(repo, client, args.part, take, keep, say=out.say)
    left = done["upstream_update"]
    lines = [f"took      {k}" for k in done["taken"]] + [f"kept      {k}" for k in done["kept"]]
    lines.append(f"{len(left['rows'])} rows still to decide" if left else f"{done['path']}: nothing left to decide")
    if done.get("pull"):
        lines.append("Pulled the part as the server has it now.")
    out.result(done, "\n".join(lines))


def cmd_log(args, out):
    repo, client = _repo_client(args)
    data = sync.log(repo, client, args.part, args.page)
    lines = []
    for e in data["entries"]:
        counts = ", ".join(f"{k} {v}" if not isinstance(v, dict) else
                           f"{k}: " + " ".join(f"{op} {n}" for op, n in v.items() if n)
                           for k, v in (e.get("summary") or {}).items())
        lines.append(f"{e['at'][:19]}  {e.get('user') or '?'}  {e.get('part_number') or e['part_uuid']}  "
                     f"{e.get('message') or ''}\n    {counts}")
    out.result(data, "\n".join(lines) or "No pushes yet.")


def cmd_part(args, out):
    repo, client = _repo_client(args)
    with repo.lock():
        if args.part_cmd == "add" and args.like:
            done = sync.part_add_like(repo, client, args.like, args.part_number, publish=not args.private, say=out.say)
            lines = [f"added     {row['part_number']}" for row in done.get("created") or []]
            lines += [f"in family {row['part_number']} (already)" for row in done.get("already_in_family") or []]
            lines += [f"conflict  {row['part_number']}: {row.get('reason')}" for row in done.get("conflicts") or []]
            out.result(done, "\n".join(lines) or "Nothing added.")
            return EXIT_PARTIAL if done.get("conflicts") else EXIT_OK
        if args.part_cmd == "add":
            if len(args.part_number) > 1:
                raise RepoError("one catalogue part at a time; several part numbers of one datasheet take --like <part>")
            done = sync.part_add(repo, client, args.part_number[0], args.manufacturer, say=out.say)
            out.result(done, f"Added {args.part_number[0]}")
            return
        uuid = repo.resolve(args.ident)
        path = repo.parts()[uuid]["path"]
        if not args.yes:
            if not sys.stdin.isatty():
                raise RepoError("refusing to remove without confirmation; pass --yes")
            if input(f"Remove {path} from the workspace on the server? [y/N] ").strip().lower() != "y":
                out.result({"removed": False}, "Cancelled.")
                return
        done = sync.part_rm(repo, client, uuid, say=out.say)
        out.result(done, f"Removed {path}")


def cmd_flag_removal(args, out):
    repo, client = _repo_client(args)
    done = sync.flag_removal(repo, client, args.part_number, args.family_of, args.reason)
    out.result(done, f"Removal of {done['part_number']} suggested to the administrators "
                     f"({done.get('flags', 1)} flag(s) so far)")


def cmd_confirm(args, out):
    repo = Repo.find(args.C or ".")
    with repo.lock():
        done = sync.confirm(repo, args.part, args.items, undo=args.undo)
    if args.items:
        word = "unchecked" if args.undo else "confirmed"
        text = "\n".join(f"{word:<10}{key}" for key in done["changed"]) or "Nothing changed."
        if done["changed"]:
            text += f"\nIn {done['path']} only; dsmd push -m \"...\" sends it."
    else:
        text = "\n".join(f"{i['review']:<10}{i['item']:<20}{i.get('value') or ''}  ({i.get('version') or '-'})"
                          + "".join(f"\n{'':<30}{s.get('label') or s.get('kind')}: {s['element_id']}"
                                    for s in i.get("sources") or [])
                          for i in done["items"]) or "This part has no CAD review items (no CAD yet, or run dsmd pull)."
    out.result(done, text)


def cmd_package(args, out):
    repo, client = _repo_client(args)
    done = package_view.draw(repo, client, args.part, saved=args.saved, out=args.out)
    edits = ", ".join([f"pattern={done['pattern']}"] * bool(done["pattern"])
                      + [f"{k}={package_view.fact(v)}" for k, v in done["edits"].items()])
    lines = [f"drawn     {done['png']}",
             f"edits     {edits} (local, not pushed)" if edits else "edits     none; the package as the server stores it"]
    out.result(done, "\n".join(lines + done["summary"]))


def cmd_footprint(args, out):
    repo, client = _repo_client(args)
    done = footprint_view.footprint(repo, client, args.part)
    out.result(done, "\n".join(footprint_view.summary(done)))


def _cmd_block(kind):
    def cmd(args, out):
        repo = Repo.find(args.C or ".")
        done = footprint_view.block(repo, args.part, args.id, kind)
        out.result(done, done["text"] + (f"\n\nimage     {done['image']}" if done.get("image") else ""))
    return cmd


def cmd_pdf(args, out):
    repo, client = _repo_client(args)
    path = sync.pdf(repo, client, args.part)
    out.result({"path": path}, path)


def cmd_open(args, out):
    repo = Repo.find(args.C or ".")
    url = sync.open_part(repo, args.part)
    out.result({"url": url}, url)


def cmd_categories(args, out):
    _, client = _repo_client(args)
    rows = sync.categories(client)
    names = {r["id"]: r["name"] for r in rows}
    out.result(rows, "\n".join(f"{r['id']}  {r['name']}"
                                + (f"  (under {names.get(r['parent_id'], '?')})" if r["parent_id"] else "")
                                + (f"  [{r['parts']} parts]" if r["parts"] else "") for r in rows))


def cmd_feedback(args, out):
    try:
        _, client = _repo_client(args)
    except RepoError:                       # outside a working copy: no workspace, still fine
        client = _client(args.server)
    sync.feedback(client, " ".join(args.message), args.kind)
    out.result({"sent": True}, "Sent. Thank you -- the datasheets.md team reads every note.")


def cmd_gui(args, out):
    try:
        from .gui.app import main as gui_main
    except ImportError as exc:
        raise RepoError(f'the GUI needs PySide6: pip install datasheets-md-gui ({exc})') from None
    return gui_main(["--foreground"] if args.foreground else [])


def cmd_update(args, out):
    try:
        latest = update.latest_version(timeout=15)
    except (requests.RequestException, ValueError) as exc:
        raise RepoError(f"cannot ask {update.index_url()} for the latest version: {exc}") from None
    report = {"current": __version__, "latest": latest, "updated": False}
    if not update.newer(latest):
        out.result(report, f"dsmd {__version__} is the latest version")
        return
    if args.check:
        out.result(report, f"dsmd {latest} is available (you have {__version__}); run: dsmd update")
        return
    try:
        done = update.update_to(latest, out.say)
    except update.UpdateError as exc:
        raise RepoError(str(exc)) from None
    if done.get("deferred"):
        out.result({**report, "deferred": True}, f"The update to {latest} continues in a new window once dsmd exits.")
        return
    out.result({**report, "updated": True}, f"Updated to dsmd {latest}")


def cmd_help(args, out):
    if args.topic != "agents":
        raise RepoError("unknown help topic; try: dsmd help agents")
    text = resources.files("datasheets_md").joinpath("agents.md").read_text(encoding="utf-8")
    out.result({"agents": text}, text.rstrip("\n"))


# ----- parser ------------------------------------------------------------------------------

def _globals(suppress):
    """The global flags. Subcommands accept them too, with SUPPRESS defaults so
    `dsmd --json status` is not reset by the subparser's own default."""
    kw = {"default": argparse.SUPPRESS} if suppress else {}
    flags = argparse.ArgumentParser(add_help=False)
    flags.add_argument("--json", action="store_true", help="machine-readable output on stdout", **kw)
    flags.add_argument("--quiet", "-q", action="store_true", help="no progress output", **kw)
    flags.add_argument("-C", metavar="DIR", help="run as if started in DIR", **kw)
    return flags


def parser():
    common = _globals(suppress=True)
    p = argparse.ArgumentParser(prog="dsmd", parents=[_globals(suppress=False)],
                                description="A git-like working copy of your datasheets.md workspace.",
                                epilog="Settings are files: edit settings/mappings/*.yaml or settings/symbol_style.yaml "
                                       "(owner/admin), then dsmd push. Guide: dsmd help agents")
    p.add_argument("--version", action="version", version=f"dsmd {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="<command>")

    def add(name, fn, help_text):
        cmd = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        cmd.set_defaults(fn=fn)
        return cmd

    for name, fn, text in (("login", cmd_login, "sign in through the browser"),
                           ("logout", cmd_logout, "sign out and revoke the stored session"),
                           ("whoami", cmd_whoami, "show who you are signed in as")):
        cmd = add(name, fn, text)
        cmd.add_argument("--server", help=f"API server (default: DSMD_SERVER or {auth.DEFAULT_SERVER})")
        if name == "login":
            cmd.add_argument("--no-browser", action="store_true", help="print the sign-in URL instead of opening it")
    add("workspaces", cmd_workspaces, "list your workspaces").add_argument("--server")
    cmd = add("clone", cmd_clone, "create a working copy of a workspace")
    cmd.add_argument("workspace", help="workspace id or name")
    cmd.add_argument("dir", nargs="?", help="target folder (default: the workspace name)")
    cmd.add_argument("--parts", help="comma-separated part uuids for a sparse clone")
    cmd.add_argument("--server")
    add("fetch", cmd_fetch, "download server changes without merging them")
    add("pull", cmd_pull, "fetch and merge server changes; rebuild library/").add_argument(
        "--library", action="store_true", help="rebuild library/ even when nothing changed")
    add("status", cmd_status, "show local changes")
    add("diff", cmd_diff, "show local changes as a diff").add_argument("target", nargs="?", help="part or path")
    add("restore", cmd_restore, "discard local changes").add_argument("target", nargs="?", help="part or path")
    add("push", cmd_push, "send local changes (parts and settings) to the workspace").add_argument(
        "-m", "--message", required=True, help="what changed and why")
    cmd = add("upstream", cmd_upstream, "list the rows a part's public part changed that wait for your decision; "
                                        "take the public value or keep yours")
    cmd.add_argument("part", help="part number, uuid or folder")
    cmd.add_argument("--take", nargs="+", metavar="K", help="take the public value of these rows")
    cmd.add_argument("--keep", nargs="+", metavar="K", help="keep your value of these rows")
    cmd.add_argument("--take-all", action="store_true", help="take every offered row")
    cmd.add_argument("--keep-all", action="store_true", help="keep your value of every offered row")
    cmd = add("log", cmd_log, "server-side history of pushes")
    cmd.add_argument("part", nargs="?")
    cmd.add_argument("--page", type=int, default=1)
    part = add("part", cmd_part, "add or remove parts in the workspace")
    part_sub = part.add_subparsers(dest="part_cmd", required=True, metavar="<add|rm>")
    padd = part_sub.add_parser("add", parents=[common], help="add a public catalogue part, or with --like more part "
                                                             "numbers of an existing part's datasheet to its family")
    padd.add_argument("part_number", nargs="+", help="the part number (with --like: one or more full part numbers)")
    padd.add_argument("--manufacturer")
    padd.add_argument("--like", metavar="PART", help="add the part numbers to this part's family, as the web's "
                                                      "Add part numbers: same datasheet, no digitisation, one part slot each")
    padd.add_argument("--private", action="store_true", help="with --like: do not add part numbers the catalogue "
                                                             "lacks to the public family")
    prm = part_sub.add_parser("rm", parents=[common], help="remove a part from the workspace")
    prm.add_argument("ident", help="part number, uuid or folder")
    prm.add_argument("--yes", "-y", action="store_true", help="do not ask")
    cmd = add("flag-removal", cmd_flag_removal, "suggest removing a part number the manufacturer never sold "
                                                "from the public library; an instance admin decides")
    cmd.add_argument("part_number", help="the part number (or a workspace part's uuid or folder)")
    cmd.add_argument("--family-of", metavar="PART", help="a workspace part of its family, when the part number "
                                                          "has no part of its own in the workspace")
    cmd.add_argument("-m", "--reason", default="", help="why it should go, for the admin")
    cmd = add("confirm", cmd_confirm, "confirm review items of a part (CAD review items or parameter rows); "
                                      "without items, list its CAD review items")
    cmd.add_argument("part", help="part number, uuid or folder")
    cmd.add_argument("items", nargs="*", help="package_type, package_dimensions, pin_table, pin_map, footprint, symbol, "
                                              "or a parameter row's k")
    cmd.add_argument("--undo", action="store_true", help="set the items back to unchecked")
    cmd = add("package", cmd_package, "draw a part's package (top, bottom, front, side views with its dimensions) "
                                      "into package.png in its folder, with the package lines you edited in "
                                      "parameters.jsonl laid over it; stores nothing on the server")
    cmd.add_argument("part", help="part number, uuid or folder")
    cmd.add_argument("--saved", action="store_true", help="ignore local edits: draw the package as the server stores it")
    cmd.add_argument("--out", metavar="FILE", help="write the PNG here instead")
    add("footprint", cmd_footprint, "say where a part's footprint pads come from (the datasheet's recommended land "
                                    "pattern, or calculated) and list its land:<letter> lines, the ones still "
                                    "needed and the ones changed locally; stores nothing").add_argument(
        "part", help="part number, uuid or folder")
    for kind in ("table", "figure"):
        cmd = add(kind, _cmd_block(kind), f"print the {{{{{kind}:<id>}}}} block of a part's datasheet.md"
                                          + (" and the path of its image" if kind == "figure" else
                                             " (the id may be one of its rows')"))
        cmd.add_argument("part", help="part number, uuid or folder")
        cmd.add_argument("id", help="the element id a line's source cites")
    add("pdf", cmd_pdf, "print the path of a part's PDF: its family folder's copy, "
                        "or a download into .dsmd/cache when dsmd.toml has pdf = false").add_argument("part")
    add("open", cmd_open, "open a part's web page").add_argument("part")
    add("categories", cmd_categories, "list the catalogue categories (the ids a mapping file's category_map uses)")
    cmd = add("feedback", cmd_feedback, "tell the datasheets.md team about a bug or a missing setting")
    cmd.add_argument("message", nargs="+")
    cmd.add_argument("--kind", choices=sync.FEEDBACK_KINDS, default="other")
    cmd.add_argument("--server")
    add("gui", cmd_gui, "launch the desktop app in the background (needs datasheets-md-gui)").add_argument(
        "--foreground", action="store_true", help="stay attached to the terminal and print its output")
    add("update", cmd_update, "upgrade dsmd to the latest release").add_argument(
        "--check", action="store_true", help="only say whether a newer release exists")
    add("help", cmd_help, "extra help topics").add_argument("topic", choices=["agents"])
    return p


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # `self-update` was the command's name before 2.4.2; servers and older docs still say it
    args = parser().parse_args(["update" if arg == "self-update" else arg for arg in argv])
    out = Output(args.json, args.quiet)
    try:
        code = args.fn(args, out) or EXIT_OK
    except (ApiError, RepoError, auth.AuthError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc), "status": getattr(exc, "status", None)}))
        else:
            print(f"dsmd: {exc}", file=sys.stderr)
        code = EXIT_ERROR
    except KeyboardInterrupt:
        return EXIT_ERROR
    # also after an error, without a terminal and with --json (stderr, so stdout stays one
    # document): an agent driving dsmd reads it too
    if args.command != "update" and not args.quiet:
        try:
            line = update.notice()
        except Exception:                   # a broken check never fails the command
            line = None
        if line:
            print(line, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
