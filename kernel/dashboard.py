"""Self-contained, script-free HTML for the read-only report command."""

from html import escape


def text(value):
    return escape(str(value)) if value is not None else '—'


def percent(value):
    return f'{value:.1%}' if value is not None else '—'


def bars(counts):
    peak = max(counts.values(), default=1)
    return ''.join(f'<p>{text(label)} · {count}<span class="track"><i style="width:{100*count/peak:.3f}%"></i></span></p>'
                   for label, count in sorted(counts.items(), key=lambda p: -p[1])) or '<p>暂无记录</p>'


def chart(rounds):
    parts = ['<svg viewBox="0 0 820 210" role="img" aria-label="每轮初评基线分数">']
    for y in (0, 50, 100):
        h = 175 - y * 1.5
        parts.append(f'<text x="0" y="{h+4}">{y}%</text><path d="M48 {h} H790" stroke="#dbe5e1"/>')
    for dim, color in enumerate(('#097969', '#a64d20')):
        points = []
        for j, row in enumerate(rounds):
            if not row.get('baseline'):
                continue
            x = 48 + 742 * j / max(1, len(rounds)-1)
            value = float(row['baseline'][dim])
            y = 175 - 150 * value
            points.append(f'{x},{y}')
            label = text(row['round'])
            parts.append(f'<circle cx="{x}" cy="{y}" r="4" fill="{color}">'
                         f'<title>轮次 {label} · {percent(value)}</title></circle>')
            if dim == 0 and (j % max(1, (len(rounds)+9)//10) == 0):
                parts.append(f'<text x="{x}" y="200" text-anchor="middle">{label}</text>')
        if points:
            parts.append(f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" stroke-width="2"/>')
    return ''.join(parts) + '</svg>'


def render(summary):
    metrics, rounds = summary['metrics'], summary['rounds']
    mode = '固定策略' if summary['runtime']['fixed_policy'] else '可变策略'
    cards = [('已激活 / 候选', f"{summary['accepted_rounds']} / {metrics['attempts']}"),
             ('候选接受率', percent(metrics['acceptance_rate'])),
             ('进化轮 token', text(metrics['round_tokens'])),
             ('独立验证增益', percent(metrics['validated_task_gain']))]
    stats = ''.join(f'<div>{k}<strong>{v}</strong></div>' for k, v in cards)
    rows = []
    for row in rounds:
        before = text((row.get('parent') or '')[:10])
        after = text((row.get('active') or '')[:10]) if row['accepted'] else '保留原版'
        reason = '、'.join(row['gains'].get('shared', [])) or row['reason'] or row['stage']
        scores = ' / '.join(percent(n) for n in row['candidate']) if row['candidate'] else '—'
        files = text('、'.join(row['changed'])) or '无文件变更'
        rows.append(f"""<tr><td>{text(row['round'])}</td><td><code>{before} → {after}</code></td>
<td>{scores}</td><td>{text(row['costs'].get('total_tokens'))}</td>
<td><details><summary>{'已激活' if row['accepted'] else '未激活'}</summary>
<p>{text(reason)}</p>{files}</details></td></tr>""")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RSI 进化报告</title><style>
body{{margin:auto;max-width:1050px;padding:4vw;background:#f7f8f4;color:#173d38;font:15px/1.6 system-ui}}
header{{border-top:5px solid #097969;padding-top:18px}}h1{{font-size:34px;margin:6px 0}}
section,article{{display:grid;gap:20px;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));margin:22px 0}}
section div,main,article div{{padding:20px;background:white;border:1px solid #dbe5e1;border-radius:10px}}
strong{{display:block;font-size:26px}}h2{{font-size:18px;margin:0 0 12px}}svg{{width:100%;fill:#44615c}}
.track,i{{display:block;height:6px;background:#e4ece8}}i{{background:#097969}}main{{overflow:auto}}
table{{width:100%;text-align:left;border-collapse:collapse;min-width:700px}}th,td{{padding:12px;border-bottom:1px solid #dbe5e1}}
summary{{cursor:pointer;color:#097969}}p,td{{overflow-wrap:anywhere}}details{{max-width:240px}}
</style><header>RSI　/　{text(summary['runtime']['benchmark'])}　/　{mode}
<h1>进化实验报告</h1>当前版本 <code>{text(summary['active'][:12])}</code></header>
<section>{stats}</section><main><h2>每轮初评基线</h2>
<b style="color:#097969">● 任务能力</b>　<b style="color:#a64d20">● 修复能力</b>
{chart(rounds)}各轮使用不同输入。趋势仅供诊断，独立验证增益来自 validate。</main>
<article><div><h2>基线诊断次数</h2>{bars(summary['baseline_diagnostic_counts'])}</div>
<div><h2>未激活轮次的原因</h2>{bars(summary['rejected_reasons'])}</div></article>
<main><h2>版本沿革</h2><table><thead><tr><th>轮次</th><th>父版本 → 结果</th>
<th>候选任务 / 修复</th><th>轮次 token</th><th>展开查看依据</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></main>
<p>横线表示缺少可用数据。离线演示使用预设补丁，不能证明自主改进。</p></html>"""
