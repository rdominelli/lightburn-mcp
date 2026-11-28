"""Self-contained tests (no private files). Set LBRN_CORPUS=/dir/of/real/projects to also run
the real-file regression in test_corpus.py."""
import io
import math

import numpy as np
import pytest
from lxml import etree
from PIL import Image, ImageDraw, ImageOps

from lbrn.build import (add_bitmap, add_ellipse, add_layer, add_path, add_text_curves, encode_path,
                        material_test, new_project)
from lbrn.coin import bake_circle, coin_from_depthmap, detect_coin, find_rim_inner
from lbrn.core import Project, bitmap_bytes, decode_primlist, decode_vertlist, prims_to_subpaths
from lbrn.render import render


# ------------------------------------------------------------------ fixtures
def synthetic_depthmap(path, w=900, h=600, cx=450, cy=300, r_edge=260, rim=22, groove=10):
    """Black background, coin disc with a bright outer rim, dark groove, then a radial-gradient face."""
    yy, xx = np.indices((h, w))
    d = np.hypot(xx - cx, yy - cy)
    img = np.zeros((h, w), np.uint8)
    face = r_edge - rim - groove
    img[d <= face] = (180 - 80 * d[d <= face] / face).astype(np.uint8)
    img[(d > face) & (d <= r_edge - rim)] = 10          # groove
    img[(d > r_edge - rim) & (d <= r_edge)] = 254       # rim
    Image.fromarray(img).save(path)
    return {'cx': cx, 'cy': cy, 'r_edge': r_edge, 'rim_inner': r_edge - rim}


