"""Builders: create shapes/layers/projects and encode them in LightBurn's lbrn2 format."""
from __future__ import annotations

import base64
import io
import math
from pathlib import Path

from lxml import etree

from .core import IDENT, Project, fmt, mat_mul, set_xform

APP_VERSION = '1.7.08'
FONT_CANDIDATES = [
    '/usr/share/fonts/TTF/DejaVuSans-Bold.ttf',                       # Arch
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',           # Debian/Ubuntu
    '/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf',         # Fedora
    '/usr/share/fonts/liberation/LiberationSans-Bold.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
    '/Library/Fonts/Arial Bold.ttf', '/System/Library/Fonts/Supplemental/Arial Bold.ttf',  # macOS
    'C:/Windows/Fonts/arialbd.ttf',                                    # Windows
]


def default_font() -> str:
    """$LBRN_FONT, else the first common bold sans found, else fc-match."""
    import os
    import shutil
    import subprocess
    env = os.environ.get('LBRN_FONT')
    if env and Path(env).is_file():
        return env
    for c in FONT_CANDIDATES:
        if Path(c).is_file():
            return c
    if shutil.which('fc-match'):
        out = subprocess.run(['fc-match', '-f', '%{file}', 'sans:bold'], capture_output=True, text=True).stdout.strip()
        if out and Path(out).is_file():
            return out
    raise FileNotFoundError('no TTF font found; set LBRN_FONT=/path/to/font.ttf')

# LightBurn layer palette (C00..C29). Index -> hex; T1=30, T2=31 are tool layers.
LB_PALETTE = ['#000000', '#0000FF', '#FF0000', '#00E000', '#D0D000', '#FF8000', '#00E0E0', '#FF00FF',
              '#B4B4B4', '#0000A0', '#A00000', '#00A000', '#A0A000', '#C08000', '#00A0FF', '#A000A0',
              '#808080', '#7D87B9', '#BB7784', '#4A6FE3', '#D33F6A', '#8CD78C', '#F0B98D', '#F6C4E1',
              '#FA9ED4', '#500A78', '#B45A00', '#004754', '#86FA88', '#FFDB66']

INDENT = '\n    '


# ---------------------------------------------------------------- encoding
def encode_path(subpaths) -> tuple[str, str]:
    """subpaths: list of segment lists [('L', p0, p1) | ('B', p0, c0, c1, p1)] -> (VertList, PrimList).
    Vertices are emitted per subpath; closed subpaths reuse their first vertex."""
    verts, prims = [], []  # verts: [x, y, c0, c1]
    for sp in subpaths:
        if not sp:
            continue
        start = len(verts)
        verts.append([*sp[0][1], None, None])
        closed = _close(sp[-1][-1], sp[0][1])
        for i, seg in enumerate(sp):
            a = len(verts) - 1
            last = i == len(sp) - 1
            if last and closed:
                b = start
            else:
                verts.append([*seg[-1], None, None])
                b = len(verts) - 1
            if seg[0] == 'B':
                verts[a][2] = seg[2]
                verts[b][3] = seg[3]
            prims.append(('B' if seg[0] == 'B' else 'L', a, b))
    vl = []
    for x, y, c0, c1 in verts:
        s = f'V{fmt(x)} {fmt(y)}'
        s += f'c0x{fmt(c0[0])}c0y{fmt(c0[1])}' if c0 else 'c0x1'
        s += f'c1x{fmt(c1[0])}c1y{fmt(c1[1])}' if c1 else 'c1x1'
        vl.append(s)
    pl = ''.join(f'{t}{a} {b}' for t, a, b in prims)
    return ''.join(vl), pl


def _close(p, q, eps=1e-6):
    return abs(p[0] - q[0]) < eps and abs(p[1] - q[1]) < eps


