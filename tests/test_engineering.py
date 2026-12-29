import contextlib
import io
import sys
import tempfile
import unittest

from kernel.engine import Engine, SOURCE
from kernel.engineering import admitted, balance, build_time, cache, cases
from kernel.curriculum import score_trial


class EngineeringTests(unittest.TestCase):
    def test_contract_boundaries(self):
        self.assertEqual(cache(dict(capacity=2, ttl=5,
                                    reads=[(0,'a'), (1,'b'), (2,'a'), (3,'c'), (4,'a'), (5,'a')])), 4)
        self.assertEqual(build_time(dict(jobs={'c': [1,['a','b']], 'a': [3,[]], 'b': [7,[]]})), 8)
        self.assertEqual(build_time(dict(jobs={'a': [1,['b']], 'b': [2,['a']]})), -1)
        self.assertEqual(build_time(dict(jobs={'a': [1,['missing']]})), -1)
        self.assertEqual(balance(dict(events=[(0,'a',-5), (1,'a',7), (1,'b',20), (2,'b',3)])), 10)
        self.assertEqual(admitted(dict(limit=1, window=3,
                                       requests=[(0,'a'), (0,'a'), (1,'b'), (2,'a'), (3,'a')])), 3)

    def test_replay_and_holdout(self):
        self.assertEqual(cases(9), cases(9))
        for other in (cases(10), cases(9, True)):
            self.assertEqual(len(other), 12)
            self.assertTrue(all(a != b for (a,_), (b,_) in zip(cases(9), other)))

    def test_engineering_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            engine = Engine(d, [sys.executable, str(SOURCE/'examples/demo_coder.py')],
                            benchmark='engineering', trials=1)
            with contextlib.redirect_stdout(io.StringIO()):
                row = engine.run(1)[0]
            self.assertTrue(row['accepted'], row.get('reason'))
            self.assertEqual(row['candidate'][0], 4/16)
            self.assertEqual(Engine(d).benchmark, 'engineering')
            root = engine.version(engine.state()['active'])
            self.assertEqual(score_trial(engine, root, 1, ['stress'])['boundaries'], [16, 28])
