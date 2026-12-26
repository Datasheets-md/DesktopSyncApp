"""What the desktop app shows, worked out from sync's reports. No Qt here, so it is tested without PySide6."""
import re
import time
from urllib.parse import urlsplit

# A file's sync state -> (badge, what the badge says).
BADGES = {
    "modified": ("mod", "Modified"),
    "new": ("add", "Added"),
    "deleted": ("del", "Deleted"),
    "conflicted": ("conflict", "Conflict: resolve the <<<<<<< markers, then push"),
    "read-only-edited": ("warn", "Read-only: this edit is not pushed and a pull replaces it"),
    "saved-local-copy": ("info", "Your copy of a read-only file, saved by a pull"),
    "digitising": ("info", "Uploaded; the server is digitising it. Pull to get its text"),
    "failed": ("warn", "The server could not digitise it; delete the file and push to remove it"),
    "generated": ("warn", "Generated: the next pull rebuilds it"),
}
PUSHABLE = {"modified", "new", "deleted"}
BLOCKING = {"conflicted", "read-only-edited"}


def changes(report):
    """One row per changed file: {"part", "file", "path", "state", "badge", "tip", "uuid" (a part's file only)}."""
    rows = []

    def add(part, file, path, state, uuid=None):
        badge, tip = BADGES.get(state, ("info", state))
        rows.append({"part": part, "file": file, "path": path, "state": state, "badge": badge, "tip": tip,
                     "uuid": uuid})

    for part in report["parts"]:
        for f in part["files"]:
            add(part["path"].rsplit("/", 1)[-1], f["name"], f["path"], f["state"], part["uuid"])
    for kind in ("settings", "datasheets", "families"):
        for s in report.get(kind, []):
            folder, _, name = s["path"].rpartition("/")
            add(folder.rsplit("/", 1)[-1] or kind, name, s["path"], s["state"])
    for d in report.get("documents", []):
        add(d["path"].split("/")[1], d["path"].rsplit("/", 1)[-1], d["path"], d["state"])
    for path in report["generated_edited"]:
        add("library", path.split("/", 1)[-1], path, "generated")
    return rows


def can_push(rows):
    states = {r["state"] for r in rows}
    return bool(states & PUSHABLE) and not states & BLOCKING


def notices(report):
    """The banner lines a working copy's state calls for."""
    lines = []
    if report.get("incomplete"):
        lines.append(f"The clone did not finish. Continue it with: {report['incomplete']}")
    elif report.get("library_missing"):
        lines.append("The CAD library is not built yet. Pull to build it.")
    states = {r["state"] for r in changes(report)}
    if "conflicted" in states:
        lines.append("Some files have conflicts. Resolve the <<<<<<< markers, then push.")
    if "read-only-edited" in states:
        lines.append("Some edited files are read-only. Pushing skips them and the next pull replaces them.")
    waiting = upstream(report)
    if waiting:
        rows = sum(n for _, n in waiting)
        lines.append(f"{len(waiting)} part{'s' * (len(waiting) != 1)} changed publicly; {rows} "
                     f"row{'s' * (rows != 1)} wait for your decision.")
    return lines


def upstream(report):
    """[(part, rows)]: the parts whose public part changed rows that wait for a decision (dsmd upstream <part>)."""
    return [(note["path"].rsplit("/", 1)[-1], note["rows"]) for note in report.get("upstream") or [] if note.get("rows")]


def diff_rows(text):
    """A unified diff as display rows: (kind, old number, new number, line); kind is
    "hunk", "add", "del" or "same". File headers are dropped."""
    rows, old, new = [], 0, 0
    for line in text.splitlines():
        if line.startswith(("--- ", "+++ ")):
            continue
        hunk = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if hunk:
            old, new = int(hunk.group(1)), int(hunk.group(2))
            rows.append(("hunk", "", "", line))
        elif line.startswith("+"):
            rows.append(("add", "", new, line[1:]))
            new += 1
        elif line.startswith("-"):
            rows.append(("del", old, "", line[1:]))
            old += 1
        elif line.startswith("\\"):
            continue                        # "\ No newline at end of file"
        else:
            rows.append(("same", old, new, line[1:]))
            old, new = old + 1, new + 1
    return rows


def initials(me):
    first, last = (me.get("first_name") or "").strip(), (me.get("last_name") or "").strip()
    if first or last:
        return (first[:1] + last[:1]).upper()
    name = (me.get("username") or me.get("email") or "?").split("@")[0]
    parts = [p for p in re.split(r"[._\-\s]+", name) if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


def display_name(me):
    full = " ".join(x for x in ((me.get("first_name") or "").strip(), (me.get("last_name") or "").strip()) if x)
    return full or me.get("email") or me.get("username") or "Signed in"


def ago(then, now=None):
    """"just now", "12 minutes ago", "3 hours ago", "2 days ago"."""
    seconds = max(0, int((now or time.time()) - then))
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def web_origin(server, part_url=None):
    """The website for a server: the origin a part's web_url names, else the server without "api."."""
    parts = urlsplit(part_url or server)
    host = parts.netloc if part_url else re.sub(r"^api\.", "", parts.netloc)
    return f"{parts.scheme}://{host}"


def slug(name):
    """The folder a clone goes into, as `dsmd clone` names it."""
    return str(name).replace(" ", "-").lower()
