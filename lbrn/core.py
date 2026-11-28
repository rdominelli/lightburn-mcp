"""LightBurn .lbrn / .lbrn2 project reader/editor.

Design rule: the lxml tree IS the model. We decode geometry for reading/rendering,
but edits mutate the XML in place so anything we don't understand round-trips untouched.
"""
from __future__ import annotations

import base64
import io
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

# ---------------------------------------------------------------- affine math
# XForm "a b c d e f":  x' = a*x + c*y + e ;  y' = b*x + d*y + f
IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m, n):
    """Return m∘n (apply n first, then m)."""
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + c * B, b * A + d * B,
            a * C + c * D, b * C + d * D,
            a * E + c * F + e, b * E + d * F + f)


def apply(m, x, y):
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def parse_xform(el) -> tuple:
    xf = el.find('XForm')
    if xf is None or not (xf.text or '').strip():
        return IDENT
    vals = [float(v) for v in xf.text.split()]
    return tuple(vals) if len(vals) == 6 else IDENT


def snap(v: float, places: int = 4, tol: float = 5e-6) -> float:
    """Undo float32 noise: 17.499998 -> 17.5, 57.650002 -> 57.65 (only when within `tol`)."""
    r = round(v, places)
    return r if abs(v - r) < tol else v


def fmt(v: float) -> str:
    s = f"{snap(v):.8g}"
    return '0' if s == '-0' else s


SNAP_ATTRS = ('Rx', 'Ry', 'W', 'H', 'Cr')


def snap_numbers(root) -> int:
    """Clean float32 noise in shape sizes and XForms in place. Returns number of values changed.
    Only touches values within 5 µm of a 4-decimal number, so real geometry is unaffected."""
    n = 0
    for el in root.iter('Shape'):
        for k in SNAP_ATTRS:
            v = el.get(k)
            if v is not None:
                new = fmt(float(v))
                if new != v:
                    el.set(k, new); n += 1
        xf = el.find('XForm')
        if xf is not None and xf.text:
            new = ' '.join(fmt(float(t)) for t in xf.text.split())
            if new != xf.text.strip():
                xf.text = new; n += 1
    return n


def set_xform(el, m):
    xf = el.find('XForm')
    if xf is None:
        xf = etree.SubElement(el, 'XForm')
        el.remove(xf)
        el.insert(0, xf)
    xf.text = ' '.join(fmt(v) for v in m)


# ---------------------------------------------------------------- geometry decode
@dataclass
class Vert:
    x: float
    y: float
    c0: tuple | None = None   # outgoing handle
    c1: tuple | None = None   # incoming handle


_VSPLIT = re.compile(r'V')
_NUM = r'(-?[\d.]+(?:e-?\d+)?)'


def decode_vertlist(text: str) -> list[Vert]:
    """lbrn2 compact VertList.  'V x y' then optional c0x/c0y/c1x/c1y.
    'c0x1' with no c0y == no handle.  A missing x or y component (when the other is
    present) defaults to the vertex's own coordinate."""
    verts = []
    for part in _VSPLIT.split(text or ''):
        part = part.strip()
        if not part:
            continue
        m = re.match(_NUM + r'\s+' + _NUM, part)
        if not m:
            continue
        x, y = float(m.group(1)), float(m.group(2))
        v = Vert(x, y)
        rest = part[m.end():]
        for k in ('0', '1'):
            mx = re.search(rf'c{k}x{_NUM}', rest)
            my = re.search(rf'c{k}y{_NUM}', rest)
            if my is None and (mx is None or mx.group(1) == '1'):
                continue  # no handle
            hx = float(mx.group(1)) if mx else x
            hy = float(my.group(1)) if my else y
            setattr(v, f'c{k}', (hx, hy))
        verts.append(v)
    return verts


def decode_primlist(text: str, nverts: int) -> list[tuple[str, int, int]]:
    text = (text or '').strip()
    if text in ('LineClosed', 'LineOpen'):
        prims = [('L', i, i + 1) for i in range(nverts - 1)]
        if text == 'LineClosed' and nverts > 2:
            prims.append(('L', nverts - 1, 0))
        return prims
    return [(t, int(a), int(b)) for t, a, b in re.findall(r'([LB])(\d+)\s+(\d+)', text)]


