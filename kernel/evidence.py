"""Canonical identities for paired evaluations. Excludes answers and model output."""

import hashlib
import json
from pathlib import Path


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


def grader_id():
    root = Path(__file__).parent
    names = ('engine', 'evaluation', 'engineering', 'curriculum', 'datadesk', 'datadesk_tasks', 'pagination_tasks', 'messy_tasks')
    return fingerprint({name: (root / (name + '.py')).read_text() for name in names})


def task_id(data):
    return fingerprint([data.get('stages'), data.get('boundaries'), data['seed'], data.get('data_seed'), data.get('split'), data.get('size'),
                        [row['task'] for row in data['traces']]])


def verified_pairs(new, old, new_score, old_score):
    for data, score in ((new, new_score), (old, old_score)):
        if not isinstance(data, dict) or type(data.get('seed')) is not int:
            return None
        rows = data.get('traces')
        if not isinstance(rows, list) or not rows or any(
                not isinstance(row, dict) or not isinstance(row.get('task'), dict)
                or not row['task'] or type(row.get('ok')) is not bool for row in rows):
            return None
        if (data.get('task_id') != task_id(data) or data.get('grader_id') != grader_id()
                or data.get('score') != score or sum(row['ok'] for row in rows) / len(rows) != score):
            return None
    if new['task_id'] != old['task_id']:
        return None
    return [(int(a['ok']), int(b['ok'])) for a, b in zip(new['traces'], old['traces'])]


def stamp(data):
    return dict(data, task_id=task_id(data), grader_id=grader_id())
