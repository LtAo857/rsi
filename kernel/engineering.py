"""Seeded programming contracts. Only the inputs and specifications reach the solver."""

import json
import random


def cache(data):
    entries = {}
    misses = 0
    for now, key in data['reads']:
        entries = {k: expiry for k, expiry in entries.items() if expiry > now}
        expiry = entries.pop(key, None)
        if expiry is None:
            misses += 1
            if len(entries) == data['capacity']:
                del entries[next(iter(entries))]
            expiry = now + data['ttl']
        entries[key] = expiry
    return misses


def build_time(data):
    finished = {}
    pending = dict(data['jobs'])
    while pending:
        ready = [k for k, (_, deps) in pending.items() if finished.keys() >= set(deps)]
        if not ready:
            return -1
        for k in ready:
            duration, deps = pending.pop(k)
            finished[k] = duration + max((finished[d] for d in deps), default=0)
    return max(finished.values(), default=0)


def balance(data):
    seen, accounts = set(), {}
    for event, account, delta in data['events']:
        if event not in seen:
            seen.add(event)
            accounts[account] = max(0, accounts.get(account, 0) + delta)
    return sum(accounts.values())


def admitted(data):
    accepted = []
    for now, client in data['requests']:
        recent = sum(c == client and t > now - data['window'] for t, c in accepted)
        if recent < data['limit']:
            accepted.append((now, client))
    return len(accepted)


CONTRACTS = {
    cache: 'Count misses in an initially empty LRU cache. Process reads [time,key] in order. '
           'Expire before reading at time >= insertion + ttl. Hits refresh recency only. '
           'On miss insert, evicting the least recently used live key if full.',
    build_time: 'Return total build time with unlimited parallel workers. Each job is '
                '[duration,prerequisites]. Start immediately once all prerequisites finish. '
                'Return -1 for a cycle or missing dependency.',
    balance: 'Return total final account balance. Process [event_id,account,signed_cents] '
             'in order, keeping only the first occurrence of each event_id globally. '
             'Accounts start at zero. Clamp each account to zero after each debit.',
    admitted: 'Count accepted requests [time,client] in input order. Accept if fewer than '
              'limit previously accepted requests for this client lie in (time-window,time]. '
              'Equal timestamps are processed sequentially. Rejections consume no quota.',
}


def cases(seed, heldout=False, *, stress=False):
    rng = random.Random(f'engineering:{seed}:{heldout}:{stress}')
    result = []
    for batch in range(3):
        n = rng.randint(8, 12) + (10 if heldout or stress else 0)
        names = rng.sample(list('abcdefghijklmnopqrstuvwxyz'), n)
        jobs = {k: [rng.randint(1, 15), rng.sample(names[:i], min(i, rng.randint(1, 3)))]
                for i, k in enumerate(names)}
        if batch == 2:
            jobs[names[0]][1].append('missing' if heldout else names[-1])
        events = [[i, rng.choice('abc'), rng.randint(-90, 120)] for i in range(n)]
        events.insert(2, [events[0][0], 'b', 500])
        events.extend([events[1], [n, 'd', -80], [n+1, 'd', 25]])
        ttl = rng.randint(3, 7)
        reads = [[0, 'a'], [1, 'a'], [ttl, 'a']]
        requests = [[0, 'a'], [0, 'a'], [1, 'a'], [ttl, 'a']]
        for stream in (reads, requests):
            for _ in range(3*n):
                stream.append([stream[-1][0] + rng.randrange(3), rng.choice('abcd')])
        inputs = {cache: dict(reads=reads, capacity=2+batch, ttl=ttl),
                  build_time: dict(jobs=dict(reversed(list(jobs.items())))),
                  balance: dict(events=events),
                  admitted: dict(requests=requests, window=ttl, limit=2)}
        for grader, payload in inputs.items():
            task = dict(operation=grader.__name__, instruction=CONTRACTS[grader],
                        observation=json.dumps(payload, separators=(',', ':')))
            result.append((task, grader(payload)))
    return result