def decode_legacy(el) -> tuple[list[Vert], list]:
    """.lbrn legacy: <V vx= vy= c0x= .../> and <P T="L|B" p0= p1=/>."""
    verts = []
    for v in el.findall('V'):
        g = lambda k: float(v.get(k)) if v.get(k) is not None else None
        vv = Vert(g('vx'), g('vy'))
        if v.get('c0x') is not None:
            vv.c0 = (g('c0x'), g('c0y'))
        if v.get('c1x') is not None:
            vv.c1 = (g('c1x'), g('c1y'))
        verts.append(vv)
    prims = [(p.get('T', 'L'), int(p.get('p0')), int(p.get('p1'))) for p in el.findall('P')]
    return verts, prims


def prims_to_subpaths(verts, prims):
    """Return list of subpaths; each = list of segments: ('L', p0, p1) or ('B', p0, c0, c1, p1)."""
    subs, cur, last = [], [], None
    for t, a, b in prims:
        if a >= len(verts) or b >= len(verts):
            continue
        va, vb = verts[a], verts[b]
        if last is None or a != last:
            if cur:
                subs.append(cur)
            cur = []
        if t == 'B':
            c0 = va.c0 or (va.x, va.y)
            c1 = vb.c1 or (vb.x, vb.y)
            cur.append(('B', (va.x, va.y), c0, c1, (vb.x, vb.y)))
        else:
            cur.append(('L', (va.x, va.y), (vb.x, vb.y)))
        last = b
    if cur:
        subs.append(cur)
    return subs


# ---------------------------------------------------------------- project model
SHAPE_TAGS = ('Shape', 'BackupPath')


@dataclass
class Layer:
    index: int
    name: str
    kind: str            # Cut / Scan / Image / Tool / Offset...
    el: object
    params: dict = field(default_factory=dict)


