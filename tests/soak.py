"""Restart the offline demo in fresh processes and verify persistent invariants."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(rounds=20):
    if not 2 <= rounds <= 100:
        raise ValueError('rounds must be between 2 and 100')
    with tempfile.TemporaryDirectory(prefix='rsi-soak-') as tmp:
        root = Path(tmp) / 'state'

        def cli(*args):
            result = subprocess.run([sys.executable, '-B', '-m', 'kernel', '--state', str(root), *args],
                                    check=True, stdout=subprocess.PIPE, text=True, cwd=ROOT, timeout=120)
            return json.loads(result.stdout) if result.stdout.strip() else None

        cli('init')
        previous = json.loads((root / 'state.json').read_text())['active']
        transactions, seeds = set(), set()
        for number in range(rounds):
            if number == rounds // 2:
                cli('stop')
                check(cli('run', '--demo', '--rounds', '1') is None, 'STOP ignored')
                cli('resume')
            row = cli('run', '--demo', '--rounds', '1', '--trials', '1')
            check(row['round'] == number and row['parent'] == previous, 'generation chain broken')
            check(row['accepted'] == (number < 2), 'unexpected demo activation')
            previous = row.get('active', previous)
            state = json.loads((root / 'state.json').read_text())
            check(state['active'] == previous and state['round'] == number+1, 'state mismatch')
            audit = Path(row['audit'])
            event = json.loads((audit / 'result.json').read_text())
            check(event['transaction'] not in transactions, 'duplicate transaction')
            transactions.add(event['transaction'])
            seed = json.loads((audit / 'base-meta-0.tasks.json').read_text())['seed']
            check(seed not in seeds, 'seed reuse')
            seeds.add(seed)
            check(not (root / 'pending.json').exists(), 'incomplete commit')
        events = [json.loads(line) for line in (root / 'history.jsonl').read_text().splitlines()]
        history = [e['transaction'] for e in events if e['type'] == 'round']
        check(len(history) == rounds and set(history) == transactions, 'history mismatch')
        report = cli('report')
        check(report['accepted_rounds'] == 2 and report['rounds_completed'] == rounds, 'report mismatch')
        return {'rounds': rounds, 'transactions': len(transactions), 'seeds': len(seeds),
                'activations': report['accepted_rounds'], 'mode': 'scripted'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--rounds', type=int, default=20)
    print(json.dumps(run(parser.parse_args().rounds)))
