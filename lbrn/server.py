"""MCP server: inspect, render, diff, edit and generate LightBurn (.lbrn/.lbrn2) projects."""
from __future__ import annotations

import io
import math
import os
import shutil
import sys
import time
from pathlib import Path

if __package__ in (None, ''):  # allow `python lbrn/server.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import MCPServer, Image as MCPImage  # noqa: E402

from lbrn import build, coin  # noqa: E402
from lbrn.core import Project, bitmap_bytes, parse_xform  # noqa: E402
from lbrn.render import render as _render  # noqa: E402

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
import functools  # noqa: E402

mcp = MCPServer('lightburn')
_register = mcp.tool


def _tool():
    """Register a tool; surface our exceptions to the client as readable ToolErrors."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            try:
                return fn(*a, **k)
            except ToolError:
                raise
            except Exception as e:  # noqa: BLE001
                raise ToolError(f'{type(e).__name__}: {e}') from e
        return _register()(wrapper)
    return deco
RENDER_DIR = Path(os.environ.get('LBRN_RENDER_DIR', Path.home() / '.cache' / 'lbrn-mcp'))
RENDER_DIR.mkdir(parents=True, exist_ok=True)


# ------------------------------------------------------------------ helpers
def _out(path: str, output_path: str | None, overwrite: bool) -> Path:
    """Never clobber silently: need output_path, or overwrite=True (which makes a timestamped .bak)."""
    src = Path(path)
    if output_path:
        dst = Path(output_path).expanduser()
        if dst.resolve() == src.resolve():
            if not overwrite:
                raise ValueError('output_path equals input; pass overwrite=true to modify in place')
        else:
            return dst
    elif not overwrite:
        raise ValueError('pass output_path (preferred) or overwrite=true')
    bak = src.with_name(f'{src.stem}.{time.strftime("%Y%m%d-%H%M%S")}.bak{src.suffix}')
    shutil.copy2(src, bak)
    return src


def _num(v):
    try:
        f = float(v)
        return int(f) if f.is_integer() and 'e' not in str(v) else f
    except (TypeError, ValueError):
        return v


def _images(p: Project):
    out = []
    for i, it in enumerate([g for g in p.geometry() if g['kind'] == 'bitmap']):
        el = it['el']
        a, b, c, d, e, f = it['m']
        src = it.get('data_el')
        px = None
        if src is not None:
            from PIL import Image
            try:
                px = list(Image.open(io.BytesIO(bitmap_bytes(src))).size)
            except Exception:
                pass
        out.append({'image_index': i, 'layer': it['cut'], 'file': el.get('File'), 'pixels': px,
                    'size_mm': [round(it['W'] * math.hypot(a, b), 3), round(it['H'] * math.hypot(c, d), 3)],
                    'center_mm': [round(e, 3), round(f, 3)],
                    'rotation_deg': round(math.degrees(math.atan2(b, a)), 2),
                    'embedded': el.get('Data') is not None, 'masked': 'mask' in it})
    return out


def _texts(p: Project):
    return [{'layer': int(el.get('CutIndex', -1)), 'text': el.get('Str'), 'font': (el.get('Font') or '').split(',')[0],
             'height_mm': _num(el.get('H'))}
            for el, _, _ in p.iter_shapes() if el.get('Type') == 'Text']


# ------------------------------------------------------------------ tools
@_tool()
def lbrn_list(directory: str, recursive: bool = True, include_conflicts: bool = False) -> dict:
    """List LightBurn projects under a directory with app version, device, size and layer count.
    Syncthing *.sync-conflict-* copies are skipped unless include_conflicts."""
    root = Path(directory).expanduser()
    pats = ('**/*.lbrn', '**/*.lbrn2') if recursive else ('*.lbrn', '*.lbrn2')
    rows = []
    for pat in pats:
        for f in root.glob(pat):
            if not include_conflicts and 'sync-conflict' in f.name:
                continue
            try:
                p = Project(f); s = p.summary()
                rows.append({'path': str(f), 'modified': time.strftime('%Y-%m-%d %H:%M', time.localtime(f.stat().st_mtime)),
                             'app': s['meta'].get('AppVersion'), 'device': s['meta'].get('DeviceName'),
                             'size_mm': s['size_mm'], 'layers': len(s['layers']),
                             'images': sum(1 for g in p.geometry() if g['kind'] == 'bitmap')})
            except Exception as e:
                rows.append({'path': str(f), 'error': str(e)[:200]})
    return {'count': len(rows), 'projects': sorted(rows, key=lambda r: r.get('modified', ''), reverse=True)}


@_tool()
def lbrn_inspect(path: str) -> dict:
    """Full summary of a project: device/app meta, every layer (cut settings, sub-layers, what shapes
    it holds), embedded images (pixels, physical mm, rotation, mask), text objects, overall bbox."""
    p = Project(path)
    s = p.summary()
    s['images'] = _images(p)
    s['texts'] = _texts(p)
    return s


@_tool()
def lbrn_render(path: str, mode: str = 'fill', layers: list[int] | None = None, show_hidden: bool = True,
                show_tool: bool = True, px: int = 1000) -> list:
    """Render a project preview PNG (Y-up, mm-accurate). mode='fill' approximates the burn
    (scan layers filled even-odd per layer, images drawn and mask-clipped); mode='wire' is
    outline-only like LightBurn's thumbnail. Hidden layers draw faded. Returns the image + saved path."""
    p = Project(path)
    out = RENDER_DIR / f'{Path(path).stem}.{mode}.png'
    data = _render(p, out_path=str(out), px=px, mode=mode, layers=layers, show_hidden=show_hidden, show_tool=show_tool)
    return [MCPImage(data=data, format='png'), f'saved: {out}']