class Project:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        parser = etree.XMLParser(remove_blank_text=False, huge_tree=True)
        self.tree = etree.parse(str(self.path), parser)
        self.root = self.tree.getroot()
        if self.root.tag != 'LightBurnProject':
            raise ValueError(f'not a LightBurn project: root={self.root.tag}')
        self._geom_cache = None

    # ------------------------------------------------ meta
    @property
    def legacy(self) -> bool:
        return self.root.get('FormatVersion') == '0'

    def meta(self):
        r = self.root
        return {k: r.get(k) for k in r.keys()}

    # ------------------------------------------------ layers
    def layers(self) -> list[Layer]:
        out = []
        for cs in self.root:
            if not isinstance(cs.tag, str) or not cs.tag.startswith('CutSetting'):
                continue
            params = {}
            for c in cs:
                if isinstance(c.tag, str) and c.get('Value') is not None:
                    params[c.tag] = c.get('Value')
            lay = Layer(int(params.get('index', -1)), params.get('name', ''), cs.get('type'), cs, params)
            lay.sublayers = [dict(type=sl.get('type'), index=sl.get('index'),
                                  **{c.tag: c.get('Value') for c in sl if isinstance(c.tag, str)})
                             for sl in cs.findall('SubLayer')]
            out.append(lay)
        return out

    def layer(self, index: int) -> Layer:
        for l in self.layers():
            if l.index == index:
                return l
        raise KeyError(f'no layer with index {index}')

    def set_layer_param(self, index: int, key: str, value):
        el = self.layer(index).el
        node = el.find(key)
        if node is None:
            node = etree.Element(key)
            subs = el.findall('SubLayer')
            (subs[0].addprevious(node) if subs else el.append(node))
            etree.indent(el, space='    ', level=1)
        old = node.get('Value')
        node.set('Value', str(value))
        self._geom_cache = None
        return old

    # ------------------------------------------------ shapes
    def top_shapes(self):
        return [c for c in self.root if c.tag == 'Shape']

    def iter_shapes(self):
        """Yield (element, world_matrix, depth) for every Shape incl. group children.
        Text yields its BackupPath separately via geometry()."""
        def walk(el, m, depth):
            mm = mat_mul(m, parse_xform(el))
            yield el, mm, depth
            if el.get('Type') == 'Group':
                ch = el.find('Children')
                if ch is not None:
                    for c in ch:
                        if c.tag == 'Shape':
                            yield from walk(c, mm, depth + 1)
        for s in self.top_shapes():
            yield from walk(s, IDENT, 0)

    def _resolve_paths(self):
        """Decode every Path/BackupPath once in document order, honouring VertID/PrimID sharing."""
        vreg, preg, out = {}, {}, {}
        for el in self.root.iter(*SHAPE_TAGS):
            if el.get('Type') != 'Path':
                continue
            if self.legacy and el.find('V') is not None:
                verts, prims = decode_legacy(el)
            else:
                vl, pl = el.find('VertList'), el.find('PrimList')
                vid, pid = el.get('VertID'), el.get('PrimID')
                if vl is not None:
                    verts = decode_vertlist(vl.text)
                    if vid:
                        vreg[vid] = verts
                else:
                    verts = vreg.get(vid, [])
                if pl is not None:
                    prims = decode_primlist(pl.text, len(verts))
                    if pid:
                        preg[pid] = prims
                elif pid in preg:
                    prims = preg[pid]
                else:
                    prims = [('L', i, i + 1) for i in range(len(verts) - 1)]
            out[el] = prims_to_subpaths(verts, prims)
        return out

    def geometry(self):
        """List of drawable items in world mm (Y-up):
        {'kind': 'path'|'bitmap', 'cut': int, 'subpaths': [...], 'el': el, 'shape_type': ...}"""
        if self._geom_cache is not None:
            return self._geom_cache
        paths = self._resolve_paths()
        items = []
        bmp_src = {}
        for el, m, depth in self.iter_shapes():
            t = el.get('Type')
            cut = int(el.get('CutIndex', '-1'))
            if t == 'Path':
                subs = paths.get(el, [])
            elif t == 'Ellipse':
                subs = [ellipse_segments(float(el.get('Rx')), float(el.get('Ry')))]
            elif t == 'Rect':
                subs = [rect_segments(float(el.get('W')), float(el.get('H')), float(el.get('Cr', 0) or 0))]
            elif t == 'Polygon':
                n = int(el.get('N', 6))
                rx, ry = float(el.get('Rx')), float(el.get('Ry', el.get('Rx')))
                pts = [(rx * math.cos(2 * math.pi * i / n + math.pi / 2), ry * math.sin(2 * math.pi * i / n + math.pi / 2)) for i in range(n)]
                subs = [[('L', pts[i], pts[(i + 1) % n]) for i in range(n)]]
            elif t == 'Text':
                bp = el.find('BackupPath')
                if bp is not None:
                    # BackupPath carries its own absolute-ish XForm; compose with parent groups only
                    parent_m = mat_mul(m, inv(parse_xform(el)))
                    bm = mat_mul(parent_m, parse_xform(bp))
                    items.append({'kind': 'path', 'cut': int(bp.get('CutIndex', cut)), 'el': el, 'shape_type': 'Text',
                                  'subpaths': transform_subpaths(paths.get(bp, []), bm)})
                continue
            elif t == 'Bitmap':
                key = el.get('File') or ''
                if el.get('Data'):
                    bmp_src[key] = el
                items.append({'kind': 'bitmap', 'cut': cut, 'el': el, 'shape_type': t, 'm': m,
                              'W': float(el.get('W')), 'H': float(el.get('H')),
                              'data_el': el if el.get('Data') else bmp_src.get(key),
                              'mask_id': el.get('MaskID')})
                continue
            else:
                continue
            items.append({'kind': 'path', 'cut': cut, 'el': el, 'shape_type': t,
                          'subpaths': transform_subpaths(subs, m),
                          'shape_id': el.get('ShapeID'), 'used_by': el.get('UsedByID')})
        # link bitmap masks: mask shape has ShapeID == bitmap.MaskID and UsedByID == bitmap.ShapeID
        by_id = {it['shape_id']: it for it in items if it.get('shape_id') is not None and it['kind'] == 'path'}
        for it in items:
            if it['kind'] == 'bitmap' and it.get('mask_id') is not None:
                mk = by_id.get(it['mask_id'])
                if mk is not None:
                    it['mask'] = mk['subpaths']
                    mk['is_mask'] = True
        self._geom_cache = items
        return items

    # ------------------------------------------------ queries
    def bbox(self, items=None):
        xs, ys = [], []
        for it in items or self.geometry():
            for x, y in item_points(it):
                xs.append(x); ys.append(y)
        if not xs:
            return None
        return min(xs), min(ys), max(xs), max(ys)

    def summary(self):
        geo = self.geometry()
        by_layer = {}
        for it in geo:
            d = by_layer.setdefault(it['cut'], {'shapes': 0, 'types': {}})
            d['shapes'] += 1
            d['types'][it['shape_type']] = d['types'].get(it['shape_type'], 0) + 1
        layers = []
        for l in self.layers():
            d = {'index': l.index, 'name': l.name, 'type': l.kind,
                 'params': l.params, 'content': by_layer.get(l.index, {'shapes': 0, 'types': {}})}
            if l.sublayers:
                d['sublayers'] = l.sublayers
            layers.append(d)
        bb = self.bbox()
        return {
            'file': str(self.path), 'meta': self.meta(),
            'layers': layers,
            'orphan_cut_indexes': sorted(set(by_layer) - {l.index for l in self.layers()}),
            'bbox_mm': [round(v, 3) for v in bb] if bb else None,
            'size_mm': [round(bb[2] - bb[0], 3), round(bb[3] - bb[1], 3)] if bb else None,
            'top_level_shapes': len(self.top_shapes()),
            'notes': (self.root.findtext('Notes') or '').strip() or None,
        }

    # ------------------------------------------------ save
    def save(self, path: str | Path | None = None):
        path = Path(path or self.path)
        body = etree.tostring(self.tree, encoding='UTF-8', xml_declaration=False)
        path.write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n' + body + b'\n')
        self.path = path
        return path


