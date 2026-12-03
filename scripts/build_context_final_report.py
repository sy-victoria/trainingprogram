"""Build the teacher-facing Word report only from a complete, audited matrix."""
import argparse
import hashlib
import json
import statistics
import subprocess
from collections import Counter
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from analyze_context_study import audit, read_csv


LABELS = {
    'full_history': '完整历史', 'sliding_window': '滑动窗口',
    'history_summary': '历史摘要', 'tool_output_pruning': '工具输出压缩',
    'history_retrieval': '历史检索', 'structured_memory': '结构化记忆',
}


def fmt(value, places=1):
    return f'{float(value):,.{places}f}'


def section(doc, title, body):
    doc.add_heading(title, 1)
    doc.add_paragraph(body)


def table(doc, headings, rows):
    result = doc.add_table(rows=1, cols=len(headings))
    result.style = 'Table Grid'
    for cell, value in zip(result.rows[0].cells, headings):
        cell.text = str(value)
    for values in rows:
        for cell, value in zip(result.add_row().cells, values):
            cell.text = str(value)
    doc.add_paragraph()


def configure(doc):
    part = doc.sections[0]
    part.top_margin = part.bottom_margin = Cm(2.1)
    part.left_margin = part.right_margin = Cm(2.3)
    for name, size in [('Normal', 10.5), ('Title', 19), ('Heading 1', 14), ('Heading 2', 11)]:
        style = doc.styles[name]
        style.font.name = '宋体'
        style._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), '宋体')
        style.font.size = Pt(size)
    doc.styles['Normal'].paragraph_format.space_after = Pt(6)
    footer = part.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), 'PAGE')
    footer._p.append(field)


def pick_trace(coverage, trials):
    state = {(r['instance_id'], r['seed'], r['policy']):r for r in coverage}
    metrics = {(r['instance_id'], r['seed'], r['policy']):r for r in trials}
    candidates = []
    for (case, seed, policy), baseline in state.items():
        if policy != 'full_history':
            continue
        for other_policy in LABELS:
            if other_policy == policy:
                continue
            other = state.get((case, seed, other_policy))
            if not other:
                continue
            left, right = metrics[(case, seed, policy)], metrics[(case, seed, other_policy)]
            candidates.append((baseline['status'] != other['status'],
                               abs(int(left['total_tokens']) - int(right['total_tokens'])),
                               case, seed, other_policy, baseline, other, left, right))
    if not candidates:
        raise ValueError('No paired trial is available for a trace')
    return sorted(candidates, reverse=True, key=lambda x:(x[0], x[1]))[0]


def operations(run_dir):
    folder = Path(run_dir)/'workspace'/'control'/'operations'
    output = []
    for path in sorted(folder.glob('langgraph-*.json')):
        entry = json.loads(path.read_text(encoding='utf-8'))
        try:
            result = json.loads(entry.get('result', '{}'))
        except (TypeError, ValueError):
            result = {'output': str(entry.get('result', ''))}
        value = result.get('output', result.get('message', result.get('error', '')))
        output.append((entry['name'], str(value).replace('\n', ' ')[:160]))
    return output


def trace_text(selected):
    divergent, _, case, seed, policy, baseline, other, left, right = selected
    a, b = operations(left['run_dir']), operations(right['run_dir'])
    first = next((i for i in range(min(len(a), len(b))) if a[i] != b[i]),
                 min(len(a), len(b)))
    if first < min(len(a), len(b)):
        action = (f'第 {first + 1} 次工具观察出现差异：完整历史调用 {a[first][0]}，'
                  f'返回“{a[first][1]}”；{LABELS[policy]}调用 {b[first][0]}，'
                  f'返回“{b[first][1]}”。')
    elif len(a) != len(b):
        action = (f'前 {first} 次工具名称相同，之后两组调用数分别为 {len(a)} 和 {len(b)}；'
                  '逐步工具返回与原始模型请求保存在各自运行目录。')
    else:
        action = ('两组工具名称序列相同；具体参数、工具返回和每步模型请求见各自运行目录。')
    return (f'选取同题同种子 {case}、种子 {seed}：完整历史独立判题为 {baseline["status"]}，'
            f'{LABELS[policy]}为 {other["status"]}。{action}'
            f'两组分别消耗 {int(left["total_tokens"]):,} 和 {int(right["total_tokens"]):,} Token，'
            f'模型调用 {left["model_calls"]} 和 {right["model_calls"]} 次。'
            + ('该轨迹呈现结果分叉，但不能单凭这一题断言策略差异的普遍因果。'
               if divergent else '这题没有拉开完成结果，展示的是过程与资源差异。'))