# ---------------------------------------------------------------- text -> curves
def text_to_subpaths(text: str, height_mm: float, font_path: str | None = None,
                     align: str = 'center', letter_spacing: float = 0.0):
    """Outline text with fontTools. Returns subpaths in mm, baseline at y=0, Y-up.
    height_mm = cap height. align: left|center|right (about x=0)."""
    from fontTools.pens.basePen import BasePen
    from fontTools.ttLib import TTFont

    font = TTFont(font_path or default_font())
    gs = font.getGlyphSet()
    cmap = font.getBestCmap()
    cap = getattr(font['OS/2'], 'sCapHeight', 0) or font['head'].unitsPerEm * 0.7
    k = height_mm / cap

    class P(BasePen):
        def __init__(self):
            super().__init__(gs); self.subs = []; self.cur = []; self.last = None; self.ox = 0
        def T(self, p): return ((p[0] + self.ox) * k, p[1] * k)
        def _moveTo(self, p):
            self.cur = []; self.start = self.last = self.T(p)
        def _lineTo(self, p):
            q = self.T(p); self.cur.append(('L', self.last, q)); self.last = q
        def _curveToOne(self, p1, p2, p3):
            q = self.T(p3); self.cur.append(('B', self.last, self.T(p1), self.T(p2), q)); self.last = q
        def _closePath(self):
            if self.cur and not _close(self.last, self.start):
                self.cur.append(('L', self.last, self.start))
            if self.cur:
                self.subs.append(self.cur)
            self.cur = []
        _endPath = _closePath

    pen = P()
    x = 0.0
    for ch in text:
        gname = cmap.get(ord(ch))
        if gname is None:
            continue
        pen.ox = x
        gs[gname].draw(pen)
        x += gs[gname].width + letter_spacing / k
    width = x * k
    dx = {'left': 0, 'center': -width / 2, 'right': -width}[align]
    return [[(s[0],) + tuple((p[0] + dx, p[1]) for p in s[1:]) for s in sp] for sp in pen.subs], width


# ---------------------------------------------------------------- element builders
def _shape(parent, type_, cut, xform=IDENT, **attrs):
    el = etree.Element('Shape', Type=type_, CutIndex=str(cut), **{k: str(v) for k, v in attrs.items()})
    notes = parent.find('Notes') if parent.tag == 'LightBurnProject' else None
    (notes.addprevious(el) if notes is not None else parent.append(el))
    xf = etree.SubElement(el, 'XForm')
    xf.text = ' '.join(fmt(v) for v in xform)
    return el


def add_path(project_or_parent, cut, subpaths, xform=IDENT):
    parent = project_or_parent.root if isinstance(project_or_parent, Project) else project_or_parent
    vl, pl = encode_path(subpaths)
    el = _shape(parent, 'Path', cut, xform)
    etree.SubElement(el, 'VertList').text = vl
    etree.SubElement(el, 'PrimList').text = pl
    _tidy(parent)
    return el


def add_rect(project, cut, cx, cy, w, h, cr=0):
    el = _shape(project.root, 'Rect', cut, (1, 0, 0, 1, cx, cy), W=fmt(w), H=fmt(h), Cr=fmt(cr))
    _tidy(project.root); return el


def add_ellipse(project, cut, cx, cy, rx, ry=None):
    el = _shape(project.root, 'Ellipse', cut, (1, 0, 0, 1, cx, cy), Rx=fmt(rx), Ry=fmt(ry if ry is not None else rx))
    _tidy(project.root); return el


def add_text_curves(project, cut, text, cx, cy, height_mm, font_path=None, align='center'):
    subs, width = text_to_subpaths(text, height_mm, font_path, align)
    if not subs:
        return None, 0
    return add_path(project, cut, subs, (1, 0, 0, 1, cx, cy)), width


