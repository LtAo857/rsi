"""Verify real process handoff, mutation scope, independent scoring and recovery."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from kernel.evidence import fingerprint, stamp

from kernel.engine import Engine, SOURCE, identity, manifest


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="rsi-tests-")
        self.addCleanup(self.temp.cleanup)
        command = [sys.executable, "-B", str(SOURCE / "examples/demo_coder.py")]
        self.engine = Engine(Path(self.temp.name) / "state", command, timeout=30)

    def run_rounds(self, count):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.engine.run(count)

    def test_two_generations_and_new_policy_handoff(self):
        original_source = {name: manifest(SOURCE / name) for name in ("agent", "evolution")}
        first, second, third = self.run_rounds(3)
        self.assertTrue(first["accepted"])
        self.assertEqual(first['gains']['shared'], ['task'])
        self.assertEqual(second['gains']['shared'], ['repair'])
        self.assertEqual(first["baseline"], [0.5, 0.0])
        self.assertEqual(first["candidate"], [1.0, 0.0])
        self.assertEqual(first["changed"], ["agent/solver.py"])
        self.assertTrue(second["accepted"])
        self.assertNotIn('policy_gate', first)
        self.assertTrue(second['policy_gate']['passed'])
        for pair in second['policy_gate']['pairs']:
            self.assertEqual(pair['control']['gain'], 0)
            self.assertEqual(pair['proposed']['gain'], .5)
        audit = Path(first['audit'])
        def case(label):
            return json.loads((audit / (label + '-0.case.json')).read_text())['name']
        self.assertNotEqual(case('base-meta'), case('base-confirm-meta'))
        self.assertEqual(case('base-confirm-meta'), case('confirm-meta'))
        def seeds(record, label):
            return [json.loads(p.read_text())['seed'] for p in
                    sorted(Path(record['audit']).glob(label + '-*.tasks.json'))]
        self.assertEqual(seeds(first, 'base-meta'), seeds(first, 'candidate-meta'))
        self.assertEqual(seeds(first, 'base-confirm-meta'), seeds(first, 'confirm-meta'))
        all_seeds = [seed for row in (first, second) for label in ('base-meta', 'base-confirm-meta')
                     for seed in seeds(row, label)]
        self.assertEqual(len(set(all_seeds)), 8)
        self.assertEqual(second["planner_version"], first["active"])
        self.assertEqual(second["changed"], ["evolution/policy.py"])
        self.assertEqual(second["confirmation"], [1.0, 1.0])
        self.assertEqual(third["planner_version"], second["active"])
        prompt = (Path(third["audit"]) / "proposal.txt").read_text()
        self.assertIn("Read the tests before editing", prompt)
        self.assertFalse(third["accepted"])
        self.assertEqual(self.engine.state()["active"], second["active"])
        self.assertEqual(original_source, {name: manifest(SOURCE / name)
                                         for name in ("agent", "evolution")})
        result = self.engine.solve({"operation": "sum", "observation":
                                    '```json\n{"values":[100,-7,9]}\n```'})
        self.assertEqual(result, 102)

    def test_round_seeds_do_not_overlap_when_trials_change(self):
        from kernel.engine import trial_seed
        seeds = [trial_seed(r, i, stage) for r in range(30)
                 for i in range(r + 1) for stage in (True, False)]
        self.assertEqual(len(set(seeds)), len(seeds))
        self.assertEqual(seeds[0], trial_seed(0, 0, True))

    def test_diagnosis_and_unknown_costs_cannot_win_a_trial(self):
        from kernel.ledger import token_breakdown, read_usage
        self.engine.initialize()
        version = self.engine.version(self.engine.state()['active'])
        def command(tokens):
            return [sys.executable, '-c', 'print(' + repr(json.dumps({
                'type': 'usage', 'input_tokens': tokens, 'output_tokens': 0,
                'model_response': 'ok'})) + ')']
        self.engine.task_command = command(11)
        messages = {'system': '', 'prompt': 'test'}
        self.engine.model_response(version, messages)
        self.engine.model_response(version, messages, command(23))
        costs = token_breakdown({}, read_usage(self.engine.root / 'usage.json'))
        self.assertEqual((costs['task_tokens'], costs['diagnosis_tokens'], costs['total_tokens']), (11, 23, 34))
        rows = [[1, 1]]
        for task in (11, None, 0):
            for label in ('old', 'new'):
                data = stamp(dict(seed=1, score=1, traces=[dict(task={'id': 1}, ok=True)]))
                (self.engine.root / f'{label}-0.tasks.json').write_text(json.dumps(data))
            for label, total, value in [('old', 34, 11), ('new', 12, task)]:
                (self.engine.root / f'{label}-0.cost.json').write_text(json.dumps(
                    {'tokens': total, 'task_tokens': value}))
            self.assertFalse(self.engine.accept_trials(rows, rows, self.engine.root, 'new', 'old'))

    def test_paired_fallback_requires_complete_matching_trials(self):
        audit = Path(self.temp.name)
        def gains():
            return self.engine.trial_reasons([[0, 1], [1, 1]], [[0, 1]]*2, audit, 'new', 'old')
        for label in ('new', 'old'):
            for i in range(2):
                traces = [{'task': {'id': n}, 'ok': label == 'new' and i == 1} for n in range(5)]
                (audit / f'{label}-{i}.tasks.json').write_text(json.dumps(stamp({'traces': traces, 'seed': i, 'score': sum(r['ok'] for r in traces)/5})))
        self.assertEqual(gains(), {'task'})
        path = audit / 'old-0.tasks.json'
        data = json.loads(path.read_text())
        path.write_text(json.dumps(dict(data, seed=99)))
        self.assertFalse(gains())
        path.write_text(json.dumps(dict(data, traces=[])))
        self.assertFalse(gains())

    def test_prune_rejects_swapped_successes_and_incomplete_evidence(self):
        audit = Path(self.temp.name)
        def accepted():
            return self.engine.accept_trials([[.5, 1]], [[.5, 1]], audit, 'new', 'old', pruning=True)
        self.assertFalse(accepted())
        for label, hit in [('old', 0), ('new', 1), ('new', 0)]:
            traces = [{'task': {'id': i}, 'ok': i == hit} for i in range(2)]
            (audit / f'{label}-0.tasks.json').write_text(json.dumps(stamp({'traces': traces, 'seed': 1, 'score': .5})))
            self.assertEqual(accepted(), label == 'new' and hit == 0)

    def test_experience_survives_history_trimming_and_restart(self):
        self.engine.initialize()
        for i in range(20):
            self.engine.event(type='round', round=i, problems=['sql_error'], accepted=True,
                              attempts=[{'stage': 'review', 'accepted': False},
                                        {'stage': 'activated', 'accepted': True, 'gains': {'shared': ['task']}}])
        self.engine.event(type='validation', round=21, problems=['heldout'])
        evidence = Engine(self.engine.root, self.engine.command).search_evidence()
        self.assertGreater(evidence['history_omitted'], 0)
        self.assertEqual(len(evidence['experience']), 1)
        group = evidence['experience'][0]
        self.assertEqual((group['attempts'], group['accepted'], group['gains']), (40, 20, {'task': 20}))

    def test_ranked_candidates_only_activate_one_reproducible_winner(self):
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, candidates=2, select_best=True)
        record = self.run_rounds(1)[0]
        attempts = record['attempts']
        self.assertEqual(record['selected_attempt'], 0)
        self.assertEqual([a['accepted'] for a in attempts], [True, False])
        self.assertTrue(all(a['qualified'] for a in attempts))
        self.assertEqual([a['focus'] for a in attempts], ['repair', 'workflow'])
        self.assertEqual(self.engine.state()['active'], attempts[0]['source_id'])
        from kernel.search import candidate_rank
        attempts[1]['trials']['candidate'] = [[.9, 0]]
        self.assertGreater(candidate_rank(attempts[0]), candidate_rank(attempts[1]))

    def test_fixed_policy_control_survives_restart(self):
        self.engine = Engine(self.engine.root, self.engine.command, fixed_policy=True, trials=1)
        first = self.run_rounds(1)[0]
        self.assertTrue(first['accepted'])
        self.engine = Engine(self.engine.root, self.engine.command, trials=1)
        second = self.run_rounds(1)[0]
        self.assertTrue(second['fixed_policy'])
        self.assertFalse(second['accepted'])
        self.assertIn('fixed policy', second['reason'])
        self.assertEqual(self.engine.state()['active'], first['active'])
        with self.assertRaisesRegex(ValueError, 'fixed policy'):
            Engine(self.engine.root, self.engine.command, fixed_policy=False)

    def test_metrics_and_comparison_require_current_matching_evidence(self):
        from kernel.reporting import compare_states, summarize_state
        import shutil
        self.engine.initialize()
        root = self.engine.root
        active = self.engine.state()['active']
        self.engine.event(type='round', round=0, accepted=False, attempts=[{}, {}], costs={'total_tokens': 500})
        (root / 'validation.json').write_text(json.dumps({'active_version': active, 'baseline_version': active,
                                                        'baseline_score': .5, 'active_score': .5}))
        metrics = summarize_state(root)['metrics']
        self.assertEqual(metrics['attempts'], 2)
        self.assertEqual(metrics['gain_per_million_round_tokens'], 0)
        other = root.parent / 'other'
        shutil.copytree(root, other)
        def evaluate(path, score, seed, version=active):
            data = stamp(dict(score=score, split='heldout', seed=seed,
                              traces=[dict(task={'id': i}, ok=i < score * 4) for i in range(4)]))
            (path / 'evaluation.json').write_text(json.dumps({'active': version, 'evaluation': data,
                                                             'task_model_id': fingerprint(None)}))
        evaluate(root, .5, 1)
        for version, seed, expected in [('stale', 1, None), (active, 2, None), (active, 1, .25)]:
            evaluate(other, .75, seed, version)
            self.assertEqual(compare_states(root, other)['comparison']['score_delta'], expected)

    def test_html_report_escapes_external_text_and_preserves_state(self):
        self.engine.initialize()
        self.engine.event(type='round', round=0, parent='abc', accepted=False,
                          baseline=[.5, 1], reason='<script>hello</script>')
        path = self.engine.root / 'history.jsonl'
        before = path.read_bytes()
        page = subprocess.check_output([sys.executable, '-m', 'kernel', '--state', str(self.engine.root),
                                        'report', '--html'], text=True, cwd=SOURCE)
        self.assertIn('&lt;script&gt;', page)
        self.assertNotIn('<script>', page)
        self.assertIn('<svg', page)
        self.assertEqual(path.read_bytes(), before)

    def test_all_gain_paths_require_matched_evidence(self):
        audit = Path(self.temp.name)
        for label, ok in [('base', False), ('new', True)]:
            data = stamp(dict(seed=12, score=int(ok), traces=[dict(task={'id': 1}, ok=ok)]))
            (audit / f'{label}-0.tasks.json').write_text(json.dumps(data))
        def gains():
            return self.engine.trial_reasons([[1, 1]], [[0, 0]], audit, 'new', 'base')
        self.assertEqual(gains(), {'task', 'repair'})
        for label in ('new', 'base'):
            (audit / f'{label}-1.tasks.json').write_bytes((audit / f'{label}-0.tasks.json').read_bytes())
        self.assertFalse(self.engine.trial_reasons([[1, 1]]*2, [[0, 0]]*2, audit, 'new', 'base'))
        path = audit / 'new-0.tasks.json'
        for change in [stamp(dict(data, seed=13)), dict(data, grader_id='different'),
                       dict(data, score=0), dict(data, traces=[]), None]:
            path.write_text(json.dumps(change))
            self.assertFalse(gains())
        path.unlink()
        self.assertFalse(gains())

    def test_interrupted_round_replays_once_without_new_calls(self):
        from unittest.mock import patch
        root = self.engine.root
        self.engine.initialize()
        with patch.object(self.engine, 'event', side_effect=OSError('history interrupted')):
            with self.assertRaisesRegex(OSError, 'history interrupted'):
                self.run_rounds(1)
        usage = (root / 'usage.json').read_bytes()
        pending = json.loads((root / 'pending.json').read_text())
        with (root / 'history.jsonl').open('ab') as stream:
            stream.write(json.dumps(pending['event'], ensure_ascii=False).encode()[:31])
        restarted = Engine(root, self.engine.command)
        with patch.object(restarted, 'report', side_effect=OSError('report interrupted')):
            with self.assertRaisesRegex(OSError, 'report interrupted'):
                restarted.initialize()
        for _ in range(2):
            state = restarted.initialize()
            self.assertEqual(state['round'], 1)
            self.assertEqual(state['active'], pending['event']['active'])
        rows = [r for r in restarted.recent_history() if r['type'] == 'round']
        self.assertEqual(rows, [pending['event']])
        self.assertEqual(json.loads((Path(rows[0]['audit']) / 'result.json').read_text()), rows[0])
        self.assertEqual(usage, (root / 'usage.json').read_bytes())
        self.assertFalse((root / 'pending.json').exists())

    def test_pending_initialization_refuses_conflicting_history(self):
        from unittest.mock import patch
        with patch.object(self.engine, 'event', side_effect=OSError):
            with self.assertRaises(OSError):
                self.engine.initialize()
        path = self.engine.root / 'history.jsonl'
        path.write_text('unexpected\n')
        with self.assertRaisesRegex(RuntimeError, 'history conflicts'):
            self.engine.initialize()
        self.assertEqual(path.read_text(), 'unexpected\n')

    def test_compare_rejects_different_models_tasks_and_graders(self):
        from kernel.reporting import compare_states
        def make(name, model, task, grader):
            path = self.engine.root / name
            path.mkdir(exist_ok=True)
            (path / 'state.json').write_text(json.dumps(dict(active=name)))
            (path / 'runtime.json').write_text(json.dumps(dict(task_command=[model])))
            data = stamp(dict(seed=12, split='heldout', score=1, traces=[dict(task={'id': task}, ok=True)]))
            data['grader_id'] = grader
            (path / 'evaluation.json').write_text(json.dumps(dict(active=name, evaluation=data,
                                                                  task_model_id=fingerprint([model]))))
            return path
        a = make('a', 'model1', 1, 'v1')
        for model, task, grader in [('model2', 1, 'v1'), ('model1', 2, 'v1'), ('model1', 1, 'v2')]:
            result = compare_states(a, make('b', model, task, grader))['comparison']
            self.assertEqual(result['same_runtime'], model == 'model1')
            self.assertFalse(result['matched_evaluation'])
            self.assertIsNone(result['score_delta'])

    def test_batched_trials_stop_only_on_irrecoverable_loss(self):
        from unittest.mock import patch
        with self.assertRaises(ValueError):
            Engine(self.engine.root, trials=2, max_trials=1)
        e = Engine(self.engine.root, trials=2, max_trials=5)
        calls = []
        def trial(root, audit, label, number, *, confirmation, start, stop):
            calls.append((root, start, stop))
            return [[{'base': .5, 'bad': .25, 'good': .75}[root], 1] for i in range(start, stop)]
        baseline = []
        with patch.object(e, 'trials', side_effect=trial):
            for name, size in [('good', 5), ('bad', 2)]:
                rows, old = e.paired_batches('base', name, None, None, 0, baseline)
                self.assertEqual((len(rows), len(old)), (size, size))
        self.assertEqual([c for c in calls if c[0] == 'base'], [('base', 0, 2), ('base', 2, 4), ('base', 4, 5)])
        self.assertEqual(calls[-1], ('bad', 0, 2))

    def test_batched_round_confirms_at_planned_limit(self):
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, max_trials=3)
        row = self.run_rounds(1)[0]
        self.assertTrue(row['accepted'])
        self.assertEqual({len(v) for v in row['trials'].values()}, {3})

    def test_offspring_diagnostic_uses_common_parent_without_activation(self):
        from kernel.offspring import compare_offspring
        self.engine.initialize()
        history = self.engine.root / 'history.jsonl'
        before = history.read_bytes()
        state = self.engine.state()
        versions = set(self.engine.versions.iterdir())
        result = compare_offspring(self.engine, 1)
        self.assertEqual(result['mean_gain'], {'initial': 0, 'active': 0})
        self.assertEqual(history.read_bytes(), before)
        self.assertEqual(state, self.engine.state())
        self.assertEqual(versions, set(self.engine.versions.iterdir()))
        self.assertEqual(json.loads((self.engine.root / 'usage.json').read_text())['calls'], 2)

    def test_duplicate_candidate_skips_scoring_after_completed_trial(self):
        from kernel.search import related_edits
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, candidates=2,
                             select_best=True, deduplicate=True)
        record = self.run_rounds(1)[0]
        first, duplicate = record['attempts']
        self.assertTrue(first['accepted'])
        self.assertEqual(duplicate['stage'], 'duplicate')
        self.assertEqual(duplicate['duplicate_of'], 0)
        self.assertNotIn('trials', duplicate)
        history = self.engine.recent_history(None)
        edits = related_edits(history, set(record['problems']))
        self.assertEqual(len(edits), 1)
        self.assertTrue(edits[0]['proposed_effect'])
        self.assertFalse(related_edits(history, {'other_problem'}))

    def test_branch_can_continue_unselected_candidate_without_overwriting_parent(self):
        from kernel.reporting import summarize_state
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, candidates=2, select_best=True)
        row = self.run_rounds(1)[0]
        state = self.engine.state()
        dest = self.engine.root.parent / 'branch'
        with self.assertRaises(ValueError):
            self.engine.branch(0, 99, dest)
        self.assertEqual(len(summarize_state(self.engine.root)['qualified_candidates']), 2)
        branch = self.engine.branch(0, 1, dest)
        self.assertEqual(branch['active'], row['attempts'][1]['source_id'])
        with self.assertRaises(ValueError):
            self.engine.branch(0, 1, dest)
        child = Engine(dest, self.engine.command, trials=1)
        with contextlib.redirect_stdout(io.StringIO()):
            result = child.run(1)[0]
        def seed(r):
            return json.loads((Path(r['audit']) / 'base-meta-0.tasks.json').read_text())['seed']
        self.assertNotEqual(seed(result), seed(row))
        self.assertEqual(state, self.engine.state())
        (Path(row['audit']) / 'attempt-1/candidate/agent/solver.py').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'snapshot'):
            self.engine.branch(0, 1, dest.parent / 'tampered')

    def test_long_history_keeps_bounded_context_and_all_prior_counts(self):
        self.engine.initialize()
        for i in range(200):
            self.engine.event(type='round', round=i, problems=['sql_error'], stage='coding',
                              accepted=False, reason='x'*4000, changed=['agent/solver.py'])
        evidence = self.engine.search_evidence()
        self.assertEqual(evidence['experience'][0]['attempts'], 200)
        self.assertEqual(evidence['search']['attempts']['agent'], 200)
        self.assertLessEqual(len(json.dumps(evidence['history'])), 30000)
        self.assertEqual(evidence['history'][-1]['round'], 199)

    def test_comparison_dashboard_suppresses_unmatched_delta(self):
        from kernel.dashboard import render_comparison
        from kernel.reporting import compare_states
        self.engine.initialize()
        self.engine.event(type='round', round=0, accepted=False, baseline=[.5, 1],
                          reason='<bad>', attempts=[dict(qualified=True, source_id='abc',
                          gains={'shared': ['task']}, accepted=False, attempt=1)])
        report = compare_states(self.engine.root, self.engine.root)
        page = render_comparison(report)
        self.assertIn('暂不计算分差', page)
        self.assertIn('可分支', page)
        self.assertNotIn('<bad>', page)
        self.assertEqual(page.count('<svg'), 2)
        report['comparison']['score_delta'] = .125
        self.assertIn('+12.5 个百分点', render_comparison(report))

    def test_elites_merge_retest_and_resume(self):
        class Fixture(Engine):
            def score(self, root, seed, heldout=False):
                rows = [dict(task={'id': i}, ok=(root / 'agent' / name).exists())
                        for i, name in enumerate(('a.md', 'b.md'))]
                return dict(traces=rows, score=sum(r['ok'] for r in rows)/2)
            def meta_probe(self, *args, **kwargs):
                return 1
            def code(self, workspace, prompt, log, command=None):
                name = 'agent/a.md' if log.parent.name == 'attempt-0' else 'agent/b.md'
                (workspace / name).write_text(name)
                change = dict(files=[name], failure_id='task-0', cause='test', expected_effect='fix', validation='test')
                (workspace / '.rsi-proposal.json').write_text(json.dumps(dict(analysis='test', changes=[change])))
        def restart():
            return Fixture(self.engine.root, self.engine.command, trials=1, candidates=2, elite_count=2)
        self.engine = restart()
        row = self.run_rounds(1)[0]
        self.assertEqual(row['selected_attempt'], 2)
        self.assertEqual(row['confirmation'], [1, 1])
        self.assertEqual(len(row['attempts'][2]['parents']), 2)
        self.assertEqual(len(self.engine.state()['elites']), 1)
        self.engine = restart()
        second = self.run_rounds(1)[0]
        self.assertEqual(second['attempts'][1]['branch_parent'], row['elite_ids'][1])
        self.assertFalse(second['accepted'])

        # A promising combination can still lose on confirmation. Keep the
        # strongest qualified single edit and do not retain the failed merge.
        class Regressing(Fixture):
            def score(self, root, seed, heldout=False):
                result = super().score(root, seed, heldout)
                if result['score'] == 1 and seed % 4 >= 2:
                    for item in result['traces']:
                        item['ok'] = False
                    result['score'] = 0
                return result
        self.engine = Regressing(Path(self.temp.name) / 'rejected', self.engine.command,
                                 trials=1, candidates=2, elite_count=2)
        rejected = self.run_rounds(1)[0]
        merge = rejected['attempts'][2]
        self.assertEqual(merge['gains']['initial'], ['task'])
        self.assertEqual(merge['gains']['shared'], [])
        self.assertNotIn(merge['source_id'], rejected['elite_ids'])
        self.assertEqual(rejected['selected_attempt'], 0)

    def test_three_way_merge_rejects_conflict_and_preserves_separate_hunks(self):
        from kernel.portfolio import combine
        base, left, right = [Path(self.temp.name) / n for n in ('base', 'left', 'right')]
        for p in (base, left, right):
            p.mkdir()
        for p, first, last in [(base, 'a', 'b'), (left, 'A', 'b'), (right, 'a', 'B')]:
            (p/'x').write_text(first + chr(10) + 'middle' + chr(10) + last + chr(10))
        self.assertEqual(combine(base, left, right)['x'].splitlines(), [b'A', b'middle', b'B'])
        (right/'x').write_text('conflict')
        with self.assertRaises(ValueError):
            combine(base, left, right)

    def test_focus_schedule_weights_confirmed_local_results_and_explores(self):
        from kernel.search import focus_schedule
        trials = dict(candidate=[[1, 1]], baseline=[[0, 1]],
                      confirmation=[[1, 1]], baseline_confirmation=[[0, 1]])
        sample = dict(type='round', focus_context='ctx', problems=['sql'], focus='workflow',
                      accepted=True, gains={'shared': ['task']}, stage='activated',
                      coding_tokens=50, trials=trials, attempt=0)
        rows = [sample, dict(sample, focus='repair', coding_tokens=500),
                dict(sample, focus='strategy', stage='coding'), dict(sample, focus='merge'),
                dict(sample, focus='repair', problems=['other']), dict(sample, focus_context='unrelated'),
                dict(sample, focus='simplify', type='validation')]
        decision = focus_schedule(rows, {'sql'}, 'ctx', 1)
        self.assertEqual(decision['order'][0], 'workflow')
        self.assertEqual(decision['median_coding_tokens'], 275)
        self.assertEqual(sum(s['samples'] for s in decision['stats'].values()), 2)
        self.assertEqual(len(set(decision['order'])), 5)
        self.assertNotIn(focus_schedule(rows, {'sql'}, 'ctx', 4)['order'][0], ['workflow', 'repair'])
        self.assertIsNone(focus_schedule(rows+[dict(sample, coding_tokens=None)], {'sql'}, 'ctx', 1)
                          ['median_coding_tokens'])

    def test_dynamic_direction_changes_real_single_candidate_prompt(self):
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, adaptive_focus=True)
        with self.assertRaises(ValueError):
            Engine(self.engine.root, fixed_policy=True, adaptive_focus=True)
        first = self.run_rounds(1)[0]
        self.assertEqual(first['focus'], 'repair')
        from kernel.search import focus_schedule
        replay = focus_schedule(self.engine.recent_history(), first['problems'], first['focus_context'], 1)
        self.assertGreater(replay['stats']['repair']['value'], .2)
        # Use the same context as the next repair failure, without leaking validation results.
        self.engine.event(type='round', round=0, accepted=False, stage='proposal_validation',
                          focus='repair', problems=['repair_failure'], focus_context=first['focus_context'],
                          planner_version=first['active'], baseline=[1, 0])
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, adaptive_focus=True)
        result = self.run_rounds(1)[0]
        self.assertEqual(result['focus'], 'workflow')
        self.assertIn('Improve how inputs', (Path(result['audit']) / 'proposal.txt').read_text())
        self.assertTrue(result['accepted'])

    def test_curriculum_requires_consecutive_mastery_and_caps_levels(self):
        from kernel.curriculum import advance
        stages = ('advanced', 'compound')
        progress = {}
        for i, scores in enumerate([[1], [1, .94], [1], [.95], [1], [1], [1], [1]]):
            progress = advance(progress, i, 'v', 'v', scores, stages)
            self.assertEqual(progress['level'], [0, 0, 0, 1, 1, 2, 2, 2][i])
        self.assertEqual(advance({}, 0, 'v', 'other', [1], stages)['streak'], 0)
        self.assertEqual(advance(dict(streak=1, active='v', round=0), 2, 'v', 'v', [1], stages)['level'], 0)

    def test_curriculum_survives_restart_and_leaves_validation_unchanged(self):
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, auto_difficulty=True)
        rows = self.run_rounds(4)
        self.assertEqual(rows[-1]['difficulty']['next_stages'], ['advanced'])
        self.engine = Engine(self.engine.root, self.engine.command, trials=1, auto_difficulty=True)
        row = self.run_rounds(1)[0]
        evaluation = json.loads((Path(row['audit'])/'base-meta-0.tasks.json').read_text())
        self.assertEqual(evaluation['boundaries'], [12, 18])
        self.assertEqual(row['difficulty']['stages'], ['advanced'])
        current = self.engine.version(self.engine.state()['active'])
        self.assertEqual(len(self.engine.score(current, 77, heldout=True)['traces']), 12)
        from kernel.curriculum import score_trial
        self.assertEqual(score_trial(self.engine, current, 77, ('advanced', 'compound'))['boundaries'], [12, 18, 24])

    def test_curriculum_datadesk_profiles_and_old_success_guard(self):
        from kernel.curriculum import ladder, score_trial
        class Offline(Engine):
            def datadesk_session(self, root, question, data_dir):
                return dict(stop_reason='answer', answer='invalid', history=[])
        for size, count in [('compact', 14), ('full', 24), ('hard', 14), ('messy', 9),
                            ('pagination', 10), ('pagination_extended', 8)]:
            engine = Offline(self.engine.root.parent / size, benchmark='datadesk', datadesk_size=size,
                             task_command=['unused'])
            data = score_trial(engine, None, 91, ladder('datadesk', size))
            self.assertEqual(len(data['traces']), count)
        self.engine.stages = ('advanced',)
        for label, hits in [('base', [True, False, False]), ('new', [False, True, True])]:
            data = stamp(dict(seed=1, stages=['advanced'], boundaries=[1, 3], score=sum(hits)/3,
                              traces=[dict(task={'id': i}, ok=ok) for i, ok in enumerate(hits)]))
            (self.engine.root / f'{label}-0.tasks.json').write_text(json.dumps(data))
        self.assertFalse(self.engine.accept_trials([[2/3, 1]], [[1/3, 1]], self.engine.root, 'new', 'base'))

    def test_compound_answers_reproducible_with_strict_threshold(self):
        from kernel.curriculum import compound_tasks
        cases = compound_tasks(123)
        self.assertEqual(cases, compound_tasks(123))
        self.assertNotEqual(cases, compound_tasks(124))
        self.assertEqual(len(cases), 6)
        for task, expected in cases:
            data = json.loads(task['observation'])
            rows = [r for r in data['rows'] if r['value'] > data['threshold']]
            values = sorted(r['value'] for r in rows)
            if task['operation'] == 'median_above':
                middle = (values[(len(values)-1)//2] + values[len(values)//2])/2
                self.assertEqual(expected, middle)
            else:
                self.assertEqual(expected, max(sum(r['weight']*r['value'] for r in rows
                                                   if r['group'] == g) for g in 'abc'))

    def test_different_gains_cannot_publish(self):
        from unittest.mock import patch
        from kernel.search import gain_reasons
        base = [[.5, 1]] * 2
        initial = gain_reasons([[.75, 1]] * 2, base, .01, candidate_costs=[130]*2, baseline_costs=[100]*2)
        repeat = gain_reasons(base, base, .01, candidate_costs=[80]*2, baseline_costs=[100]*2)
        with patch.object(self.engine, 'trial_reasons', side_effect=[initial, repeat]):
            record = self.run_rounds(1)[0]
        self.assertFalse(record['accepted'])
        self.assertEqual(record['gains'], {'initial': ['task'], 'confirmation': ['cost'], 'shared': []})
        self.assertEqual(record['parent'], self.engine.state()['active'])

    def test_confirmation_fixtures_are_separate_and_reproducible(self):
        from kernel.evaluation import confirmation_case, heldout_repair_cases, repair_case
        reserved = {case['name'] for case in heldout_repair_cases()}
        reserved.update(repair_case('advanced', i)['name'] for i in range(3))
        from itertools import accumulate
        functions = {'running_totals': lambda v: list(accumulate(v)),
                     'stable_labels': lambda v: list(dict.fromkeys(s.strip().lower() for s in v if s.strip()))}
        for seed in range(4):
            case = confirmation_case('advanced', seed)
            self.assertNotIn(case['name'], reserved)
            self.assertEqual(case, confirmation_case('advanced', seed))
            self.assertNotEqual(case['expression'], confirmation_case('advanced', seed+2)['expression'])
            self.assertEqual(eval(case['expression'], functions), case['expected'])

    def test_restart_continues_accepted_generation(self):
        first = self.run_rounds(1)[0]
        replacement = Engine(self.engine.root, self.engine.command, timeout=30)
        with contextlib.redirect_stdout(io.StringIO()):
            second = replacement.run(1)[0]
        self.assertEqual(second["parent"], first["active"])
        self.assertEqual(second["round"], 1)
        self.assertTrue(second["accepted"])

    def test_rollback_when_active_version_corrupted(self):
        first, second = self.run_rounds(2)
        root = self.engine.version(second["active"])
        (root / "evolution/policy.py").write_text("raise RuntimeError('broken')\n")
        value = self.engine.solve({"operation": "count", "observation": '{"values":[1,2]}'})
        self.assertEqual(value, 2)
        self.assertEqual(self.engine.state()["active"], first["active"])
        self.assertEqual(self.engine.recent_history()[-1]["type"], "rollback")

    def test_scope_and_symlink_rejection(self):
        self.engine.initialize()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "agent").mkdir()
            (root / "evolution").mkdir()
            (root / "agent/solver.py").write_text("x=1")
            (root / "evolution/policy.py").write_text("x=1")
            (root / "kernel.py").write_text("x=1")
            with self.assertRaisesRegex(ValueError, "outside mutable scope"):
                self.engine.validate_tree(root)
            (root / "kernel.py").unlink()
            (root / "agent/link.py").symlink_to(SOURCE / "agent/solver.py")
            with self.assertRaisesRegex(ValueError, "symlinks"):
                self.engine.validate_tree(root)

    def test_crash_counts_as_failure(self):
        self.engine.initialize()
        root = self.engine.version(self.engine.state()["active"])
        (root / "agent/solver.py").write_text("def solve(task):\n    raise RuntimeError('failure')\n")
        score = self.engine.score(root, 42)
        self.assertEqual(score["score"], 0)
        self.assertEqual(len(score["traces"]), 12)

    def test_no_regression_or_equal_score_acceptance(self):
        self.assertFalse(Engine.better([1, 0], [0.5, 1]))
        self.assertFalse(Engine.better([1, 1], [1, 1]))
        self.assertTrue(Engine.better([1, 1], [1, 0]))

    def test_stop_resume_and_single_writer(self):
        self.engine.initialize()
        with self.engine.lock():
            with self.assertRaisesRegex(RuntimeError, "another rsi"):
                with self.engine.lock():
                    pass
            result = subprocess.run(
                [sys.executable, "-m", "kernel", "--state", str(self.engine.root), "stop"],
                cwd=SOURCE, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((self.engine.root / "STOP").exists())
        (self.engine.root / "STOP").touch()
        self.assertEqual(self.run_rounds(2), [])
        (self.engine.root / "STOP").unlink()
        self.assertTrue(self.run_rounds(1)[0]["accepted"])

    def test_timeout_retains_stable_version(self):
        state = self.engine.initialize()
        self.engine.command = [sys.executable, "-c", "import time; time.sleep(10)"]
        self.engine.timeout = 0.1
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_rounds(1)
        self.assertEqual(self.engine.state(), state)

    def test_reject_broken_candidate_and_preserve_parent(self):
        state = self.engine.initialize()
        self.engine.command = [sys.executable, "-c",
                               "from pathlib import Path; "
                               "p=Path('agent/solver.py'); "
                               "p.write_text('invalid syntax !') if p.exists() else None"]
        record = self.run_rounds(1)[0]
        self.assertFalse(record["accepted"])
        self.assertEqual(self.engine.state()["active"], state["active"])

    def test_coder_failure_does_not_advance_generation(self):
        state = self.engine.initialize()
        self.engine.command = [sys.executable, "-c", "raise SystemExit(7)"]
        with self.assertRaisesRegex(RuntimeError, "coding command failed"):
            self.run_rounds(1)
        self.assertEqual(self.engine.state(), state)

    def test_runtime_source_mutation_is_rejected(self):
        self.engine.initialize()
        root = self.engine.version(self.engine.state()["active"])
        (root / "evolution/policy.py").write_text(
            "from pathlib import Path\n"
            "def build_prompt(evidence, goal):\n"
            "    Path(__file__).write_text('# changed at runtime')\n"
            "    return 'hello'\n")
        with self.assertRaisesRegex(RuntimeError, "modified its source"):
            self.engine.call(root, "plan", evidence={}, goal="test")

    def test_heldout_does_not_enter_history_or_change_active(self):
        self.run_rounds(1)
        state = self.engine.state()
        history = (self.engine.root / "history.jsonl").read_bytes()
        result = subprocess.run(
            [sys.executable, "-m", "kernel", "--state", str(self.engine.root), "heldout"],
            cwd=SOURCE, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["evaluation"]["score"], 1.0)
        self.assertEqual(self.engine.state(), state)
        self.assertEqual((self.engine.root / "history.jsonl").read_bytes(), history)


if __name__ == "__main__":
    unittest.main()
