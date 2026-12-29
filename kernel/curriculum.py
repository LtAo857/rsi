"""Search-only difficulty stages. Independent validation always uses the original suite."""

from functools import partial
import json
import random
import statistics

from .diagnostics import diagnose_evaluation
from .evaluation import tasks
from .pagination_tasks import make_extended_pagination_tasks


def ladder(benchmark, size):
    if benchmark == 'basic':
        return ('advanced', 'compound')
    if benchmark == 'engineering':
        return ('stress',)
    if benchmark == 'advanced':
        return ('compound',)
    return {'compact': ('hard_sql', 'messy'), 'full': ('hard_sql', 'messy'),
            'hard': ('messy',), 'messy': ('hard_sql',),
            'pagination': ('extended', 'triple_filter'),
            'pagination_extended': ('triple_filter',)}[size]


def advance(previous, number, parent, active, scores, stages):
    level = previous.get('level', 0)
    streak = 0
    if level < len(stages) and parent == active and scores and min(scores) >= .95:
        consecutive = previous.get('round') == number-1 and previous.get('active') == active
        streak = 1 + (previous.get('streak', 0) if consecutive else 0)
        if streak >= 2:
            level += 1
            streak = 0
    return dict(level=level, streak=streak, active=active, round=number)


def compound_tasks(seed):
    rng = random.Random(seed)
    result = []
    for _ in range(3):
        rows = [dict(value=rng.randint(-20, 80), weight=rng.randint(1, 5),
                     group=rng.choice('abc')) for _ in range(14)]
        threshold = rng.randrange(10, 31)
        rows[0]['value'] = threshold
        rows[1]['value'] = threshold+1
        filtered = [r for r in rows if r['value'] > threshold]
        totals = {}
        for r in filtered:
            totals[r['group']] = totals.get(r['group'], 0) + r['value'] * r['weight']
        observation = json.dumps(dict(rows=rows, threshold=threshold))
        for name, goal, expected in (
            ('median_above', 'Return the median of values strictly above threshold.',
             statistics.median(r['value'] for r in filtered)),
            ('max_weighted_group', 'Keep values strictly above threshold. Return the largest group sum of value * weight.',
             max(totals.values()))):
            result.append((dict(operation=name, observation=observation, instruction=goal), expected))
    return result


def score_trial(engine, root, seed, stages):
    base = engine.score(root, seed)
    if not stages:
        return base
    rows = list(base['traces'])
    boundaries = [len(rows)]
    for index, stage in enumerate(stages):
        # Disjoint from ordinary search, confirmation and validation seeds.
        extra_seed = seed * 8 + index
        if stage == 'advanced':
            cases = [(t, y) for t, y in tasks(extra_seed, suite='advanced')
                     if t['operation'] not in ('sum', 'count', 'mean')]
            extra = engine.score_cases(root, cases)
        elif stage == 'stress':
            from .engineering import cases as engineering_cases
            extra = engine.score_cases(root, engineering_cases(extra_seed, stress=True))
        elif stage == 'compound':
            extra = engine.score_cases(root, compound_tasks(extra_seed))
        elif stage == 'hard_sql':
            extra = engine.score_datadesk(root, extra_seed, extra_only=True)
        elif stage == 'messy':
            extra = engine.score_messy(root, extra_seed)
        elif stage in ('extended', 'triple_filter'):
            maker = partial(make_extended_pagination_tasks, triple=stage == 'triple_filter')
            extra = engine.score_pagination(root, extra_seed, maker=maker)
        else:
            raise ValueError('unknown curriculum stage')
        rows.extend(extra['traces'])
        boundaries.append(len(rows))
    result = dict(base, traces=rows, score=sum(row['ok'] for row in rows)/len(rows),
                  stages=list(stages), boundaries=boundaries)
    if engine.benchmark == 'datadesk':
        result.pop('families', None)
        result.pop('scope', None)
        result = diagnose_evaluation(result)
    return result
