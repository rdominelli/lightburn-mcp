"""Cairo preview renderer for LightBurn projects (Y-up mm -> PNG).

mode='fill'  approximates the burn: Scan layers filled even-odd *per layer* (LightBurn
             fills all closed shapes of a layer together), images drawn, masks clipped.
mode='wire'  outlines only + images, matching LightBurn's embedded thumbnail style.
"""
from __future__ import annotations

import io

import cairo
from PIL import Image

from .core import Project, bitmap_bytes

from .build import LB_PALETTE as PALETTE
TOOL = {30: '#ff6a00', 31: '#00b0ff'}
BITMAP_FLIP = False  # LightBurn stores Bitmap Data bottom-up: PNG row 0 sits at local -H/2


def rgb(hexs):
    h = hexs.lstrip('#')
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def layer_color(idx):
    if idx in TOOL:
        return TOOL[idx]
    return PALETTE[idx % len(PALETTE)] if idx >= 0 else '#000000'


def _add_subpaths(ctx, subpaths):
    for sp in subpaths:
        if not sp:
            continue
        ctx.move_to(*sp[0][1])
        for seg in sp:
            if seg[0] == 'B':
                ctx.curve_to(*seg[2], *seg[3], *seg[4])
            else:
                ctx.line_to(*seg[2])
        end, start = sp[-1][-1], sp[0][1]
        if abs(end[0] - start[0]) < 1e-6 and abs(end[1] - start[1]) < 1e-6:
            ctx.close_path()


def render(project: Project, out_path=None, px=1200, margin_mm=2.0, mode='fill', show_hidden=True,
           show_tool=True, layers=None, bbox=None, background='#ffffff') -> bytes:
    geo = project.geometry()
    lmeta = {l.index: l for l in project.layers()}
    if layers is not None:
        keep = set(layers)
        geo = [g for g in geo if g['cut'] in keep]
    kind_of = lambda g: lmeta[g['cut']].kind if g['cut'] in lmeta else 'Cut'
    hidden_of = lambda idx: idx in lmeta and lmeta[idx].params.get('hide') == '1'
    if not show_tool:
        geo = [g for g in geo if kind_of(g) != 'Tool']
    if not show_hidden:
        geo = [g for g in geo if not hidden_of(g['cut'])]
    bb = bbox or project.bbox(geo) or (0, 0, 100, 100)
    x0, y0, x1, y1 = bb
    x0 -= margin_mm; y0 -= margin_mm; x1 += margin_mm; y1 += margin_mm
    w_mm, h_mm = max(x1 - x0, 1e-3), max(y1 - y0, 1e-3)
    s = px / max(w_mm, h_mm)
    W, H = max(1, int(w_mm * s)), max(1, int(h_mm * s))
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    ctx = cairo.Context(surf)
    ctx.set_source_rgb(*rgb(background)); ctx.paint()
    ctx.translate(-x0 * s, y1 * s)
    ctx.scale(s, -s)

    # 1) images
    for g in geo:
        if g['kind'] == 'bitmap':
            _draw_bitmap(ctx, g, 0.35 if hidden_of(g['cut']) else 1.0)

    # 2) per-layer even-odd fills
    if mode == 'fill':
        by_layer = {}
        for g in geo:
            if g['kind'] == 'path' and not g.get('is_mask') and kind_of(g) == 'Scan':
                by_layer.setdefault(g['cut'], []).append(g)
        for idx in sorted(by_layer, key=lambda i: -int(lmeta[i].params.get('priority', 0)) if i in lmeta else 0):
            ctx.new_path()
            for g in by_layer[idx]:
                _add_subpaths(ctx, g['subpaths'])
            ctx.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            ctx.set_source_rgba(*rgb(layer_color(idx)), 0.5 * (0.4 if hidden_of(idx) else 1))
            ctx.fill()

    # 3) outlines
    for g in sorted(geo, key=lambda g: kind_of(g) == 'Tool'):
        if g['kind'] != 'path':
            continue
        k = kind_of(g)
        alpha = 0.4 if hidden_of(g['cut']) else 1.0
        if mode == 'fill' and k == 'Scan':
            alpha *= 0.6
        ctx.new_path()
        _add_subpaths(ctx, g['subpaths'])
        ctx.set_source_rgba(*rgb(layer_color(g['cut'])), alpha)
        ctx.save(); ctx.identity_matrix()
        ctx.set_line_width(1.4 if k == 'Tool' else 0.8)
        if k == 'Tool' or g.get('is_mask'):
            ctx.set_dash([5, 3])
        ctx.stroke(); ctx.restore()

    buf = io.BytesIO()
    surf.write_to_png(buf)
    data = buf.getvalue()
    if out_path:
        with open(out_path, 'wb') as f:
            f.write(data)
    return data


def _load_image(el):
    raw = bitmap_bytes(el) if el is not None else None
    if not raw:
        return None
    try:
        im = Image.open(io.BytesIO(raw))
        if im.mode.startswith('I'):
            im = im.point(lambda v: v / 256).convert('L')
        return im.convert('RGBA')
    except Exception:
        return None


def _draw_bitmap(ctx, g, alpha):
    im = _load_image(g.get('data_el'))
    if im is None:
        return
    # cairo ARGB32 = premultiplied BGRA
    im = im.convert('RGBa')
    r, gch, b, a = im.split()
    bgra = Image.merge('RGBA', (b, gch, r, a)).tobytes()
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, im.width)
    isurf = cairo.ImageSurface.create_for_data(bytearray(bgra), cairo.FORMAT_ARGB32, im.width, im.height, stride)
    ctx.save()
    if g.get('mask'):
        ctx.new_path(); _add_subpaths(ctx, g['mask']); ctx.clip()
    ctx.transform(cairo.Matrix(*g['m']))
    if BITMAP_FLIP:
        ctx.translate(-g['W'] / 2, g['H'] / 2)
        ctx.scale(g['W'] / im.width, -g['H'] / im.height)
    else:
        ctx.translate(-g['W'] / 2, -g['H'] / 2)
        ctx.scale(g['W'] / im.width, g['H'] / im.height)
    ctx.set_source_surface(isurf, 0, 0)
    ctx.paint_with_alpha(alpha)
    ctx.restore()
