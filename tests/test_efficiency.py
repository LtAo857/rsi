import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

from kernel.engine import Engine, SOURCE
from kernel.offspring import efficiency, policy_gain
from kernel.search import candidate_rank


def pair(tokens):
    def result(n):
        return dict(improved=2, regressed=0, score=.75, gain=.25, costs={'total_tokens': n})
    return dict(control=result(100), proposed=result(tokens), lost_vs_control=0)


class EfficiencyTests(unittest.TestCase):
    def test_aggregate_uses_total_net_successes_and_total_usage(self):
        rows = [pair(100), pair(300)]
        rows[0]['proposed']['regressed'] = 1
        self.assertEqual(efficiency(rows, 'proposed'), 7.5)
        for bad in (None, 0, -1, False):
            self.assertIsNone(efficiency([pair(100), pair(bad)], 'proposed'))

    def test_cost_path_requires_two_strict_savings_and_same_solved_set(self):
        for bad in (95, 96, 101, None, 0):
            self.assertIsNone(policy_gain([pair(50), pair(bad)], .01, .05))
        rows = [pair(94), pair(94)]
        self.assertEqual(policy_gain(rows, .01, .05), 'policy_efficiency')
        rows[1]['lost_vs_control'] = 1
        self.assertIsNone(policy_gain(rows, .01, .05))
        rows[1]['lost_vs_control'] = 0
        rows[0]['proposed']['regressed'] = 1
        self.assertIsNone(policy_gain(rows, .01, .05))

    def test_rank_preserves_quality_then_prefers_more_efficient_policy(self):
        def rank(rate, score):
            return candidate_rank(dict(
                trials=dict(candidate=[[score, 1]], baseline=[[0, 1]],
                            confirmation=[[score, 1]], baseline_confirmation=[[0, 1]]),
                gains=dict(shared=['task']), policy_gate=dict(
                    pairs=[pair(50), pair(50)], net_correct_per_1k_tokens={'proposed': rate})))
        self.assertGreater(rank(20, .5), rank(10, .5))
        self.assertGreater(rank(10, 1), rank(20, .5))

    def test_policy_only_tie_activates_on_measured_savings(self):
        with tempfile.TemporaryDirectory() as temp:
            coder = Path(temp)/'coder.py'
            coder.write_text(f"""import json, subprocess, sys
prompt = sys.stdin.read()
cost = 80 if 'Read the tests before editing' in prompt else 100
if 'Improve only agent/' in prompt:
    prompt = 'Read the tests before editing. ' + prompt
elif 'solution.py' in prompt:
    prompt = prompt.replace('Read the tests before editing', 'No change')
subprocess.run([sys.executable, {str(SOURCE/'examples/demo_coder.py')!r}], input=prompt,
               text=True, check=True, stdout=subprocess.DEVNULL)
print(json.dumps(dict(type='usage', input_tokens=cost, output_tokens=0)))
""")
            engine = Engine(Path(temp)/'state', [sys.executable, str(coder)], trials=1)
            with contextlib.redirect_stdout(io.StringIO()):
                first, second = engine.run(2)
            self.assertTrue(first['accepted'])
            self.assertTrue(second['accepted'], second.get('reason'))
            self.assertEqual(second['baseline'], second['candidate'])
            self.assertEqual(second['gains']['shared'], ['policy_efficiency'])
            self.assertEqual(second['policy_gate']['net_correct_per_1k_tokens'],
                             {'control': 60, 'proposed': 75})