@_tool()
def lbrn_diff(path_a: str, path_b: str) -> dict:
    """Compare two projects (e.g. Side1 vs Side1_v2): layer settings that differ, layers only in one,
    shape counts per layer, images and texts that changed."""
    A, B = Project(path_a), Project(path_b)
    la = {l.index: l for l in A.layers()}; lb = {l.index: l for l in B.layers()}
    layer_changes = {}
    for i in sorted(set(la) & set(lb)):
        pa, pb = la[i].params, lb[i].params
        d = {k: [pa.get(k), pb.get(k)] for k in sorted(set(pa) | set(pb)) if pa.get(k) != pb.get(k)}
        if la[i].kind != lb[i].kind:
            d['type'] = [la[i].kind, lb[i].kind]
        if d:
            layer_changes[i] = d
    cnt = lambda P: {i: sum(1 for g in P.geometry() if g['cut'] == i) for i in {g['cut'] for g in P.geometry()}}
    ca, cb = cnt(A), cnt(B)
    shapes = {i: [ca.get(i, 0), cb.get(i, 0)] for i in sorted(set(ca) | set(cb)) if ca.get(i, 0) != cb.get(i, 0)}
    ia, ib = _images(A), _images(B)
    ta, tb = _texts(A), _texts(B)
    return {
        'meta': {k: [A.meta().get(k), B.meta().get(k)] for k in set(A.meta()) | set(B.meta()) if A.meta().get(k) != B.meta().get(k)},
        'layers_only_in_a': sorted(set(la) - set(lb)), 'layers_only_in_b': sorted(set(lb) - set(la)),
        'layer_setting_changes': layer_changes, 'shape_count_changes_by_layer': shapes,
        'images': None if ia == ib else {'a': ia, 'b': ib},
        'texts': None if ta == tb else {'a': ta, 'b': tb},
        'bbox_mm': [A.summary()['bbox_mm'], B.summary()['bbox_mm']],
    }


@_tool()
def lbrn_set_layer(path: str, index: int, params: dict, output_path: str | None = None,
                   overwrite: bool = False, create_kind: str | None = None) -> dict:
    """Change cut settings on a layer, e.g. {"maxPower": 40, "speed": 1500, "frequency": 45000,
    "QPulseWidth": 13, "numPasses": 10, "interval": 0.002, "hide": 0, "doOutput": 1, "name": "BLACK"}.
    Keys are LightBurn's XML names. If the layer doesn't exist and create_kind is given
    ('Scan'|'Cut'|'Image'|'Tool') it is created. Saves to output_path, or in place with overwrite=true (.bak kept)."""
    p = Project(path)
    dst = _out(path, output_path, overwrite)
    try:
        p.layer(index)
    except KeyError:
        if not create_kind:
            raise
        build.add_layer(p, index, create_kind, defaults=True)
    changes = {k: [p.set_layer_param(index, k, v), str(v)] for k, v in params.items()}
    p.save(dst)
    return {'saved': str(dst), 'layer': index, 'changes': changes}


@_tool()
def lbrn_replace_image(path: str, png_path: str, output_path: str | None = None, overwrite: bool = False,
                       image_index: int = 0, keep: str = 'width') -> dict:
    """Swap the pixels of an embedded bitmap (e.g. a new depth-map iteration) while keeping its
    position, rotation, layer and mask. Physical size kept along `keep` = width|height|both.
    image_index comes from lbrn_inspect().images. Handles LightBurn's bottom-up row storage."""
    p = Project(path)
    dst = _out(path, output_path, overwrite)
    bms = [g for g in p.geometry() if g['kind'] == 'bitmap']
    if not (0 <= image_index < len(bms)):
        raise ValueError(f'image_index {image_index} out of range (project has {len(bms)} images)')
    res = build.replace_bitmap(p, bms[image_index]['el'], png_path, keep)
    p.save(dst)
    return {'saved': str(dst), **res}


