"""Bounded elite selection and conservative three-way combination of sibling edits."""

import json
from itertools import combinations
from pathlib import Path
import subprocess

from .search import candidate_rank
from .store import identity, manifest, validate_tree


def elites(attempts, limit):
    """Rank distinct confirmed sources, preferring complementary gains."""
    pool = {}
    for arm in sorted((a for a in attempts if a.get('qualified')), key=candidate_rank, reverse=True):
        pool.setdefault(arm['source_id'], arm)
    selected = []
    gains = set()
    while pool and len(selected) < limit:
        winner = max(pool.values(), key=lambda a: (
            bool(selected and set(a['gains']['shared']) - gains), candidate_rank(a)))
        selected.append(pool.pop(winner['source_id']))
        gains.update(winner['gains']['shared'])
    return selected


def snapshot(root, ref):
    folder = Path(ref['audit'])
    if folder.parent != root / 'rounds' or type(ref['attempt']) is not int:
        raise ValueError('invalid elite reference')
    source = folder / f"attempt-{ref['attempt']}" / 'candidate'
    if source.resolve() != source or not source.is_dir() or identity(source) != ref['source_id']:
        raise ValueError('elite snapshot missing or changed')
    validate_tree(source)
    return source


def combine(base, left, right):
    """Compute before writing. Never resolve conflicts by taking one side."""
    original, a, b = [manifest(p) for p in (base, left, right)]
    edits = {}
    for name in sorted(original.keys() | a.keys() | b.keys()):
        prev, x, y = original.get(name), a.get(name), b.get(name)
        if prev == x == y:
            continue
        if x == y or y == prev or x == prev:
            src = right if x == prev else left
            edits[name] = (src / name).read_bytes() if (src / name).is_file() else None
        elif None in (prev, x, y):
            raise ValueError('incompatible addition or deletion')
        else:
            result = subprocess.run(['git', 'merge-file', '-p', '--', left / name, base / name, right / name],
                                    capture_output=True, timeout=15)
            if result.returncode:
                raise ValueError('overlapping changes in ' + name)
            edits[name] = result.stdout
    return edits


def merge_plan(root, audit, current, arms):
    for first, second in combinations(arms, 2):
        pair = (first, second)
        try:
            sources = [snapshot(root, dict(a, audit=str(audit))) for a in pair]
            edits = combine(current, *sources)
        except (ValueError, OSError, subprocess.TimeoutExpired):
            continue
        if not edits or any(all(((source / name).read_bytes() if (source / name).is_file() else None)
                                == value for name, value in edits.items()) for source in sources):
            continue
        return pair, edits
    return None


def materialize(plan, candidate, audit):
    pair, edits = plan
    changes = []
    for arm in pair:
        proposal = json.loads((audit / f"attempt-{arm['attempt']}" / 'proposal.json').read_text())
        changes.extend(proposal['changes'])
    for name, value in edits.items():
        path = candidate / name
        if value is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)
    return {'analysis': 'Three-way merge of two confirmed sibling patches. Recheck combined behavior.',
            'changes': changes}
