"""Validated paths and hashes for model input bundles."""
import hashlib
import json
import os
from pathlib import Path

def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()

def tree_digest(path):
    path = Path(path)
    if path.is_file():
        return {path.name: digest(path)}
    if not path.is_dir():
        raise FileNotFoundError(path)
    files = {}
    for p in sorted(path.rglob('*')):
        if p.is_symlink():
            raise ValueError(f'Symlinks are not accepted in input bundles: {p}')
        if p.is_file():
            files[p.relative_to(path).as_posix()] = digest(p)
    if not files:
        raise ValueError(f'Empty input bundle: {path}')
    return files

def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False)

def atomic_json(path, value):
    p = Path(path)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_text(canonical(value), encoding='utf-8')
    os.replace(tmp, p)

def inside(root, relative):
    root = Path(root).resolve()
    p = (root / relative).resolve()
    if not p.is_relative_to(root) or p == root:
        raise ValueError(f'Path escapes bundle: {relative}')
    return p

def _node(tree, path):
    nodes = [tree]
    bits = path.strip('/').split('/')
    if bits and bits[0] == tree.get('Name'):
        bits = bits[1:]
    for bit in bits:
        nodes = [c for n in nodes for c in n.get('Children', []) if c.get('Name') == bit]
    if len(nodes) != 1:
        raise ValueError(f'APSIM node path must match exactly once: {path} ({len(nodes)} matches)')
    return nodes[0]
