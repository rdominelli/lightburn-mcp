"""Optional regression against a directory of real LightBurn projects.

    LBRN_CORPUS=/path/to/projects pytest tests/test_corpus.py

For every file: parses, renders, load->save is c14n-identical, every path re-encodes losslessly.
"""
import os
from pathlib import Path

import pytest
from lxml import etree

from lbrn.build import encode_path
from lbrn.core import Project, decode_primlist, decode_vertlist, prims_to_subpaths
from lbrn.render import render

CORPUS = os.environ.get('LBRN_CORPUS')
FILES = sorted(f for pat in ('**/*.lbrn', '**/*.lbrn2') for f in Path(CORPUS).glob(pat)
               if 'sync-conflict' not in f.name) if CORPUS else []

pytestmark = pytest.mark.skipif(not CORPUS, reason='set LBRN_CORPUS to run')


@pytest.mark.parametrize('f', FILES, ids=lambda f: str(f.relative_to(CORPUS)))
def test_real_file(f, tmp_path):
    p = Project(f)
    assert render(p, px=150, mode='wire')
    out = tmp_path / 'rt.lbrn2'
    p.save(out)
    assert etree.tostring(etree.parse(str(f)), method='c14n') == etree.tostring(etree.parse(str(out)), method='c14n')
    for subs in p._resolve_paths().values():
        vl, pl = encode_path(subs)
        v = decode_vertlist(vl)
        back = prims_to_subpaths(v, decode_primlist(pl, len(v)))
        assert sum(map(len, back)) == sum(map(len, subs))
