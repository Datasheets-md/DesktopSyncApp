"""`dsmd package`: a part's package drawing as a PNG next to its files, redrawn from local edits.

The server's package preview (`POST /workspace/components/<uuid>/cad/package/preview/`, the
one the web package editor redraws from) answers the package geometry with edits laid over
the part's stored package block, and stores nothing: no revision, no change request. dsmd
sends it the `package:<key>` lines of parameters.jsonl the working copy changed since the
pull -- the values a push would store -- and draws the answer: the top, bottom, front and
side views with the body, the terminals and their numbers, pin 1, and each dimension on the
view it is printed in. A simpler cousin of the web drawing, not a copy of it.
"""
import json
import math

from .merge import has_conflict
from .repo import RepoError

SECTION, PREFIX, PATTERN = "package_dimensions", "package:", "pattern"
PNG = "package.png"


# ----- the edits: what the working copy changed in the package lines ------------------------

def _package_rows(text, rel):
    rows = {}
    for number, raw in enumerate((text or "").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            raise RepoError(f"{rel}:{number} is not valid JSON; fix it first") from None
        if isinstance(obj, dict) and obj.get("section") == SECTION and obj.get("k"):
            rows[obj["k"]] = obj
    return rows


def _value(row):
    """A line's dimension as the server's push reads it: {min, nom, max} or the bare value."""
    measured = {column: row[column] for column in ("min", "nom", "max") if column in row}
    return measured or row.get("value")


def local_edits(repo, uuid):
    """(package type or None, {housing key: value}) of the package lines edited or added since
    the pull: what a push would store (main-api push._plan_package). The server refuses a key
    it does not know, the preview as the push."""
    rel = f"{repo.parts()[uuid]['path']}/parameters.jsonl"
    text = repo.read(repo.working(rel))
    if text is None:
        raise RepoError(f"{rel} is missing; run dsmd restore {rel}")
    if has_conflict(text):
        raise RepoError(f"{rel} has conflict markers; resolve them first")
    base = _package_rows(repo.read(repo.base(rel)), rel)
    pattern, housing = None, {}
    for k, row in _package_rows(text, rel).items():
        pulled = base.get(k)
        if pulled is not None and _value(row) == _value(pulled):
            continue
        if not k.startswith(PREFIX):
            raise RepoError(f"{rel}: {k} is not a package line (they are package:<key>)")
        if k == PREFIX + PATTERN:
            if not isinstance(_value(row), str) or not _value(row).strip():
                raise RepoError(f"{rel}: {k} names a package type (soic, qfn, oscillator, ...)")
            pattern = _value(row).strip()
            continue
        housing[k[len(PREFIX):]] = _value(row)
    return pattern, housing


def preview(client, uuid, pattern=None, housing=None):
    """The PackageGeometry with the package type `pattern` and `housing` laid over the stored
    block (neither: as stored)."""
    body = {"mode": "family", **({"pattern": pattern} if pattern else {}), "housing": housing or {}} \
        if pattern or housing else {}
    return client.post(f"/workspace/components/{uuid}/cad/package/preview/", body, timeout=60)


# ----- text: what the drawing says, for a reader who cannot see the PNG -------------------------

def fact(value):
    """A housing value as a person reads it: 2.5, "2.4-2.6", {min, nom, max} -> "min 2.4 nom 2.5 max 2.6"."""
    if isinstance(value, dict):
        return " ".join(f"{column} {_num(value[column])}" for column in ("min", "nom", "max") if value.get(column) is not None)
    return "" if value is None else _num(value)


def _num(value):
    return f"{value:g}" if isinstance(value, float) else str(value)


def summary(geometry):
    """The geometry's facts in plain lines: package type, body, terminals, dimensions, checks."""
    body = geometry.get("body") or {}
    lines = [f"package   {geometry.get('pattern') or '(none)'}"
             + (f" (the drawing reads {geometry['pattern_read']})" if geometry.get("pattern_read") else "")
             + f", drawn: {geometry.get('level')}"]
    if body:
        lines.append(f"body      {_num(body['size'][0])} x {_num(body['size'][1])} mm (x by y), "
                     f"z {_num(body['z'][0])}..{_num(body['z'][1])}"
                     + (f", assumed: {', '.join(body['assumed'])}" if body.get("assumed") else ""))
    terminals = geometry.get("terminals") or []
    lines.append(f"terminals {len(terminals)} (x right, y down as the top view shows the part; mm from the body centre)")
    for t in terminals:
        pin = t.get("pin") or {}
        lines.append(f"  #{t.get('number') or '?':<4} {pin.get('name') or '(no pin)':<12} {t['kind']:<9} "
                     f"{t.get('side') or '-':<6} at ({_num(t['at'][0])}, {_num(t['at'][1])}) "
                     f"size {_num(t['size'][0])} x {_num(t['size'][1])}" + ("  absent" if t.get("absent") else ""))
    lines.append("dimensions")
    for row in geometry.get("dimensions") or []:
        name = row.get("letter") or row["key"]
        lines.append(f"  {name:<5} {row['key']:<16} {fact(row.get('value')) or '-':<26} {row.get('state') or ''}")
    for check in geometry.get("checks") or []:
        if check.get("severity") in ("error", "warning"):
            lines.append(f"{check['severity']:<9} {check['message']}")
    return lines


# ----- the PNG ---------------------------------------------------------------------------------------

PX_MIN, PX_MAX, VIEW_PX = 40, 160, 300     # px per mm, and the size the largest view aims at
GAP, LANE, MARGIN = 14, 30, 24             # px: content to the first dimension line, between lines, around a view
INK, BODY_FILL, METAL, METAL_EDGE = (30, 30, 30), (232, 232, 232), (214, 140, 60), (150, 90, 30)
TYPED, ASSUMED, FAINT = (25, 95, 210), (140, 140, 140), (110, 110, 110)
VIEWS = ("top", "bottom", "front", "side")
PLANE = {"top": "xy", "bottom": "xy", "front": "xz", "side": "yz"}
LEADED = ("gullwing", "jlead", "flat")


def _font(size):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                       # Pillow < 10.1: one bitmap size
        return ImageFont.load_default()


def _project(view, p):
    """A package point (x, y, z) on a view's sheet (u right, v down), mm."""
    x, y, z = (list(p) + [0, 0, 0])[:3]
    return {"top": (x, y), "bottom": (-x, y), "front": (x, -z), "side": (y, -z)}[view]


def _turn(points, deg):
    """Counter-clockwise on screen, y down."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [(x * c + y * s, -x * s + y * c) for x, y in points]


def _plan_outline(t):
    """A terminal's contact in the top view's frame: a polygon, or ("round", box)."""
    (cx, cy), (w, h) = t["at"], t["size"]
    if t.get("shape") == "round":
        return "round", (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    local = [tuple(p) for p in t["outline"]] if t.get("shape") == "polygon" and t.get("outline") else \
        [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
    return "poly", [(cx + x, cy + y) for x, y in _turn(local, t.get("rotation") or 0)]


def _lead(t, body):
    """The leaded terminal's run from the body side to its foot, top view: a box or None."""
    if t["kind"] not in LEADED or not body or t.get("side") not in ("left", "right", "top", "bottom"):
        return None
    (cx, cy), (w, h) = t["at"], t["size"]
    bx, by = body["size"][0] / 2, body["size"][1] / 2
    if t["side"] in ("left", "right"):
        edge = -bx if t["side"] == "left" else bx
        return (min(edge, cx), cy - h / 2, max(edge, cx), cy + h / 2)
    edge = -by if t["side"] == "top" else by
    return (cx - w / 2, min(edge, cy), cx + w / 2, max(edge, cy))


class _View:
    """One view: shapes in sheet mm, dimension lanes per side, drawn last at a common scale."""

    def __init__(self, kind, geometry):
        self.kind, self.g = kind, geometry
        self.box = None                     # the content's extent, sheet mm
        self.dims = {"top": [], "bottom": [], "left": [], "right": []}

    def grow(self, *points):
        for u, v in points:
            b = self.box or (u, v, u, v)
            self.box = (min(b[0], u), min(b[1], v), max(b[2], u), max(b[3], v))

    def _flip(self, points):
        return [_project(self.kind, (x, y, 0)) for x, y in points]

    def shapes(self):
        """[(kind, data, style)] in sheet mm; grows the box."""
        g, out = self.g, []
        body = g.get("body")
        plan = self.kind in ("top", "bottom")
        if body:
            sx, sy = body["size"]
            z0, z1 = body["z"]
            dashed = bool(set(body.get("assumed") or []) & {"height", "standoff"}) and not plan
            if plan:
                pts = self._flip([(-sx / 2, -sy / 2), (sx / 2, -sy / 2), (sx / 2, sy / 2), (-sx / 2, sy / 2)])
            else:
                half = (sx if self.kind == "front" else sy) / 2
                pts = [(-half, -z1), (half, -z1), (half, -z0), (-half, -z0)]
            out.append(("poly", pts, "body-dashed" if dashed else "body"))
            self.grow(*pts)
        for t in g.get("terminals") or []:
            style = "absent" if t.get("absent") else "metal"
            if plan:
                lead = _lead(t, body)
                if lead:
                    x0, y0, x1, y1 = lead
                    pts = self._flip([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
                    out.append(("poly", pts, style))
                    self.grow(*pts)
                shape, data = _plan_outline(t)
                if shape == "round":
                    (u0, v0), (u1, v1) = self._flip([data[:2], data[2:]])
                    box = (min(u0, u1), v0, max(u0, u1), v1)
                    out.append(("round", box, style))
                    self.grow(box[:2], box[2:])
                else:
                    pts = self._flip(data)
                    out.append(("poly", pts, style))
                    self.grow(*pts)
                u, v = _project(self.kind, (t["at"][0], t["at"][1], 0))
                out.append(("label", (u, v, t.get("number") or ""), "number"))
            else:
                across = 0 if self.kind == "front" else 1
                c, w = t["at"][across], t["size"][across]
                z0, z1 = t.get("z") or (0, 0)
                pts = [(c - w / 2, -z1), (c + w / 2, -z1), (c + w / 2, -z0), (c - w / 2, -z0)]
                out.append(("poly", pts, "assumed-metal" if t.get("assumed") and z1 - z0 > 0 else style))
                self.grow(*pts)
                if body and t["kind"] in LEADED and t.get("side") in (("left", "right") if self.kind == "front"
                                                                      else ("top", "bottom")):
                    half = (body["size"][0] if self.kind == "front" else body["size"][1]) / 2
                    edge = -half if c < 0 else half
                    mid = -(body["z"][0] + body["z"][1]) / 2
                    knee = edge + (c - edge) * 0.35
                    out.append(("line", [(edge, mid), (knee, mid), (knee, -z1), (c, -z1)], "lead"))
        if plan:
            for mark in g.get("marks") or []:
                out.append(("mark", self._mark(mark, body), "mark"))
        if self.box is None:
            self.grow((-1, -1), (1, 1))
        return out

    def _mark(self, mark, body):
        """Pin 1's dot: where the drawing prints it, else inside the body's corner nearest its terminal."""
        x, y = mark["at"]
        if mark.get("placed") != "drawing" and body:
            sx, sy = body["size"]
            inset = min(sx, sy) * 0.15
            x = math.copysign(sx / 2 - inset, x or -1)
            y = math.copysign(sy / 2 - inset, y or -1)
        return _project(self.kind, (x, y, 0))

    def place(self, row, span):
        """Put a dimension on the side its points lie nearer, in that side's next lane."""
        a, b = _project(self.kind, span["from"]), _project(self.kind, span["to"])
        horizontal = abs(a[0] - b[0]) >= abs(a[1] - b[1])
        mid_u = (self.box[0] + self.box[2]) / 2
        mid_v = (self.box[1] + self.box[3]) / 2
        if horizontal:
            side = "top" if (a[1] + b[1]) / 2 < mid_v else "bottom"
        else:
            side = "left" if (a[0] + b[0]) / 2 < mid_u else "right"
        if span.get("side") in self.dims:
            side = span["side"]
        self.dims[side].append((row, a, b))


def _view_for(span, drawn):
    axes = set(span["axis"])
    for kind in [*(span.get("prefer") or []), *VIEWS]:
        if kind in drawn and axes <= set(PLANE[kind]):
            return kind
    return None


def _label(row):
    """`E1 2.8/2.9/3.04` (min/nom/max), `A max 0.7`, `e 0.65`."""
    name, value = row.get("letter") or row["key"], row.get("value")
    if isinstance(value, dict) and all(value.get(c) is not None for c in ("min", "nom", "max")):
        value = "/".join(_num(value[c]) for c in ("min", "nom", "max"))
    else:
        value = fact(value)
    nominal = row.get("nominal")
    return f"{name} {value}" if value else f"{name} {_num(nominal)}" if nominal is not None else name


_SIDE_TURN = {"right": "top", "top": "left", "left": "bottom", "bottom": "right"}
_VIEW_TURN = {"front": "side", "side": "front"}


def turned(geometry, degrees):
    """A copy of the geometry turned counter-clockwise (as the top view shows it) by `degrees`,
    a multiple of 90: for drawing only. The stored package and its footprint keep the generator's
    orientation (pin 1 top-left); the datasheet may print the part turned against it."""
    import copy
    if degrees % 90:
        raise RepoError("--rotate takes 0, 90, 180 or 270")
    g = copy.deepcopy(geometry)
    for _ in range((degrees // 90) % 4):
        turn = lambda p: [p[1], -p[0], *p[2:]]   # noqa: E731  (x, y) -> (y, -x): a quarter turn, y down
        if g.get("body"):
            g["body"]["size"] = g["body"]["size"][::-1]
        for t in g.get("terminals") or []:
            t["at"] = turn(t["at"])
            if t.get("shape") == "polygon" or t.get("rotation"):
                t["rotation"] = ((t.get("rotation") or 0) + 90) % 360
            else:
                t["size"] = t["size"][::-1]
            t["side"] = _SIDE_TURN.get(t.get("side"), t.get("side"))
        for mark in g.get("marks") or []:
            mark["at"] = turn(mark["at"])
        for row in g.get("dimensions") or []:
            for span in row.get("spans") or []:
                span["from"], span["to"] = turn(span["from"]), turn(span["to"])
                span["axis"] = {"x": "y", "y": "x"}.get(span["axis"], span["axis"])
                span["prefer"] = [_VIEW_TURN.get(v, v) for v in span.get("prefer") or []]
                if span.get("side"):
                    span["side"] = _SIDE_TURN.get(span["side"], span["side"])
    return g


def render(geometry, path, title=""):
    """Draw the geometry's four views, the dimensions on them and the open checks into `path`."""
    from PIL import Image, ImageDraw

    views = {kind: _View(kind, geometry) for kind in VIEWS}
    shapes = {kind: view.shapes() for kind, view in views.items()}
    for row in geometry.get("dimensions") or []:
        if row.get("nominal") is None or not row.get("spans"):
            continue
        span = row["spans"][0]
        kind = _view_for(span, views)
        if kind:
            views[kind].place(row, span)
    largest = max(max(v.box[2] - v.box[0], v.box[3] - v.box[1]) for v in views.values()) or 1
    scale = max(PX_MIN, min(PX_MAX, VIEW_PX / largest))
    font, small, head = _font(13), _font(11), _font(15)

    def extent(view):
        w = (view.box[2] - view.box[0]) * scale
        h = (view.box[3] - view.box[1]) * scale
        pad = {side: _lanes(view, side, small)[1] + MARGIN for side in view.dims}
        pad["left"] = max(pad["left"], MARGIN + 40)     # room for text running past the view
        pad["right"] = max(pad["right"], MARGIN + 40)
        pad["bottom"] += 22                              # the caption
        return w, h, pad

    cells = {kind: extent(view) for kind, view in views.items()}
    col_w = [max(cells[a][0] + cells[a][2]["left"] + cells[a][2]["right"],
                 cells[b][0] + cells[b][2]["left"] + cells[b][2]["right"]) for a, b in (("top", "front"), ("bottom", "side"))]
    row_h = [max(cells[a][1] + cells[a][2]["top"] + cells[a][2]["bottom"],
                 cells[b][1] + cells[b][2]["top"] + cells[b][2]["bottom"]) for a, b in (("top", "bottom"), ("front", "side"))]
    notes = [c for c in geometry.get("checks") or [] if c.get("severity") in ("error", "warning")]
    unplaced = [r for r in geometry.get("dimensions") or []
                if r.get("value") is not None and not any(r in [d[0] for d in v.dims[s]] for v in views.values() for s in v.dims)]
    text_lines = (["Also: " + ", ".join(_label(r) for r in unplaced)] if unplaced else []) + \
                 [f"{c['severity'].upper()}: {c['message']}" for c in notes] + \
                 ["a/b/c = min/nom/max.  Blue: typed by hand (or edited locally).  Grey dashed: assumed, not from the datasheet."]
    width = int(max(sum(col_w), 640))
    wrapped = []
    for line in text_lines:
        wrapped += _wrap(line, small, width - 2 * MARGIN)
    header = 34
    height = int(header + sum(row_h) + 16 * len(wrapped) + MARGIN)
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.text((MARGIN, 10), title or "Package", fill=INK, font=head)

    origins = {"top": (0, header), "bottom": (col_w[0], header),
               "front": (0, header + row_h[0]), "side": (col_w[0], header + row_h[0])}
    for kind, view in views.items():
        w, h, pad = cells[kind]
        ox, oy = origins[kind][0] + pad["left"], origins[kind][1] + pad["top"]

        def px(point, view=view, ox=ox, oy=oy):
            return ox + (point[0] - view.box[0]) * scale, oy + (point[1] - view.box[1]) * scale

        _draw_view(draw, shapes[kind], px, scale, font)
        _draw_dims(draw, view, px, (ox, oy, ox + w, oy + h), small)
        caption = kind.upper() + " VIEW"
        tw = draw.textlength(caption, font=small)
        draw.text((ox + w / 2 - tw / 2, oy + h + pad["bottom"] - 22 - 2), caption, fill=FAINT, font=small)
    y = header + sum(row_h)
    for line in wrapped:
        color = (180, 30, 30) if line.startswith("ERROR") else (160, 100, 0) if line.startswith("WARNING") else FAINT
        draw.text((MARGIN, y), line, fill=color, font=small)
        y += 16
    image.save(path)
    return path


def _wrap(text, font, width):
    from PIL import Image, ImageDraw
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    lines, line = [], ""
    for word in text.split(" "):
        trial = f"{line} {word}".strip()
        if line and measure.textlength(trial, font=font) > width:
            lines.append(line)
            line = "  " + word
        else:
            line = trial
    return lines + ([line] if line else [])


def _dashed(draw, a, b, color, width=1, dash=5):
    length = math.dist(a, b)
    if not length:
        return
    steps = int(length // dash)
    for i in range(0, steps + 1, 2):
        t0, t1 = i * dash / length, min((i + 1) * dash / length, 1)
        draw.line([(a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0),
                   (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)], fill=color, width=width)


def _polygon(draw, pts, fill, edge, dashed=False):
    if fill:
        draw.polygon(pts, fill=fill)
    for a, b in zip(pts, pts[1:] + pts[:1]):
        (_dashed if dashed else lambda d, p, q, c: d.line([p, q], fill=c, width=2))(draw, a, b, edge)


def _draw_view(draw, shapes, px, scale, font):
    for kind, data, style in shapes:
        if kind == "poly":
            pts = [px(p) for p in data]
            if style.startswith("body"):
                _polygon(draw, pts, BODY_FILL, INK, dashed=style == "body-dashed")
            elif style == "absent":
                _polygon(draw, pts, None, METAL_EDGE)
            elif style == "assumed-metal":
                _polygon(draw, pts, METAL, ASSUMED, dashed=True)
            else:
                _polygon(draw, pts, METAL, METAL_EDGE)
        elif kind == "round":
            (u0, v0), (u1, v1) = px(data[:2]), px(data[2:])
            draw.ellipse([u0, v0, u1, v1], fill=None if style == "absent" else METAL, outline=METAL_EDGE, width=2)
        elif kind == "line":
            draw.line([px(p) for p in data], fill=METAL_EDGE, width=max(2, int(scale * 0.08)))
        elif kind == "mark":
            u, v = px(data)
            r = max(3, scale * 0.12)
            draw.ellipse([u - r, v - r, u + r, v + r], fill=INK)
        elif kind == "label" and data[2]:
            u, v = px(data[:2])
            tw = draw.textlength(data[2], font=font)
            draw.text((u - tw / 2, v - 8), data[2], fill="white", font=font, stroke_width=2, stroke_fill=METAL_EDGE)


def _arrow(draw, tip, toward, color):
    dx, dy = toward[0] - tip[0], toward[1] - tip[1]
    length = math.hypot(dx, dy) or 1
    ux, uy = dx / length, dy / length
    size = 7
    left = (tip[0] + ux * size - uy * size * 0.4, tip[1] + uy * size + ux * size * 0.4)
    right = (tip[0] + ux * size + uy * size * 0.4, tip[1] + uy * size - ux * size * 0.4)
    draw.polygon([tip, left, right], fill=color)


def _lanes(view, side, font):
    """(offset of each dimension line from the content, px; the room the side takes). A side's
    rows go short ones nearest the part; beside the part each lane clears the text of the one inside it."""
    from PIL import Image, ImageDraw
    rows = view.dims[side]
    rows.sort(key=lambda r: abs(r[1][0] - r[2][0]) + abs(r[1][1] - r[2][1]))
    if not rows:
        return [], 0
    if side in ("top", "bottom"):
        offsets = [GAP + LANE * i for i in range(len(rows))]
        return offsets, offsets[-1] + 20
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    offsets, at = [], GAP
    for row, _, _ in rows:
        offsets.append(at)
        at += measure.textlength(_label(row), font=font) + 14
    return offsets, at


def _draw_dims(draw, view, px, frame, font):
    x0, y0, x1, y1 = frame
    for side, rows in view.dims.items():
        offsets, _ = _lanes(view, side, font)
        for offset, (row, a, b) in zip(offsets, rows):
            state = row.get("state")
            color = TYPED if state == "typed" else ASSUMED if state == "assumed" else INK
            line = _dashed if state == "assumed" else (lambda d, p, q, c: d.line([p, q], fill=c, width=1))
            pa, pb = px(a), px(b)
            if side in ("top", "bottom"):
                at = y0 - offset if side == "top" else y1 + offset
                ea, eb = (pa[0], at), (pb[0], at)
            else:
                at = x0 - offset if side == "left" else x1 + offset
                ea, eb = (at, pa[1]), (at, pb[1])
            line(draw, pa, ea, FAINT)
            line(draw, pb, eb, FAINT)
            line(draw, ea, eb, color)
            if math.dist(ea, eb) > 4:
                _arrow(draw, ea, eb, color)
                _arrow(draw, eb, ea, color)
            text = _label(row)
            tw = draw.textlength(text, font=font)
            mx, my = (ea[0] + eb[0]) / 2, (ea[1] + eb[1]) / 2
            if side in ("top", "bottom"):
                spot = (mx - tw / 2, my - 15 if side == "top" else my + 2)
            else:
                spot = (mx + 4, my - 7) if side == "right" else (mx - tw - 4, my - 7)
            draw.text(spot, text, fill=color, font=font, stroke_width=3, stroke_fill="white")


# ----- the command ---------------------------------------------------------------------------------

def draw(repo, client, ident, saved=False, out=None, rotate=0):
    """Preview the part's package with the working copy's edits (none with `saved`) and draw it
    into `out` (default: package.png in the part's folder), turned by `rotate` degrees for the
    drawing only. Stores nothing on the server."""
    uuid = repo.resolve(ident)
    folder = repo.parts()[uuid]["path"]
    pattern, edits = (None, {}) if saved else local_edits(repo, uuid)
    geometry = preview(client, uuid, pattern, edits)
    if geometry.get("level") == "none":
        raise RepoError(f"{folder}: the server has no package to draw (no package drawing read and no package type)")
    for row in geometry.get("dimensions") or []:
        if row["key"] in edits and row.get("state") == "read":
            row["state"] = "typed"          # an edit equal to the read value still shows as yours
    path = out or str(repo.working(f"{folder}/{PNG}"))
    render(turned(geometry, rotate), path,
           f"{folder.rsplit('/', 1)[-1]}  ({geometry.get('pattern') or 'no package type'})"
           + (f"  -- drawn turned {rotate % 360} deg, the footprint is not" if rotate % 360 else "")
           + ("  -- with local edits, not pushed" if edits or pattern else ""))
    return {"path": folder, "png": path, "pattern": pattern, "edits": edits, "summary": summary(geometry),
            "terminals": [{k: t.get(k) for k in ("number", "pin", "kind", "side", "at", "size", "absent")}
                          for t in geometry.get("terminals") or []],
            "dimensions": [{k: r.get(k) for k in ("key", "letter", "label", "value", "nominal", "state")}
                           for r in geometry.get("dimensions") or []],
            "checks": [{k: c.get(k) for k in ("severity", "code", "message")} for c in geometry.get("checks") or []]}
