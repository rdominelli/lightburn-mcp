"""Depth map -> jig-ready LightBurn coin project.

Automates the usual manual flow: import DM, LightBurn image-mask to a circle that trims the outer rim,
apply mask (baked RGBA crop, transparent outside, white under alpha), scale to the jig circle
diameter, centre on the jig.
"""
from __future__ import annotations

import base64
import io
import math
from pathlib import Path

import numpy as np
from lxml import etree
from PIL import Image, ImageOps

from .build import _shape, _tidy, write_tree
from .core import Project, fmt, parse_xform, snap_numbers

DEFAULT_TEMPLATE = Path(__file__).resolve().parent / 'templates' / 'jig35.lbrn2'


# ---------------------------------------------------------------- detection
def detect_coin(gray: np.ndarray, thresh: int = 40):
    """Find the coin disc. Returns dict(cx, cy, r_edge, bg, fill) in source pixels."""
    import cv2
    h, w = gray.shape
    border = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
    bg = float(np.median(border))
    m = (np.abs(gray.astype(int) - bg) > thresh).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cnts:
        raise ValueError('no coin found: image is uniform against its border')
    c = max(cnts, key=cv2.contourArea)
    pts = c[:, 0, :].astype(float)
    A = np.c_[2 * pts, np.ones(len(pts))]
    cx, cy, k = np.linalg.lstsq(A, (pts ** 2).sum(1), rcond=None)[0]
    r = math.sqrt(k + cx * cx + cy * cy)
    fill = cv2.contourArea(c) / (math.pi * r * r)
    return {'cx': float(cx), 'cy': float(cy), 'r_edge': float(r), 'bg': bg, 'fill': float(fill)}


def radial_profile(gray, cx, cy):
    yy, xx = np.indices(gray.shape)
    rr = np.hypot(xx - cx, yy - cy).astype(int)
    s = np.bincount(rr.ravel(), gray.astype(float).ravel())
    n = np.bincount(rr.ravel())
    return s / np.maximum(n, 1)


def find_rim_inner(gray, cx, cy, r_edge, bright=200, min_rim_frac=0.02, max_rim_frac=0.20):
    """Walk inward from the coin edge across the bright outer rim; return radius where it ends
    (= where a hand-drawn mask would typically cut). None if no clear rim."""
    prof = radial_profile(gray, cx, cy)
    r = int(r_edge)
    # step in past antialiased edge to the rim plateau
    while r > 0 and prof[r] < bright and r > r_edge * (1 - max_rim_frac):
        r -= 1
    start = r
    while r > 0 and prof[r] >= bright:
        r -= 1
    width = start - r
    if prof[start] < bright or width < r_edge * min_rim_frac or (r_edge - r) > r_edge * max_rim_frac:
        return None
    return r + 0.5


# ---------------------------------------------------------------- crop
def bake_circle(img: Image.Image, cx, cy, r, ss=4) -> Image.Image:
    """Crop a circle out of img at source resolution -> RGBA, anti-aliased alpha, white under transparency
    (same as LightBurn's 'Apply Mask')."""
    x0, y0 = int(math.floor(cx - r)), int(math.floor(cy - r))
    x1, y1 = int(math.ceil(cx + r)), int(math.ceil(cy + r))
    g = img.convert('L')
    # pad if circle runs off the image
    pad = max(0, -x0, -y0, x1 - g.width, y1 - g.height)
    if pad:
        g = ImageOps.expand(g, pad, fill=255)
        x0 += pad; x1 += pad; y0 += pad; y1 += pad; cx += pad; cy += pad
    crop = g.crop((x0, y0, x1, y1))
    W, H = crop.size
    yy, xx = np.indices((H * ss, W * ss))
    d = np.hypot((xx + 0.5) / ss + x0 - cx, (yy + 0.5) / ss + y0 - cy)
    a = (d <= r).reshape(H, ss, W, ss).mean(axis=(1, 3))
    alpha = (a * 255).round().astype(np.uint8)
    lum = np.array(crop)
    lum = np.where(alpha == 0, 255, lum).astype(np.uint8)
    return Image.merge('RGBA', [Image.fromarray(lum)] * 3 + [Image.fromarray(alpha)])


# ---------------------------------------------------------------- template / jig
def jig_from_template(tp: Project):
    """Jig circle = locked Ellipse (prefer layer 1 / tool layers); returns (cx, cy, diameter)."""
    best = None
    for el, m, _ in tp.iter_shapes():
        if el.get('Type') != 'Ellipse':
            continue
        score = (el.get('Locked') == '1') * 2 + (el.get('CutIndex') in ('1', '30', '31'))
        if best is None or score > best[0]:
            best = (score, m[4], m[5], 2 * float(el.get('Rx')) * math.hypot(m[0], m[1]))
    if best is None:
        raise ValueError('template has no jig circle (Ellipse)')
    return best[1], best[2], best[3]