def orientation_png(path, n=200):
    im = Image.new('L', (n, n), 0)
    ImageDraw.Draw(im).rectangle([0, 0, n - 1, n // 5], fill=255)   # bright bar along the TOP edge
    im.save(path)


# ------------------------------------------------------------------ encoding
def test_vertlist_handles_and_defaults():
    v = decode_vertlist('V0 187c0y197.5c1y176.5V19 168c0x8.5c0y168c1x1V5 5c0x1c1x1')
    assert v[0].c0 == (0, 197.5) and v[0].c1 == (0, 176.5)   # missing x -> vertex x
    assert v[1].c0 == (8.5, 168) and v[1].c1 is None          # c1x1 alone = no handle
    assert v[2].c0 is None and v[2].c1 is None


def test_primlist_lineclosed():
    assert decode_primlist('LineClosed', 4) == [('L', 0, 1), ('L', 1, 2), ('L', 2, 3), ('L', 3, 0)]


def test_encode_roundtrip():
    subs = [[('L', (0, 0), (10, 0)), ('B', (10, 0), (12, 3), (12, 7), (10, 10)), ('L', (10, 10), (0, 0))],
            [('L', (20, 20), (30, 20)), ('L', (30, 20), (30, 30))]]
    vl, pl = encode_path(subs)
    v = decode_vertlist(vl)
    back = prims_to_subpaths(v, decode_primlist(pl, len(v)))
    flat = lambda S: [tuple(round(c, 9) for p in seg[1:] for c in p) + (seg[0],) for sp in S for seg in sp]
    assert flat(back) == flat(subs)


# ------------------------------------------------------------------ projects
def test_new_project_roundtrip_and_render(tmp_path):
    f = tmp_path / 'p.lbrn2'
    p = new_project(f)
    add_layer(p, 0, 'Scan'); add_layer(p, 30, 'Tool')
    add_ellipse(p, 30, 50, 50, 20)
    add_path(p, 0, [[('L', (40, 40), (60, 40)), ('L', (60, 40), (50, 60)), ('L', (50, 60), (40, 40))]])
    p.save()
    q = Project(f)
    s = q.summary()
    assert {l['index'] for l in s['layers']} == {0, 30}
    assert s['size_mm'] == [40.0, 40.0]
    raw = f.read_bytes()
    assert raw.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n<LightBurnProject')
    # load -> save is lossless
    g = tmp_path / 'p2.lbrn2'; q.save(g)
    assert etree.tostring(etree.parse(str(f)), method='c14n') == etree.tostring(etree.parse(str(g)), method='c14n')
    png = render(q, px=200)
    assert Image.open(io.BytesIO(png)).size[0] == 200


def test_set_layer_param(tmp_path):
    f = tmp_path / 'p.lbrn2'
    p = new_project(f); add_layer(p, 2, 'Scan', maxPower=50); p.save()
    p = Project(f)
    assert p.set_layer_param(2, 'maxPower', 33) == '50'
    assert p.set_layer_param(2, 'QPulseWidth', 13) is None
    p.save()
    assert Project(f).layer(2).params['QPulseWidth'] == '13'


def test_text_to_curves(tmp_path):
    p = new_project(tmp_path / 't.lbrn2'); add_layer(p, 0, 'Scan')
    el, width = add_text_curves(p, 0, 'HELL', 50, 50, 5)   # no round glyphs: O overshoots cap height
    assert el is not None and 10 < width < 25
    x0, y0, x1, y1 = p.bbox()
    assert abs((y1 - y0) - 5) < 0.3            # cap height honoured
    assert abs((x0 + x1) / 2 - 50) < 0.5       # centred


def test_bitmap_stored_bottom_up(tmp_path):
    """LightBurn stores Bitmap Data vertically flipped; we must write it that way and render it upright."""
    src = tmp_path / 'o.png'; orientation_png(src)
    p = new_project(tmp_path / 'b.lbrn2'); add_layer(p, 0, 'Image')
    add_bitmap(p, 0, src, 50, 50, 20); p.save()
    q = Project(p.path)
    el = [g for g in q.geometry() if g['kind'] == 'bitmap'][0]['el']
    stored = np.array(Image.open(io.BytesIO(bitmap_bytes(el))).convert('L'))
    assert stored[-5].mean() > 200 and stored[5].mean() < 50     # bar at the bottom in storage
    out = np.array(Image.open(io.BytesIO(render(q, px=200, margin_mm=0))).convert('L'))
    assert out[3].mean() > 200 and out[-3].mean() < 50          # rendered upright: white bar on top


def test_material_test(tmp_path):
    f = tmp_path / 'mt.lbrn2'
    p, cells = material_test(f, 'frequency', [30000, 40000], 'maxPower', [30, 40, 50],
                             base={'speed': 1500, 'QPulseWidth': 13})
    assert len(cells) == 6
    q = Project(f)
    l = q.layer(4).params
    assert (l['frequency'], l['maxPower'], l['QPulseWidth']) == ('40000', '40', '13')
    with pytest.raises(ValueError):
        material_test(tmp_path / 'x.lbrn2', 'a', range(6), 'b', range(6))


# ------------------------------------------------------------------ coin pipeline
def test_detect_and_rim(tmp_path):
    f = tmp_path / 'dm.png'; truth = synthetic_depthmap(f)
    g = np.array(Image.open(f))
    det = detect_coin(g)
    assert abs(det['cx'] - truth['cx']) < 1.5 and abs(det['cy'] - truth['cy']) < 1.5
    assert abs(det['r_edge'] - truth['r_edge']) < 2
    r = find_rim_inner(g, det['cx'], det['cy'], det['r_edge'])
    assert abs(r - truth['rim_inner']) < 2


def test_bake_circle_alpha():
    im = Image.new('L', (100, 100), 128)
    out = np.array(bake_circle(im, 50, 50, 40))
    assert out.shape == (80, 80, 4)
    assert out[40, 40, 3] == 255 and out[0, 0, 3] == 0 and out[0, 0, 0] == 255   # white under transparency


def test_coin_from_depthmap(tmp_path):
    f = tmp_path / 'dm.png'; truth = synthetic_depthmap(f)
    out = tmp_path / 'coin.lbrn2'
    res = coin_from_depthmap(f, out)
    assert res['crop']['method'] == 'rim'
    assert abs(res['crop']['radius_px'] - truth['rim_inner']) < 2
    q = Project(out)
    bm = [g for g in q.geometry() if g['kind'] == 'bitmap'][0]
    a, b, c, d, e, ff = bm['m']
    jx, jy = res['jig_center_mm']
    assert abs(e - jx) < 0.1 and abs(ff - jy) < 0.1
    # circle of the crop spans the jig diameter
    assert abs(bm['W'] * a - res['diameter_mm']) < 0.15
    assert q.root.find('Thumbnail') is None
    # layers came from the template
    assert any(l.kind == 'Image' and l.params.get('ditherMode') == '3dslice' for l in q.layers())


def test_coin_edge_fallback(tmp_path):
    """No rim -> falls back to the coin edge and says so."""
    f = tmp_path / 'flat.png'
    yy, xx = np.indices((400, 400)); im = np.where(np.hypot(xx - 200, yy - 200) < 150, 120, 0).astype(np.uint8)
    Image.fromarray(im).save(f)
    res = coin_from_depthmap(f, tmp_path / 'c.lbrn2')
    assert res['crop']['method'].startswith('edge')
    assert abs(res['crop']['radius_px'] - 150) < 2


def test_coin_exact_size_and_centre(tmp_path):
    """No sub-pixel drift: image is exactly the jig diameter and exactly on the jig centre."""
    f = tmp_path / 'dm.png'; synthetic_depthmap(f, cx=451.37, cy=299.62, r_edge=259.3)
    out = tmp_path / 'c.lbrn2'
    res = coin_from_depthmap(f, out)
    xf = [l for l in out.read_text().splitlines() if '<XForm>' in l][-1]
    a, b, c, d, e, ff = map(float, xf.split('>')[1].split('<')[0].split())
    bm = [g for g in Project(out).geometry() if g['kind'] == 'bitmap'][0]
    assert bm["W"] * a == pytest.approx(res["diameter_mm"], abs=1e-6)
    assert (e, ff) == tuple(res['jig_center_mm'])
    assert max(map(abs, res['crop']['pixel_snap_shift_px'])) <= 0.5


def test_snap_numbers():
    from lbrn.core import fmt
    assert fmt(17.499998) == '17.5' and fmt(57.650002) == '57.65'
    assert fmt(0.16271027) == '0.16271027'      # real precision kept