def png_to_lbrn_data(png_bytes: bytes) -> tuple[str, int, int]:
    """Flip vertically (LightBurn stores bitmaps bottom-up) and base64 PNG-encode."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(png_bytes))
    if im.mode not in ('L', 'RGB', 'RGBA', 'LA'):
        im = im.point(lambda v: v / 256).convert('L') if im.mode.startswith('I') else im.convert('RGBA')
    im = ImageOps.flip(im)
    buf = io.BytesIO(); im.save(buf, 'PNG')
    return base64.b64encode(buf.getvalue()).decode(), im.width, im.height


def add_bitmap(project, cut, png_path, cx, cy, width_mm, height_mm=None):
    raw = Path(png_path).read_bytes()
    data, wpx, hpx = png_to_lbrn_data(raw)
    W, H = wpx * 25.4 / 96, hpx * 25.4 / 96   # native size at 96 dpi, like LightBurn
    sx = width_mm / W
    sy = (height_mm / H) if height_mm else sx
    el = _shape(project.root, 'Bitmap', cut, (sx, 0, 0, sy, cx, cy), W=fmt(W), H=fmt(H), Gamma='1', Contrast='0',
                Brightness='0', EnhanceAmount='0', EnhanceRadius='0', EnhanceDenoise='0',
                File=str(Path(png_path).resolve()), SourceHash='0', Data=data)
    _tidy(project.root); return el


def replace_bitmap(project, bitmap_el, png_path, keep='width'):
    """Swap a Bitmap's pixels, keeping its placement/rotation/mask. Physical size is preserved
    along `keep` ('width'|'height'|'both'); 'both' may change aspect."""
    from .core import parse_xform
    raw = Path(png_path).read_bytes()
    data, wpx, hpx = png_to_lbrn_data(raw)
    oldW, oldH = float(bitmap_el.get('W')), float(bitmap_el.get('H'))
    a, b, c, d, e, f = parse_xform(bitmap_el)
    phys_w = oldW * math.hypot(a, b); phys_h = oldH * math.hypot(c, d)
    W, H = wpx * 25.4 / 96, hpx * 25.4 / 96
    sx_old, sy_old = math.hypot(a, b), math.hypot(c, d)
    if keep == 'height':
        sx_new = sy_new = phys_h / H
    elif keep == 'both':
        sx_new, sy_new = phys_w / W, phys_h / H
    else:
        sx_new = sy_new = phys_w / W
    rx, ry = sx_new / sx_old, sy_new / sy_old
    set_xform(bitmap_el, (a * rx, b * rx, c * ry, d * ry, e, f))
    bitmap_el.set('W', fmt(W)); bitmap_el.set('H', fmt(H))
    bitmap_el.set('Data', data); bitmap_el.set('File', str(Path(png_path).resolve()))
    bitmap_el.set('SourceHash', '0')
    project._geom_cache = None
    return {'old_mm': [round(phys_w, 3), round(phys_h, 3)], 'new_mm': [round(W * sx_new, 3), round(H * sy_new, 3)]}


# ---------------------------------------------------------------- layers
LAYER_DEFAULTS = {
    'Scan': {'maxPower': 50, 'maxPower2': 20, 'speed': 1000, 'frequency': 30000, 'numPasses': 1,
             'interval': 0.03, 'crossHatch': 1, 'anglePerPass': 37, 'autoRotate': 1},
    'Cut': {'maxPower': 50, 'maxPower2': 20, 'speed': 500, 'frequency': 30000, 'numPasses': 1},
    'Tool': {},
}


def add_layer(project, index, kind='Scan', name=None, defaults=True, **params):
    if any(l.index == index for l in project.layers()):
        raise ValueError(f'layer {index} exists')
    tag = 'CutSetting_Img' if kind == 'Image' else 'CutSetting'
    el = etree.Element(tag, type=kind)
    vals = {'index': index, 'name': name or (f'T{index - 29}' if index >= 30 else f'C{index:02d}')}
    if defaults:
        vals.update(LAYER_DEFAULTS.get(kind, {}))
    vals.update(params)
    vals.setdefault('priority', index)
    for k, v in vals.items():
        etree.SubElement(el, k, Value=str(v))
    # insert after last CutSetting (or after UIPrefs)
    kids = list(project.root)
    pos = max([i for i, c in enumerate(kids) if isinstance(c.tag, str) and
               (c.tag.startswith('CutSetting') or c.tag in ('UIPrefs', 'VariableText', 'Thumbnail'))] + [-1]) + 1
    project.root.insert(pos, el)
    _tidy(project.root)
    return el


def _tidy(el, level=1):
    """Re-indent element in LightBurn's 4-space style (cosmetic only)."""
    etree.indent(el, space='    ', level=level - 1)