def build(manifest_path, summary_dir, analysis_dir, judge_audit_path, output,
          infra_attempts=None):
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    coverage = read_csv(summary_dir/'coverage.csv')
    trials = read_csv(summary_dir/'trials.csv')
    gate = audit(coverage, trials)
    if not gate['complete']:
        raise ValueError('Formal report requires a complete matrix')
    expected = len(manifest['cases']) * len({r['seed'] for r in coverage}) * len(LABELS)
    if gate['planned'] != expected or len(trials) != expected:
        raise ValueError('Observed result count differs from frozen manifest')
    sources = {'coverage_sha256':hashlib.sha256((summary_dir/'coverage.csv').read_bytes()).hexdigest(),
               'trials_sha256':hashlib.sha256((summary_dir/'trials.csv').read_bytes()).hexdigest()}
    for audit_path in (analysis_dir/'audit.json', judge_audit_path):
        proof = json.loads(audit_path.read_text(encoding='utf-8'))
        if (not proof.get('complete') or proof.get('planned') != expected
                or any(proof.get(key) != value for key,value in sources.items())):
            raise ValueError(f'Analysis or judge audit is stale/incomplete: {audit_path}')
    judge_proof = json.loads(judge_audit_path.read_text(encoding='utf-8'))
    if judge_proof.get('verified_judgments') != expected:
        raise ValueError('Not all independent judgments were audited')
    summary = read_csv(summary_dir/'strategy-summary.csv')
    paired = read_csv(analysis_dir/'paired-strata.csv')
    seeds = read_csv(analysis_dir/'seed-summary.csv')
    if not paired or not seeds:
        raise ValueError('Missing paired or random-seed analysis')
    overall = sorted((r for r in summary if r['benchmark'] == 'all'),
                     key=lambda r:list(LABELS).index(r['policy']))
    comparisons = sorted((r for r in paired if r['benchmark'] == 'all'),
                         key=lambda r:list(LABELS).index(r['policy']))
    if len(overall) != 6 or len(comparisons) != 5:
        raise ValueError('All six policies and five baseline comparisons are required')
    doc = Document()
    configure(doc)
    doc.add_heading('上下文管理对 Coding Agent 真实修复任务的影响', 0)
    doc.add_paragraph('课程实验报告｜正式矩阵：六种策略、两个真实基准、短中长任务、三个随机种子')
    doc.add_paragraph('数据口径：每次运行仅生成一个补丁；完成率来自独立隔离判题。')

    section(doc, '1 研究目的',
            'Coding Agent 在读取代码、搜索文件和运行测试时不断积累对话与工具输出。'
            '完整保留可减少遗漏，却增加模型输入成本；压缩、检索和记忆可节省上下文，却可能丢失修复所需线索。'
            '本实验在同一个 Agent 上仅改变模型可见历史，检验任务完成率、Token、模型调用与工具调用怎样变化。')
    counts = Counter((r['benchmark'], r['difficulty']) for r in manifest['cases'])
    section(doc, '2 任务与实验设置',
            f'冻结清单包含 {len(manifest["cases"])} 道真实仓库修复题：'
            f'SWE-bench Verified 40 道，BugsInPy 20 道；按事先确定的短、中、长难度分层。'
            f'每题使用六种策略与三个随机种子，共 {expected:,} 次运行。'
            '模型固定为 Qwen3.5-9B Q4_K_M；生成参数为温度 0.2、top-p 0.95、'
            '上下文 16,384 Token、每次最多 2,048 输出 Token。每组最多 30 次 Agent 决策、'
            '60 次模型调用、累计 300,000 Token 和 1,800 秒活动时间。'
            '原始历史、模型请求、工具输出、账本、补丁和判题文件逐次保存。')
    table(doc, ['基准', '短题', '中题', '长题', '合计'],
          [[name, counts[(name,'short')], counts[(name,'medium')], counts[(name,'long')],
            sum(counts[(name,d)] for d in ('short','medium','long'))]
           for name in ('swebench_verified','bugsinpy')])
    doc.add_paragraph('六策略分别是完整历史、最近四组交互的滑动窗口、旧历史模型摘要、'
                      '旧工具输出裁剪、按词项检索旧交互，以及旧工具调用的结构化收据。'
                      '摘要所需的额外模型调用与 Token 也计入成本。'
                      'BugsInPy 使用预先验证红绿状态的回归测试；SWE-bench 使用官方隔离判题，'
                      'Agent 不接触隐藏测试和参考补丁。')

    section(doc, '3 实际运行结果',
            f'完整性门禁核验 {gate["planned"]:,} 个预定组合均有独立判题，'
            f'无缺失、未判题或基础设施失败。各策略分母均为 {expected//6}，'
            '未把 Agent 自述“完成”或本地工具返回码当成判题成绩。')
    table(doc, ['策略', '通过/有效', '完成率', '平均 Token', '平均模型调用', '平均工具调用'],
          [[LABELS[r['policy']], f"{r['resolved']}/{r['valid_judgements']}",
            f"{100*float(r['resolve_rate']):.1f}%", fmt(r['mean_tokens'],0),
            fmt(r['mean_calls']), fmt(r['mean_tool_calls'])] for r in overall])
    doc.add_heading('同题同种子的配对比较', 2)
    doc.add_paragraph('下表以完整历史为基线。区间按题目而非按单次运行聚类，固定随机种子重复抽取题目；'
                      '同一题的三个种子不能当作三道独立题。百分点差值为对照策略减去完整历史。')
    table(doc, ['对照策略', '配对次数', '完成率差/95%区间（百分点）', '平均 Token 差/95%区间'],
          [[LABELS[r['policy']], r['paired_runs'],
            f"{fmt(r['resolved_delta_pp'])} [{fmt(r['resolved_delta_ci_low_pp'])}, {fmt(r['resolved_delta_ci_high_pp'])}]",
            f"{fmt(r['token_delta'],0)} [{fmt(r['token_delta_ci_low'],0)}, {fmt(r['token_delta_ci_high'],0)}]"]
           for r in comparisons])
    doc.add_heading('基准与难度分层', 2)
    table(doc, ['基准', '难度', '策略', '通过/有效', '平均 Token'],
          [[r['benchmark'],r['difficulty'],LABELS[r['policy']],
            f"{r['resolved']}/{r['valid_judgements']}",fmt(r['mean_tokens'],0)]
           for r in summary if r['benchmark'] != 'all'])
    doc.add_paragraph('三个随机种子的单独完成率和资源统计见随报告交付的 seed-summary.csv；'
                      '上述总表不从三个种子里择优。')
    doc.add_heading('逐随机种子结果', 2)
    table(doc, ['种子', '策略', '通过/预定', '平均 Token', '平均模型调用'],
          [[r['seed'], LABELS[r['policy']], f"{r['resolved']}/{r['planned']}",
            fmt(r['mean_tokens'],0), fmt(r['mean_model_calls'])]
           for r in seeds if r['benchmark'] == 'all'])

    section(doc, '4 一段实际运行记录', trace_text(pick_trace(coverage,trials)))
    cheapest = min(overall, key=lambda x:float(x['mean_tokens']))
    strongest = max(overall, key=lambda x:float(x['resolve_rate']))
    section(doc, '5 我们发现了什么',
            f'在本次固定模型和题集上，平均 Token 最低的是 {LABELS[cheapest["policy"]]} '
            f'（{fmt(cheapest["mean_tokens"],0)}），完成率最高的是 {LABELS[strongest["policy"]]} '
            f'（{100*float(strongest["resolve_rate"]):.1f}%）。'
            '是否存在稳定的质量与成本权衡，应结合上一节的配对区间、短中长分层和三个种子的波动判断；'
            '单一轨迹只能说明具体失败或成功过程。')

    section(doc, '6 其他主流 Harness 如何管理上下文',
            '以下对比仅依据公开文档与源码，不能把本实验的六个局部策略等同于产品完整实现或产品排名。')
    table(doc, ['Harness', '公开机制', '优势与代价'], [
        ['DeepSeek Harness', '按 Token 压力摘要旧历史、裁剪工具结果，提供手动压缩。',
         '机制可替换；摘要和裁剪可能损失证据。'],
        ['Codex', '阈值触发服务端 compact，使用精简条目继续会话。',
         '自动维护长会话；部分精简内容不透明，难逐字审计。'],
        ['Claude Code', '接近窗口上限时自动摘要，可手动指定压缩重点；规则与技能按需加载。',
         '长期规则与任务历史分层；摘要仍可能遗漏早期细节。'],
        ['Hermes Agent', '阈值摘要、尾部保留、工具结果清理和 micro-compaction。',
         '组合层次丰富；Token 估算与多机制归因更复杂。'],
    ])
    doc.add_paragraph('公开来源：DeepSeek Harness compaction 包 '
                      'https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/compaction/README.md；'
                      'Codex Agent Loop https://openai.com/index/unrolling-the-codex-agent-loop/；'
                      'Claude Code https://code.claude.com/docs/en/how-claude-code-works；'
                      'Hermes https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/context-compression-and-caching.md。')
    section(doc, '7 局限与复现',
            '实验只覆盖固定的本地 LangGraph Agent、Qwen3.5-9B Q4_K_M、所选真实修复题和预设预算；'
            '未涵盖视觉模态，也不代表其他模型或完整商业 Harness 的表现。共享 GPU 可能影响耗时，'
            '因此以 Token、调用次数和独立判题为主要比较量。BugsInPy 使用公开回归测试，'
            '其覆盖范围小于 SWE-bench 官方测试。')
    if infra_attempts is not None:
        if not Path(infra_attempts).is_dir():
            raise ValueError(f'Infrastructure attempt directory missing: {infra_attempts}')
        retries = [json.loads(path.read_text(encoding='utf-8'))
                   for path in sorted(Path(infra_attempts).glob('**/retry-audit.json'))]
        retry_calls = sum(int(item.get('model_calls_reserved', 0)) for item in retries)
        retry_tokens = sum(int(item.get('tokens_reserved', 0)) for item in retries)
        doc.add_paragraph(f'基础设施重试共 {len(retries)} 次；归档尝试预留模型调用 '
                          f'{retry_calls:,} 次、Token {retry_tokens:,}。这些资源消耗单独披露，'
                          '不计入各策略的正式均值。已发出生成请求后超时的尝试保留原始账本；'
                          '只从冻结输入重跑完整试次，不从不确定模型步骤继续。')
        if retries:
            table(doc,['归档试次','原因','重试范围'],
                  [[item['original_relative_path'],item['reason'],item['retry_scope']]
                   for item in retries])
    commit = subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip()
    doc.add_paragraph(f'复现锁定：源码提交 {commit}；题目清单 SHA-256 '
                      f'{hashlib.sha256(manifest_bytes).hexdigest()}；模型 GGUF SHA-256 '
                      'f98cb7d46bc71178ba42e3ff6e95c5d037cc4ed707456829eee0216175def7e8。'
                      '原始轨迹、逐次账本、隔离判题、覆盖率与配对统计随结果包提供；'
                      '执行说明见 docs/context_study_runbook.md。')
    output.parent.mkdir(parents=True,exist_ok=True)
    doc.save(output)
    return gate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--summary',type=Path,required=True)
    parser.add_argument('--analysis',type=Path,required=True)
    parser.add_argument('--judge-audit',type=Path,required=True)
    parser.add_argument('--infra-attempts',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.manifest,args.summary,args.analysis,args.judge_audit,args.output,
                           args.infra_attempts),
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