# ---------------------------------------------------------------- helpers
def inv(m):
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-15:
        return IDENT
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(ia * e + ic * f), -(ib * e + id_ * f))


K = 0.5522847498


def ellipse_segments(rx, ry):
    pts = [(rx, 0), (0, ry), (-rx, 0), (0, -ry)]
    segs = []
    for i in range(4):
        x0, y0 = pts[i]; x1, y1 = pts[(i + 1) % 4]
        c0 = (x0 - K * rx * (y0 / ry) if ry else x0, y0 + K * ry * (x0 / rx) if rx else y0)
        c1 = (x1 + K * rx * (y1 / ry) if ry else x1, y1 - K * ry * (x1 / rx) if rx else y1)
        segs.append(('B', (x0, y0), c0, c1, (x1, y1)))
    return segs


def rect_segments(w, h, cr=0):
    x0, y0, x1, y1 = -w / 2, -h / 2, w / 2, h / 2
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return [('L', pts[i], pts[(i + 1) % 4]) for i in range(4)]  # TODO corner radius


def transform_subpaths(subs, m):
    out = []
    for sp in subs:
        nsp = []
        for seg in sp:
            nsp.append((seg[0],) + tuple(apply(m, *p) for p in seg[1:]))
        out.append(nsp)
    return out


def item_points(it):
    if it['kind'] == 'bitmap':
        w, h = it['W'] / 2, it['H'] / 2
        for p in ((-w, -h), (w, -h), (w, h), (-w, h)):
            yield apply(it['m'], *p)
    else:
        for sp in it['subpaths']:
            for seg in sp:
                yield seg[1]
                yield seg[-1]


def bitmap_bytes(el) -> bytes | None:
    data = el.get('Data')
    if not data:
        return None
    return base64.b64decode(data)


def thumbnail_bytes(project: Project) -> bytes | None:
    th = project.root.find('Thumbnail')
    if th is None or not th.get('Source'):
        return None
    return base64.b64decode(th.get('Source'))