def image_layer_index(tp: Project):
    for l in tp.layers():
        if l.kind == 'Image':
            return l.index
    raise ValueError('template has no Image (3D slice) layer')


# ---------------------------------------------------------------- main
def coin_from_depthmap(dm_path, output_path, template=None, crop='rim', inset_px: float = 0.0,
                       radius_px: float | None = None, center_px: tuple | None = None,
                       diameter_mm: float | None = None, center_mm: tuple | None = None,
                       layer_params: dict | None = None, invert: bool = False):
    """crop: 'rim'  = trim the bright outer rim (default),
             'edge' = keep the whole disc to its outer edge,
             or override with radius_px / center_px. inset_px shrinks the circle further."""
    template = Path(template or DEFAULT_TEMPLATE)
    tp = Project(template)
    jx, jy, jd = jig_from_template(tp)
    cx_mm, cy_mm = center_mm or (jx, jy)
    dia = diameter_mm or jd

    img = Image.open(dm_path)
    if img.mode.startswith('I'):
        img = img.point(lambda v: v / 256)
    gray = np.array(img.convert('L'))
    if invert:
        gray = 255 - gray
        img = Image.fromarray(gray)

    det = detect_coin(gray)
    cx, cy = center_px or (det['cx'], det['cy'])
    method = 'manual'
    if radius_px:
        r = radius_px
    elif crop == 'edge':
        r, method = det['r_edge'], 'edge'
    else:
        r = find_rim_inner(gray, cx, cy, det['r_edge'])
        method = 'rim'
        if r is None:
            r, method = det['r_edge'], 'edge (no rim found)'
    r -= inset_px
    # Snap the crop to a whole-pixel square whose side IS the circle's diameter, so the placed
    # image is exactly `dia` mm and exactly centred on the jig (no sub-pixel drift in LightBurn).
    n = max(2, int(round(2 * r)))
    x0, y0 = int(round(cx - n / 2)), int(round(cy - n / 2))
    shift = (x0 + n / 2 - cx, y0 + n / 2 - cy)
    cx, cy, r = x0 + n / 2, y0 + n / 2, n / 2
    baked = bake_circle(img, cx, cy, r)

    # ---- build project: template minus bitmaps/thumbnail
    root = etree.fromstring(etree.tostring(tp.root))
    snap_numbers(root)
    for th in root.findall('Thumbnail'):
        root.remove(th)
    for el in list(root.iter('Shape')):
        if el.get('Type') == 'Bitmap':
            el.getparent().remove(el)
    li = image_layer_index(tp)
    if layer_params:
        for cs in root:
            if cs.tag == 'CutSetting_Img' and cs.find('index').get('Value') == str(li):
                for k, v in layer_params.items():
                    n = cs.find(k)
                    if n is None:
                        n = etree.Element(k); sub = cs.find('SubLayer')
                        (sub.addprevious(n) if sub is not None else cs.append(n))
                    n.set('Value', str(v))

    flipped = ImageOps.flip(baked)
    buf = io.BytesIO(); flipped.save(buf, 'PNG', optimize=True)
    wpx, hpx = baked.size
    W = H = float(fmt(wpx * 25.4 / 96))   # round first, so W * scale == dia without residue
    assert (wpx, hpx) == (n, n), (wpx, hpx, n)
    s = dia / W                     # image side (= circle diameter) spans exactly `dia` mm
    el = _shape(root, 'Bitmap', li, (s, 0, 0, s, cx_mm, cy_mm),
                W=fmt(W), H=fmt(H), Gamma='1', Contrast='0', Brightness='0', EnhanceAmount='0',
                EnhanceRadius='0', EnhanceDenoise='0', File=str(Path(dm_path).resolve()), SourceHash='0',
                Data=base64.b64encode(buf.getvalue()).decode())
    _tidy(root)
    tree = etree.ElementTree(root)
    write_tree(tree, output_path)
    return {
        'saved': str(output_path), 'template': str(template),
        'jig_center_mm': [round(cx_mm, 3), round(cy_mm, 3)], 'diameter_mm': round(dia, 3),
        'detected': {'center_px': [round(det['cx'], 1), round(det['cy'], 1)], 'coin_edge_r_px': round(det['r_edge'], 1),
                     'background': det['bg'], 'roundness': round(det['fill'], 3)},
        'crop': {'method': method, 'center_px': [round(cx, 1), round(cy, 1)], 'radius_px': round(r, 1),
                 'pixel_snap_shift_px': [round(shift[0], 2), round(shift[1], 2)],
                 'trimmed_pct_of_radius': round(100 * (1 - r / det['r_edge']), 1)},
        'image_px': [wpx, hpx], 'mm_per_px': round(dia / (2 * r), 5), 'image_layer': li,
    }