@_tool()
def lbrn_add_text(path: str, text: str, layer: int, x_mm: float, y_mm: float, height_mm: float,
                  output_path: str | None = None, overwrite: bool = False, align: str = 'center',
                  font_path: str | None = None) -> dict:
    """Add text converted to curves (no font dependency in LightBurn). (x_mm, y_mm) = baseline anchor,
    height_mm = cap height, align left|center|right. Layer must exist (see lbrn_set_layer create_kind).
    font_path: any TTF/OTF; default $LBRN_FONT or a system bold sans."""
    p = Project(path)
    p.layer(layer)
    dst = _out(path, output_path, overwrite)
    el, width = build.add_text_curves(p, layer, text, x_mm, y_mm, height_mm, font_path, align)
    p.save(dst)
    return {'saved': str(dst), 'width_mm': round(width, 3)}


@_tool()
def lbrn_material_test(output_path: str, row_param: str, row_values: list[float], col_param: str,
                       col_values: list[float], base: dict | None = None, kind: str = 'Scan',
                       cell_mm: float = 5.0, gap_mm: float = 1.5, center_x_mm: float = 55, center_y_mm: float = 55,
                       title: str | None = None, template: str | None = None, shape: str = 'square',
                       label_params: dict | None = None) -> list:
    """Generate a galvo material-test grid: one layer per cell (max 29), params varied over rows x cols
    (e.g. row_param='frequency', col_param='maxPower'); `base` holds the fixed settings (speed,
    QPulseWidth, interval, numPasses, crossHatch...). Labels engraved as curves on layer 29
    (label_params overrides its settings). `template` = an existing .lbrn2 whose device/UI prefs to copy.
    Returns a preview and the cell->settings map."""
    rows = [_num(v) for v in row_values]; cols = [_num(v) for v in col_values]
    p, cells = build.material_test(output_path, row_param, rows, col_param, cols, base=base, kind=kind,
                                   cell_mm=cell_mm, gap_mm=gap_mm, origin=(center_x_mm, center_y_mm),
                                   title=title, template=template, shape=shape, label_params=label_params)
    data = _render(Project(output_path), px=900)
    return [MCPImage(data=data, format='png'), {'saved': output_path, 'cells': cells}]


@_tool()
def lbrn_coin_from_depthmap(dm_path: str, output_path: str | None = None, overwrite: bool = False,
                            crop: str = 'rim', inset_px: float = 0.0, radius_px: float | None = None,
                            template: str | None = None, diameter_mm: float | None = None,
                            layer_params: dict | None = None) -> list:
    """Depth map PNG -> jig-ready 3D-slice coin project in one step (replaces: import DM, image-mask to a
    circle, apply mask, scale, move to jig). Detects the coin disc, crops a circle at source resolution
    (crop='rim' trims the bright outer rim at its inner edge; 'edge' keeps the full disc;
    radius_px/inset_px override), bakes it as RGBA with transparent outside, scales it to the jig circle
    and centres it there. Layers, 3D-slice + cleanup settings and jig come from `template` (default:
    the bundled jig35.lbrn2: 35 mm jig circle @ 57.65,54.9, 3D-slice layer). layer_params tweaks the
    image layer (e.g. {"numPasses": 120}). output_path defaults to <dm>.lbrn2 next to the DM.
    Returns a preview cropped to the jig plus the detection report - check the crop before burning."""
    dst = Path(output_path).expanduser() if output_path else Path(dm_path).with_suffix('.lbrn2')
    if dst.exists() and not overwrite:
        raise ValueError(f'{dst} exists; pass a different output_path or overwrite=true')
    res = coin.coin_from_depthmap(dm_path, dst, template=template, crop=crop, inset_px=inset_px,
                                  radius_px=radius_px, diameter_mm=diameter_mm, layer_params=layer_params)
    cx, cy = res['jig_center_mm']; h = res['diameter_mm'] / 2 + 2
    data = _render(Project(dst), px=800, bbox=(cx - h, cy - h, cx + h, cy + h), margin_mm=0)
    return [MCPImage(data=data, format='png'), res]


@_tool()
def lbrn_format_notes() -> str:
    """Reverse-engineered notes on the LightBurn file format as implemented here (read before hand-editing XML)."""
    here = Path(__file__).resolve().parent
    for cand in (here / 'FORMAT.md', here.parent / 'docs' / 'FORMAT.md'):
        if cand.is_file():
            return cand.read_text()
    return 'FORMAT.md not found; see https://github.com/rdominelli/lightburn-mcp/blob/main/docs/FORMAT.md'


def main():
    mcp.run()


if __name__ == '__main__':
    main()
