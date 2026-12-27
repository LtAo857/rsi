"""Read-only experiment reporting, state aggregation, and cross-state comparison."""

from collections import Counter
from .evidence import fingerprint, task_id
import json
from pathlib import Path


def write_markdown_report(root, state, history):
    lines = ["# RSI 运行报告", "", f"当前版本：`{state['active']}`",
             f"已完成轮数：{state['round']}", "",
             "| 轮次 | 使用的策略版本 | 基线（任务/修复） | 候选 | 接受 |",
             "|---|---|---|---|---|"]
    for record in history:
        if record.get("type") == "round":
            lines.append(f"| {record['round']} | {record['planner_version'][:12]} | "
                         f"{record['baseline']} | {record.get('candidate', '未通过')} | "
                         f"{record['accepted']} |")
    lines += ["", "完整历史见 history.jsonl；每轮的证据、源码、diff 与日志见 rounds/。",
              "离线 demo 使用预设补丁，分数仅验证生命周期，不证明模型自主改进能力。"]
    (Path(root) / "REPORT.md").write_text("\n".join(lines) + "\n")


def _load_json(path):
    if not path.is_file():
        return None
    return json.loads(path.read_text())


def summarize_state(state_dir):
    """Read-only summary of an RSI state directory without creating or modifying files."""
    root = Path(state_dir).resolve()
    if (root / 'pending.json').exists():
        raise ValueError('pending transition: run status to recover before reporting')
    state = _load_json(root / "state.json")
    if state is None:
        raise ValueError(f"state.json not found in {root}")
    runtime = _load_json(root / "runtime.json") or {
        "benchmark": "basic",
        "datadesk_size": "compact",
        "host_sandbox": "none",
        "task_command": None,
    }
    usage = _load_json(root / "usage.json") or {
        "calls": 0, "tokens": 0, "cost_usd": 0.0,
        "unknown_tokens": 0, "unknown_cost": 0,
    }
    history_path = root / "history.jsonl"
    history = [json.loads(line) for line in history_path.read_text().splitlines() if line.strip()] if history_path.is_file() else []
    rounds = []
    rejected_reasons = Counter()
    diagnostic_counts = Counter()
    attempts = 0
    evaluated = regressions = 0
    for row in history:
        if row.get("type") != "round":
            continue
        candidates = row.get('attempts') or [row]
        attempts += len(candidates)
        for attempt in candidates:
            trials = attempt.get('trials', {})
            baseline = trials.get('baseline', row.get('trials', {}).get('baseline', []))
            scores = trials.get('candidate', [])
            if scores and len(scores) == len(baseline):
                evaluated += 1
                regressions += int(any(min(c[0]-b[0], c[1]-b[1]) < 0 for c, b in zip(scores, baseline)))
        rounds.append({
            "attempt_count": len(candidates),
            "coded_attempt_count": sum(a.get("focus") != "merge" for a in candidates),
            "difficulty": row.get("difficulty"),
            "focus": row.get('focus'), "focus_schedule": row.get('focus_schedule'),
            "parent": row.get('parent'), "active": row.get('active'),
            "costs": row.get('costs', {}), "gains": row.get('gains', {}),
            "round": row.get("round"),
            "planner_version": row.get("planner_version"),
            "baseline": row.get("baseline"),
            "candidate": row.get("candidate"),
            "confirmation": row.get("confirmation"),
            "accepted": bool(row.get("accepted")),
            "stage": row.get("stage"),
            "reason": row.get("reason"),
            "changed": row.get("changed", []),
        })
        if not row.get("accepted") and row.get("reason"):
            rejected_reasons[row["reason"]] += 1
        audit = Path(row["audit"]) if row.get("audit") else None
        if audit and audit.is_dir():
            for tasks_file in sorted(audit.glob("base-meta-*.tasks.json")):
                payload = _load_json(tasks_file)
                if isinstance(payload, dict) and isinstance(payload.get("diagnostic_summary"), dict):
                    diagnostic_counts.update(payload["diagnostic_summary"].get("counts", {}))
    evaluation = _load_json(root / "evaluation.json")
    eval_summary = None
    if isinstance(evaluation, dict) and isinstance(evaluation.get("evaluation"), dict):
        inner = evaluation["evaluation"]
        try:
            inputs = task_id(inner)
        except (KeyError, TypeError):
            inputs = None
        eval_summary = {
            "task_id": inputs if inputs == inner.get('task_id') else None,
            "grader_id": inner.get('grader_id'),
            "task_model_id": evaluation.get('task_model_id'),
            "active": evaluation.get("active"),
            "score": inner.get("score"),
            "split": inner.get("split"),
            "seed": inner.get("seed"),
            "size": inner.get("size"),
            "tasks": len(inner.get("traces", [])),
            "diagnostic_summary": inner.get("diagnostic_summary"),
        }
    ablation = _load_json(root / "ablation.json")
    ablation_summary = None
    if isinstance(ablation, dict):
        ablation_summary = {
            "active": ablation.get("active"),
            "status": ablation.get("status"),
            "variants": [
                {
                    "name": v.get("name"),
                    "conclusion": v.get("conclusion"),
                    "observed_regressions": v.get("observed_regressions"),
                    "confirmed_task_benefit": v.get("confirmed_task_benefit"),
                    "deletion_authorized": v.get("deletion_authorized"),
                }
                for v in ablation.get("variants", []) if isinstance(v, dict)
            ],
        }
    accepted = [r for r in rounds if r['accepted']]
    totals = [r['costs'].get('total_tokens') for r in rounds]
    round_tokens = sum(totals) if totals and None not in totals else None
    validation = _load_json(root / 'validation.json')
    initial = next((r.get('active') for r in history if r.get('type') == 'initialized'), None)
    gain = None
    if (validation and initial and validation.get('baseline_version') == initial
            and validation.get('active_version') == state.get('active')):
        gain = validation['active_score'] - validation['baseline_score']
    return {
        "metrics": {
            "attempts": attempts,
            "acceptance_rate": len(accepted) / attempts if attempts else None,
            "evaluated_candidates": evaluated,
            "observed_trial_regression_rate": regressions / evaluated if evaluated else None,
            "rounds_per_activation": len(rounds) / len(accepted) if accepted else None,
            "round_tokens": round_tokens,
            "validated_task_gain": gain,
            "gain_per_million_round_tokens": gain * 1_000_000 / round_tokens if gain is not None and round_tokens else None,
        },
        "initial": initial,
        "curriculum": state.get("curriculum"),
        "origin": state.get('origin'),
        "qualified_candidates": [
            dict(round=r['round'], attempt=a['attempt'], source=a['source_id'], selected=a['accepted'],
                 rank=a.get('rank'), gains=a['gains']['shared'])
            for r in history if r.get('type') == 'round' for a in r.get('attempts', [])
            if a.get('qualified') and a.get('source_id') and a.get('gains', {}).get('shared')],
        "experiment_ids": [row.get('experiment_id') for row in history if row.get('type') == 'round'],
        "state_dir": str(root),
        "active": state.get("active"),
        "previous": state.get("previous"),
        "rounds_completed": state.get("round", 0),
        "accepted_rounds": sum(1 for r in rounds if r["accepted"]),
        "runtime": {
            "benchmark": runtime.get("benchmark", "basic"),
            "datadesk_size": runtime.get("datadesk_size", "compact"),
            "host_sandbox": runtime.get("host_sandbox", "none"),
            "has_task_command": bool(runtime.get("task_command")),
            "task_model_id": fingerprint(runtime.get('task_command')),
            "fixed_policy": runtime.get("fixed_policy", False),
        },
        "usage": usage,
        "rounds": rounds,
        "rejected_reasons": dict(sorted(rejected_reasons.items())),
        "baseline_diagnostic_counts": dict(sorted(diagnostic_counts.items())),
        "latest_evaluation": eval_summary,
        "latest_ablation": ablation_summary,
    }