# ---------------------------------------------------------------- new project
def new_project(path, device_name='', template: str | None = None):
    """Create an empty project. If template is given, copy its root attributes, VariableText and UIPrefs
    (but no layers or shapes) so device-specific defaults carry over."""
    root = etree.Element('LightBurnProject', AppVersion=APP_VERSION, DeviceName=device_name, FormatVersion='1',
                         MaterialHeight='0', MirrorX='False', MirrorY='False')
    if template:
        t = etree.parse(template).getroot()
        for k, v in t.attrib.items():
            root.set(k, v)
        root.set('FormatVersion', '1')
        for tag in ('VariableText', 'UIPrefs'):  # (no shapes copied, so nothing to snap)
            src = t.find(tag)
            if src is not None:
                root.append(etree.fromstring(etree.tostring(src)))
    else:
        vt = etree.SubElement(root, 'VariableText')
        for k, v in (('Start', 0), ('End', 999), ('Current', 0), ('Increment', 1), ('AutoAdvance', 0)):
            etree.SubElement(vt, k, Value=str(v))
    etree.SubElement(root, 'Notes', ShowOnLoad='0', Notes='')
    tree = etree.ElementTree(root)
    etree.indent(tree, space='    ')
    write_tree(tree, path)
    return Project(path)


def write_tree(tree, path):
    body = etree.tostring(tree, encoding='UTF-8', xml_declaration=False)
    Path(path).write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n' + body + b'\n')


# ---------------------------------------------------------------- material test grid
def material_test(path, row_param: str, row_values, col_param: str, col_values, base: dict | None = None,
                  kind='Scan', cell_mm=5.0, gap_mm=1.5, origin=(55, 55), label_layer=29, label_params=None,
                  label_h=1.2, title=None, device_name='', template=None, shape='square'):
    """Galvo material test: one layer per cell (LightBurn settings are per-layer), max 29 cells.
    Labels are converted to curves on `label_layer`. Grid centred on `origin` (mm)."""
    rows, cols = list(row_values), list(col_values)
    n = len(rows) * len(cols)
    if n > 29:
        raise ValueError(f'{n} cells > 29 available layers (C00-C28); shrink the grid')
    p = new_project(path, device_name, template)
    base = dict(base or {})
    pitch = cell_mm + gap_mm
    gw, gh = len(cols) * pitch - gap_mm, len(rows) * pitch - gap_mm
    ox, oy = origin[0] - gw / 2, origin[1] + gh / 2   # top-left of grid (Y-up)
    idx = 0
    cells = []
    for r, rv in enumerate(rows):
        for c, cv in enumerate(cols):
            params = dict(base); params[row_param] = rv; params[col_param] = cv
            params['priority'] = idx
            add_layer(p, idx, kind, name=f'C{idx:02d}', defaults=not base, **params)
            cx = ox + c * pitch + cell_mm / 2
            cy = oy - r * pitch - cell_mm / 2
            if shape == 'circle':
                add_ellipse(p, idx, cx, cy, cell_mm / 2)
            else:
                add_rect(p, idx, cx, cy, cell_mm, cell_mm)
            cells.append({'layer': idx, row_param: rv, col_param: cv, 'center_mm': [round(cx, 3), round(cy, 3)]})
            idx += 1
    lp = {'maxPower': 40, 'speed': 1500, 'frequency': 30000, 'numPasses': 1, 'interval': 0.03}
    lp.update(label_params or {})
    add_layer(p, label_layer, 'Scan', name=f'C{label_layer:02d}', **lp)
    for c, cv in enumerate(cols):   # column headers
        add_text_curves(p, label_layer, _short(cv), ox + c * pitch + cell_mm / 2, oy + 1.0, label_h)
    for r, rv in enumerate(rows):   # row headers (right-aligned, left of grid)
        add_text_curves(p, label_layer, _short(rv), ox - 1.0, oy - r * pitch - cell_mm / 2 - label_h / 2, label_h, align='right')
    add_text_curves(p, label_layer, f'{col_param} →', origin[0], oy + 1.0 + label_h * 2, label_h)
    add_text_curves(p, label_layer, f'{row_param} ↓', ox - 1.0, oy + 1.0 + label_h * 2, label_h, align='right')
    if title:
        add_text_curves(p, label_layer, title, origin[0], oy - gh - 1.0 - label_h * 1.3, label_h * 1.3)
    p.save()
    return p, cells


def _short(v):
    if isinstance(v, float) and v >= 1000 and v % 1000 == 0:
        return f'{int(v / 1000)}k'
    if isinstance(v, int) and v >= 1000 and v % 1000 == 0:
        return f'{v // 1000}k'
    return f'{v:g}' if isinstance(v, float) else str(v)
