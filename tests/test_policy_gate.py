"""Joint solver and policy edits must earn the policy change independently."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from kernel.engine import Engine, SOURCE


class JointEdit(Engine):
    def code(self, workspace, prompt, log, command=None):
        result = super().code(workspace, prompt, log, command)
        if log.name == 'coder.log':
            with (workspace/'evolution/policy.py').open('a') as stream:
                stream.write('\n# unchanged behavior\n')
            path = workspace/'.rsi-proposal.json'
            proposal = json.loads(path.read_text())
            proposal['changes'][0]['files'].append('evolution/policy.py')
            path.write_text(json.dumps(proposal))
        return result


class PolicyGateTests(unittest.TestCase):
    def run_joint(self, **kwargs):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        engine = JointEdit(temp.name, [sys.executable, str(SOURCE/'examples/demo_coder.py')],
                           trials=1, **kwargs)
        with contextlib.redirect_stdout(io.StringIO()):
            row = engine.run(1)[0]
        self.assertEqual(row['stage'], 'policy_gate', row.get('reason'))
        self.assertFalse(row['accepted'])
        self.assertEqual(row['gains']['shared'], ['task'])
        self.assertEqual(engine.state()['active'], row['parent'])
        self.assertEqual(len(list(engine.versions.iterdir())), 1)
        self.assertFalse((engine.root/'offspring.json').exists())
        return row

    def test_joint_edit_cannot_ride_solver_gain_into_ranking(self):
        row = self.run_joint(candidates=2, select_best=True)
        first = row['attempts'][0]
        self.assertFalse(first.get('qualified'))
        self.assertFalse(first['policy_gate']['passed'])
        pairs = first['policy_gate']['pairs']
        self.assertEqual(len(pairs), 2)
        self.assertEqual(len({r[k] for r in pairs for k in ('seed', 'heldout_seed')}), 4)
        self.assertEqual([r['baseline'] for r in pairs], [.5, .5])
        self.assertTrue((Path(row['audit'])/'attempt-0/policy-gate/result.json').is_file())

    def test_budget_exhaustion_during_gate_prevents_publication(self):
        row = self.run_joint(max_calls=6)
        self.assertIn('budget exhausted', row['reason'])