def compare_states(state_a, state_b):
    """Read-only comparison of two RSI state directories."""
    left, right = summarize_state(state_a), summarize_state(state_b)
    def evaluation_key(summary):
        ev = summary.get('latest_evaluation')
        if (not ev or ev['active'] != summary['active'] or ev['score'] is None
                or ev['seed'] is None or ev['split'] is None):
            return None
        runtime = summary['runtime']
        if (not ev['tasks'] or not ev['task_id'] or not ev['grader_id']
                or ev['task_model_id'] != runtime['task_model_id']):
            return None
        return (runtime['benchmark'], runtime['datadesk_size'], runtime['host_sandbox'],
                ev['seed'], ev['split'], ev['tasks'], ev['task_id'], ev['grader_id'], ev['task_model_id'])
    key = evaluation_key(left)
    matched = key is not None and key == evaluation_key(right)
    score_delta = (right['latest_evaluation']['score'] - left['latest_evaluation']['score']
                   if matched else None)
    left_usage, right_usage = left["usage"], right["usage"]
    tokens_delta = (
        right_usage["tokens"] - left_usage["tokens"]
        if not any(u.get('unknown_tokens') or u.get('acknowledged_unknown_tokens')
                   for u in (left_usage, right_usage))
        else None
    )
    return {
        "left": left,
        "right": right,
        "comparison": {
            "same_active_version": left["active"] == right["active"],
            "same_runtime": left["runtime"] == right["runtime"],
            "rounds_delta": right["rounds_completed"] - left["rounds_completed"],
            "accepted_rounds_delta": right["accepted_rounds"] - left["accepted_rounds"],
            "matched_evaluation": matched,
            "matched_experiment": bool(matched and left['initial'] and left['initial'] == right['initial']
                                       and left['experiment_ids'] and all(left['experiment_ids'])
                                       and left['experiment_ids'] == right['experiment_ids']),
            "score_delta": score_delta,
            "calls_delta": right_usage.get("calls", 0) - left_usage.get("calls", 0),
            "tokens_delta": tokens_delta,
        },
    }
