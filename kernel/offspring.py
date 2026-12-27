"""Paired one-step policy diagnostic. No publishing or search-history feedback."""

import shutil
import uuid

from .diagnostics import compact_evidence, task_failure_evidence
from .evidence import stamp, verified_pairs
from .ledger import read_usage, token_breakdown
from .search import candidate_workspace, patch_stats
from .store import atomic_json, identity, manifest


def compare_offspring(engine, seeds):
    """Caller holds the state lock. Both planners receive identical source and data."""
    if not engine.command or type(seeds) is not int or not 1 <= seeds <= 10:
        raise ValueError('requires a coder and 1–10 seeds')
    active = engine.recover(engine.state())['active']
    initial = next(r['active'] for r in engine.recent_history(None) if r['type'] == 'initialized')
    base = engine.version(initial)
    if identity(base) != initial:
        raise ValueError('initial generation hash mismatch')
    audit = engine.root / 'offspring' / uuid.uuid4().hex
    audit.mkdir(parents=True)
    usage = engine.root / 'usage.json'
    rows = []
    arms = [('initial', initial), ('active', active)]
    for i in range(seeds):
        seed = 2 * 10**12 + 2*i
        visible = engine.score(base, seed)
        hidden = stamp(dict(engine.score(base, seed+1, heldout=True), seed=seed+1))
        evidence = {'task_evaluation': compact_evidence(visible),
                    'failures': task_failure_evidence([visible]) or [{'id': 'maintenance', 'kind': 'maintenance'}],
                    'search': {'target': 'agent', 'edit_budget': engine.search.edit_budget, 'prune': False}}
        row = {'seed': seed, 'heldout_seed': seed+1, 'baseline': hidden['score']}
        for label, version in arms[::1 if i % 2 == 0 else -1]:
            before = read_usage(usage)
            with candidate_workspace(base) as planner, candidate_workspace(base) as candidate:
                shutil.rmtree(planner / 'evolution')
                shutil.copytree(engine.version(version) / 'evolution', planner / 'evolution')
                strategy = engine.analyze(planner, evidence)
                inputs = dict(evidence, strategy=strategy)
                prompt = engine.call(planner, 'plan', evidence=inputs, goal=(
                    'Improve only agent/ using the supplied evidence. Preserve all solver interfaces. '
                    'Do not change evolution/ or access supervisor files, tests or answers.'))
                engine.code(candidate, prompt, audit / f'{i}-{label}.log')
                (candidate / '.rsi-proposal.json').unlink(missing_ok=True)
                try:
                    engine.validate_tree(candidate)
                    if (manifest(candidate / 'evolution') != manifest(base / 'evolution')
                            or patch_stats(base, candidate)['lines'] > engine.search.edit_budget):
                        raise ValueError('outside edit scope or budget')
                    engine.health(candidate)
                except (ValueError, RuntimeError, SyntaxError) as exc:
                    # Invalid edits leave the parent unchanged and remain in the denominator.
                    result = {'invalid': str(exc)[:300], 'gain': 0, 'score': hidden['score']}
                else:
                    scored = stamp(dict(engine.score(candidate, seed+1, heldout=True), seed=seed+1))
                    pairs = verified_pairs(scored, hidden, scored['score'], hidden['score'])
                    if not pairs:
                        raise ValueError('unmatched diagnostic evidence')
                    result = {'score': scored['score'], 'gain': scored['score'] - hidden['score'],
                              'improved': sum(a > b for a, b in pairs), 'regressed': sum(a < b for a, b in pairs)}
                row[label] = dict(result, costs=token_breakdown(before, read_usage(usage)))
        rows.append(row)
        atomic_json(audit / f'{i}.json', row)
    report = {'initial': initial, 'active': active, 'pairs': rows, 'audit': str(audit),
              'mean_gain': {label: sum(r[label]['gain'] for r in rows) / seeds for label, _ in arms},
              'scope': 'One-step edits on a common starting solver. Shared baseline costs excluded from arms.'}
    atomic_json(audit / 'result.json', report)
    atomic_json(engine.root / 'offspring.json', report)
    return report
