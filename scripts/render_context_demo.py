"""Render a screen-recording walkthrough from two real, judged Agent runs."""
import argparse
import hashlib
import json
from pathlib import Path

from analyze_context_study import read_csv


LABELS = {
    'full_history': '完整历史', 'sliding_window': '滑动窗口',
    'history_summary': '历史摘要', 'tool_output_pruning': '工具输出压缩',
    'history_retrieval': '历史检索', 'structured_memory': '结构化记忆',
}


def choose_pair(coverage, trials, case_id=None):
    status = {(r['instance_id'],r['seed'],r['policy']):r for r in coverage
              if r['status'] in {'resolved','unresolved'}}
    metrics = {(r['instance_id'],r['seed'],r['policy']):r for r in trials}
    choices = []
    for (case,seed,policy),base in status.items():
        if policy != 'full_history' or (case_id and case != case_id):
            continue
        for other_policy in LABELS:
            if other_policy == 'full_history':
                continue
            other = status.get((case,seed,other_policy))
            if other is None:
                continue
            left = metrics[(case,seed,'full_history')]
            right = metrics[(case,seed,other_policy)]
            choices.append((base['status'] != other['status'],
                            abs(int(left['total_tokens']) - int(right['total_tokens'])),
                            case, seed, other_policy, base, other, left, right))
    if not choices:
        raise ValueError('No independently judged pair with a full-history baseline')
    return sorted(choices,key=lambda row:(-int(row[0]),-row[1],row[2],row[3],row[4]))[0]


def short(value, length=220):
    return (str(value).replace('\r',' ').replace('\n',' ').replace('`', "'")
            .replace('|', '\\|'))[:length]


def tool_rows(run_dir, limit=10):
    root = Path(run_dir)
    operations = root/'workspace'/'control'/'operations'
    rows = []
    for path in sorted(operations.glob('langgraph-*.json'))[:limit]:
        item = json.loads(path.read_text(encoding='utf-8'))
        try:
            result = json.loads(item.get('result','{}'))
        except (TypeError,ValueError):
            result = {'output':item.get('result','')}
        response = result.get('output',result.get('message',result.get('error','')))
        rows.append((item['name'],short(item.get('args',{}),120),short(response)))
    return rows


def judge_proof(run, case, benchmark):
    root = Path(run)
    result = json.loads((root/'judge-result.json').read_text(encoding='utf-8'))
    if case not in (result.get('resolved_ids',[]) + result.get('unresolved_ids',[])
                    + result.get('empty_patch_ids',[])):
        raise ValueError(f'Independent judge omitted case {case}: {root}')
    if benchmark == 'bugsinpy':
        if result.get('judge_exit') == 0:
            log = (root/'judge-console.log').read_text(encoding='utf-8',errors='replace')
            test_line = next((line.strip() for line in reversed(log.splitlines())
                              if 'passed' in line or 'failed' in line),'')
            return f'隔离容器回归测试退出码 0；{short(test_line,100)}'
        reason = result.get('reason') or f"退出码 {result.get('judge_exit')}"
        return f'隔离判题：{short(reason,100)}'
    if case in result.get('empty_patch_ids',[]):
        return '官方判题：空补丁，未运行测试；计为未解决'
    case_root = root.parents[2]
    reports = list((case_root/'judge'/root.name/'logs'/'evaluation').glob('**/report.json'))
    if len(reports) != 1:
        raise ValueError(f'Expected one official SWE-bench report for {root}')
    detail = json.loads(reports[0].read_text(encoding='utf-8'))[case]
    failed_to_pass = detail['tests_status']['FAIL_TO_PASS']
    return (f'官方判题：补丁应用={detail["patch_successfully_applied"]}，'
            f'目标失败测试通过 {len(failed_to_pass["success"])} 项，'
            f'仍失败 {len(failed_to_pass["failure"])} 项，resolved={detail["resolved"]}')


def render(manifest, summary, output, case_id=None):
    coverage = read_csv(summary/'coverage.csv')
    trials = read_csv(summary/'trials.csv')
    selected = choose_pair(coverage,trials,case_id)
    divergent,_,case,seed,policy,base,other,left,right = selected
    case_meta = next(x for x in json.loads(manifest.read_text(encoding='utf-8'))['cases']
                     if x['id'] == case)
    lines = [f'# Coding Agent 上下文管理：真实轨迹演示', '',
             f'题目：`{case}`（{case_meta["benchmark"]}，{case_meta["difficulty"]}）；随机种子 `{seed}`。',
             f'题目清单 SHA-256：`{hashlib.sha256(manifest.read_bytes()).hexdigest()}`。',
             '', '## 录屏讲解顺序', '',
             '1. 展示冻结题目清单、同一模型与两个策略的配置。',
             '2. 依次展示下面两条真实工具轨迹，指出工具反馈和后续决策。',
             '3. 展示独立判题文件，再核对 Token 和模型调用次数。',
             '4. 说明单题轨迹只能解释过程；总体结论以完整矩阵统计为准。',
             '', '## 同题同种子结果', '',
             '| 策略 | 判题 | Token | 模型调用 | 工具调用 | 补丁 SHA-256 |',
             '| --- | --- | ---: | ---: | ---: | --- |']
    for label,row,status in [('完整历史',left,base), (LABELS[policy],right,other)]:
        patch = Path(row['run_dir'])/'model.patch'
        digest = hashlib.sha256(patch.read_bytes()).hexdigest() if patch.exists() else '无补丁'
        lines.append(f'| {label} | {status["status"]} | {row["total_tokens"]} | '
                     f'{row["model_calls"]} | {row["tool_calls"]} | `{digest}` |')
    lines += ['',f'结果是否分叉：{"是" if divergent else "否"}。',
              '', '## 独立判题证据', '',
              f'- 完整历史：{judge_proof(left["run_dir"],case,case_meta["benchmark"])}',
              f'- {LABELS[policy]}：{judge_proof(right["run_dir"],case,case_meta["benchmark"])}',
              '', '## 工具调用与返回（每组前 10 次）', '']
    for label,row in [('完整历史',left),(LABELS[policy],right)]:
        lines += [f'### {label}', '', '| 序号 | 工具 | 参数摘要 | 返回摘要 |',
                  '| ---: | --- | --- | --- |']
        for index,(name,args,result) in enumerate(tool_rows(row['run_dir']),1):
            lines.append(f'| {index} | `{name}` | {args} | {result} |')
        lines.append('')
    lines += ['## 解释边界', '',
              '表格摘录真实工具返回并限制长度，完整内容与模型请求保存在运行目录。'
              '完成状态只取独立判题，未把 Agent 自述当成成功。'
              '该对照不证明其他任务或其他模型会得到相同结果。', '']
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text('\n'.join(lines),encoding='utf-8')
    return {'case':case,'seed':seed,'policy':policy,'outcome_diverges':divergent}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--summary',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--case-id')
    args = parser.parse_args()
    print(json.dumps(render(args.manifest,args.summary,args.output,args.case_id),ensure_ascii=False))


if __name__ == '__main__':
    main()
