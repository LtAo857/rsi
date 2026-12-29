"""Paired one-step comparisons for policy acceptance and standalone diagnostics."""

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
    audit = engine.root / 'offspring' / uuid.uuid4().hex
    audit.mkdir(parents=True)
    arms = [('initial', None), ('active', engine.version(active))]
    initial, rows = _pairs(engine, arms, audit, seeds, 2 * 10**12, heldout=True)
    report = {'initial': initial, 'active': active, 'pairs': rows, 'audit': str(audit),
              'net_correct_per_1k_tokens': {k: efficiency(rows, k) for k, _ in arms},
              'mean_gain': {label: sum(r[label]['gain'] for r in rows) / seeds for label, _ in arms},
              'scope': 'One-step edits on a common starting solver. Shared baseline costs excluded from arms.'}
    atomic_json(audit / 'result.json', report)
    atomic_json(engine.root / 'offspring.json', report)
    return report


def efficiency(rows, label):
    """Pool counts before division. Unknown or unmetered calls cannot win on cost."""
    results = [row[label] for row in rows]
    costs = [r['costs']['total_tokens'] for r in results]
    if not costs or any(type(n) is not int or n <= 0 for n in costs):
        return None
    net = sum(r.get('improved', 0) - r.get('regressed', 0) for r in results)
    return 1000 * net / sum(costs)


def policy_gain(rows, noise_floor, cost_band):
    if len(rows) != 2 or any(
            row.get('lost_vs_control') != 0 or row['proposed']['regressed']
            or row['proposed']['gain'] <= 0 for row in rows):
        return None
    if all(r['proposed']['gain'] - r['control']['gain'] > noise_floor for r in rows):
        return 'policy_gain'
    for row in rows:
        old, new = row['control'], row['proposed']
        if old['score'] != new['score'] or any(efficiency([row], k) is None for k in ('control', 'proposed')):
            return None
        before, after = old['costs']['total_tokens'], new['costs']['total_tokens']
        if (before - after) / before <= cost_band:
            return None
    return 'policy_efficiency'


def policy_gate(engine, current, candidate, audit, number):
    """Selection uses fresh search inputs, never the reserved diagnostic split."""
    folder = audit / 'policy-gate'
    folder.mkdir()
    arms = [('control', current), ('proposed', candidate)]
    initial, rows = _pairs(engine, arms, folder, 2, 3 * 10**12 + number * 4, heldout=False)
    reason = policy_gain(rows, engine.search.noise_floor, engine.search.cost_band)
    result = dict(base=initial, passed=bool(reason), reason=reason, pairs=rows,
                  net_correct_per_1k_tokens={k: efficiency(rows, k) for k, _ in arms})
    atomic_json(folder / 'result.json', result)
    return result


def _pairs(engine, arms, audit, count, start, *, heldout):
    initial = next(r['active'] for r in engine.recent_history(None) if r['type'] == 'initialized')
    base = engine.version(initial)
    if identity(base) != initial:
        raise ValueError('initial generation hash mismatch')
    arms = [(label, version or base) for label, version in arms]
    usage = engine.root / 'usage.json'
    rows = []
    for i in range(count):
        seed = start + 2*i
        visible = engine.score(base, seed)
        hidden = stamp(dict(engine.score(base, seed+1, heldout=heldout), seed=seed+1))
        evidence = {'task_evaluation': compact_evidence(visible),
                    'failures': task_failure_evidence([visible]) or [{'id': 'maintenance', 'kind': 'maintenance'}],
                    'search': {'target': 'agent', 'edit_budget': engine.search.edit_budget, 'prune': False}}
        row = {'seed': seed, 'heldout_seed': seed+1, 'baseline': hidden['score']}
        solved = {}
        for label, version in arms[::1 if i % 2 == 0 else -1]:
            before = read_usage(usage)
            with candidate_workspace(base) as planner, candidate_workspace(base) as candidate:
                shutil.rmtree(planner / 'evolution')
                shutil.copytree(version / 'evolution', planner / 'evolution')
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
                    scored = stamp(dict(engine.score(candidate, seed+1, heldout=heldout), seed=seed+1))
                    pairs = verified_pairs(scored, hidden, scored['score'], hidden['score'])
                    if not pairs:
                        raise ValueError('unmatched diagnostic evidence')
                    solved[label] = {j for j, (ok, _) in enumerate(pairs) if ok}
                    result = {'score': scored['score'], 'gain': scored['score'] - hidden['score'],
                              'improved': sum(a > b for a, b in pairs), 'regressed': sum(a < b for a, b in pairs)}
                row[label] = dict(result, costs=token_breakdown(before, read_usage(usage)))
        if len(solved) == 2:
            row['lost_vs_control'] = len(solved[arms[0][0]] - solved[arms[1][0]])
        rows.append(row)
        atomic_json(audit / f'{i}.json', row)
    return initial, rows
