"""Command-line front end: same operations as the MCP server, no MCP client needed."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _p(obj):
    print(json.dumps(obj, indent=2, default=str))


def main(argv=None):
    ap = argparse.ArgumentParser(prog='lbrn', description='LightBurn .lbrn/.lbrn2 toolkit')
    sub = ap.add_subparsers(dest='cmd', required=True)

    a = sub.add_parser('inspect', help='summarise layers, images, text, bbox')
    a.add_argument('path')

    a = sub.add_parser('render', help='render a PNG preview')
    a.add_argument('path'); a.add_argument('-o', '--out')
    a.add_argument('--mode', choices=['fill', 'wire'], default='fill')
    a.add_argument('--px', type=int, default=1000)

    a = sub.add_parser('diff', help='compare two projects')
    a.add_argument('a'); a.add_argument('b')

    a = sub.add_parser('coin', help='depth map PNG -> masked, jig-centred 3D-slice project')
    a.add_argument('depthmap'); a.add_argument('-o', '--out')
    a.add_argument('--template', help='project supplying layers + jig circle (default: bundled jig35)')
    a.add_argument('--crop', choices=['rim', 'edge'], default='rim')
    a.add_argument('--inset-px', type=float, default=0.0)
    a.add_argument('--radius-px', type=float)
    a.add_argument('--diameter-mm', type=float)
    a.add_argument('--preview', action='store_true', help='also write <out>.png')
    a.add_argument('-f', '--force', action='store_true', help='overwrite output')

    a = sub.add_parser('test-grid', help='material test grid (one layer per cell)')
    a.add_argument('out')
    a.add_argument('--rows', required=True, help='param=v1,v2,..  e.g. frequency=30000,40000,50000')
    a.add_argument('--cols', required=True, help='param=v1,v2,..  e.g. maxPower=30,40,50')
    a.add_argument('--base', default='{}', help='JSON of fixed settings')
    a.add_argument('--cell-mm', type=float, default=5.0)
    a.add_argument('--template'); a.add_argument('--title')

    args = ap.parse_args(argv)

    from .core import Project
    from .render import render

    if args.cmd == 'inspect':
        from .server import _images, _texts
        p = Project(args.path); s = p.summary(); s['images'] = _images(p); s['texts'] = _texts(p); _p(s)
    elif args.cmd == 'render':
        out = args.out or str(Path(args.path).with_suffix(f'.{args.mode}.png'))
        render(Project(args.path), out, px=args.px, mode=args.mode); print(out)
    elif args.cmd == 'diff':
        from .server import lbrn_diff
        _p(lbrn_diff.__wrapped__(args.a, args.b) if hasattr(lbrn_diff, '__wrapped__') else lbrn_diff(args.a, args.b))
    elif args.cmd == 'coin':
        from .coin import coin_from_depthmap
        out = Path(args.out or Path(args.depthmap).with_suffix('.lbrn2'))
        if out.exists() and not args.force:
            sys.exit(f'{out} exists (use -f)')
        res = coin_from_depthmap(args.depthmap, out, template=args.template, crop=args.crop, inset_px=args.inset_px,
                                 radius_px=args.radius_px, diameter_mm=args.diameter_mm)
        if args.preview:
            cx, cy = res['jig_center_mm']; h = res['diameter_mm'] / 2 + 2
            render(Project(out), str(out.with_suffix('.png')), px=800, bbox=(cx - h, cy - h, cx + h, cy + h), margin_mm=0)
            res['preview'] = str(out.with_suffix('.png'))
        _p(res)
    elif args.cmd == 'test-grid':
        from .build import material_test
        def parse(spec):
            k, v = spec.split('=', 1)
            return k, [float(x) if '.' in x else int(x) for x in v.split(',')]
        rk, rv = parse(args.rows); ck, cv = parse(args.cols)
        _, cells = material_test(args.out, rk, rv, ck, cv, base=json.loads(args.base), cell_mm=args.cell_mm,
                                 template=args.template, title=args.title)
        _p({'saved': args.out, 'cells': cells})


if __name__ == '__main__':
    main()
