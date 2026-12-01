"""Generate the teacher-facing Word report from independently judged pilot runs.

Requires python-docx. The report refuses incomplete or infrastructure-failed
pilot groups and labels the larger planned matrix as unfinished.
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
sys.path.insert(0,str(ROOT/'src'))
from summarize_context_study import collect
from trainingprogram.agent_context import CONTEXT_POLICIES

POLICY_LABELS={
    'full_history':'完整历史',
    'sliding_window':'滑动窗口',
    'history_summary':'历史摘要',
    'tool_output_pruning':'工具输出压缩',
    'history_retrieval':'历史检索',
    'structured_memory':'结构化记忆',
}


def checked_rows(manifest, root, instance):
    rows=collect(manifest,root)
    if (len(rows)!=6 or {r['policy'] for r in rows}!=set(CONTEXT_POLICIES)
            or {r['instance_id'] for r in rows}!={instance}
            or {r['seed'] for r in rows}!={2026}
            or any(not r['judged'] or r['infra_failure'] for r in rows)):
        raise ValueError(f'Pilot must have exactly six valid judgments for {instance}')
    return {r['policy']:r for r in rows}


def font(style,size,bold=False,color=None):
    style.font.name='微软雅黑' if bold else '宋体'
    style._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'),style.font.name)
    style.font.size=Pt(size)
    style.font.bold=bold
    if color:style.font.color.rgb=RGBColor(*color)


def shade(cell,color):
    tcpr=cell._tc.get_or_add_tcPr()
    shd=OxmlElement('w:shd');shd.set(qn('w:fill'),color);tcpr.append(shd)


def add_page_number(paragraph):
    paragraph.add_run('第 ')
    fld=OxmlElement('w:fldSimple');fld.set(qn('w:instr'),'PAGE')
    paragraph._p.append(fld)
    paragraph.add_run(' 页')


def setup(doc):
    sec=doc.sections[0]
    sec.top_margin=Cm(2.2);sec.bottom_margin=Cm(2.1)
    sec.left_margin=Cm(2.4);sec.right_margin=Cm(2.4)
    sec.header_distance=Cm(1.0);sec.footer_distance=Cm(1.0)
    font(doc.styles['Normal'],10.5)
    doc.styles['Normal'].paragraph_format.line_spacing=1.4
    doc.styles['Normal'].paragraph_format.space_after=Pt(6)
    for name,size in [('Title',20),('Heading 1',15),('Heading 2',12)]:
        font(doc.styles[name],size,True,(32,72,104))
    sec.header.paragraphs[0].text='课程实验报告  |  Coding Agent 上下文管理'
    sec.header.paragraphs[0].alignment=WD_ALIGN_PARAGRAPH.RIGHT
    font(sec.header.paragraphs[0].style,8)
    footer=sec.footer.paragraphs[0]
    footer.alignment=WD_ALIGN_PARAGRAPH.CENTER
    add_page_number(footer)
    doc.core_properties.title='上下文管理策略对 Coding Agent 修复任务的影响'
    doc.core_properties.subject='Workflow & Agent 课程实验报告'


def p(doc,text='',style=None):
    return doc.add_paragraph(text,style=style)


def heading(doc,text,level=1):
    return doc.add_heading(text,level=level)


def table(doc,headers,rows,widths=None):
    t=doc.add_table(rows=1,cols=len(headers))
    t.style='Table Grid';t.alignment=WD_TABLE_ALIGNMENT.CENTER
    t.autofit=False
    for i,label in enumerate(headers):
        cell=t.rows[0].cells[i];cell.text=str(label);shade(cell,'DBE7F1')
        cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
    trpr=t.rows[0]._tr.get_or_add_trPr()
    repeat=OxmlElement('w:tblHeader');repeat.set(qn('w:val'),'true');trpr.append(repeat)
    for item in rows:
        cells=t.add_row().cells
        for i,value in enumerate(item):
            cells[i].text=str(value)
            cells[i].vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
    if widths:
        for row in t.rows:
            for i,width in enumerate(widths):row.cells[i].width=Cm(width)
    for row in t.rows:
        for cell in row.cells:
            for para in cell.paragraphs:
                para.paragraph_format.space_after=Pt(2)
                para.paragraph_format.line_spacing=1.1
                for run in para.runs:
                    run.font.size=Pt(9)
                    run.font.name='宋体'
                    run._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'),'宋体')
    doc.add_paragraph()
    return t


def number(value):
    return f'{value:,}'


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--manifest',type=Path,required=True)
    ap.add_argument('--short-root',type=Path,required=True)
    ap.add_argument('--long-root',type=Path,required=True)
    ap.add_argument('--output',type=Path,required=True)
    ap.add_argument('--as-of',default=date.today().isoformat())
    args=ap.parse_args()
    short=checked_rows(args.manifest,args.short_root,'PySnooper__3')
    long=checked_rows(args.manifest,args.long_root,'astropy__astropy-13398')
    configs=[json.loads((root/'config.json').read_text(encoding='utf-8'))
             for root in (args.short_root,args.long_root)]
    for key in ('manifest_sha256','model','model_sha256','generation','limits','policies'):
        if configs[0][key]!=configs[1][key]:
            raise ValueError(f'Pilot configurations differ in {key}')
    cfg=configs[0]
    if sum(r['resolved'] for r in short.values())!=6 or sum(r['resolved'] for r in long.values())!=0:
        raise ValueError('Observed judgments changed; review report prose before generating')

    doc=Document();setup(doc)
    title=doc.add_paragraph(style='Title');title.alignment=WD_ALIGN_PARAGRAPH.CENTER
    title.add_run('上下文管理策略对 Coding Agent\n软件修复任务的影响')
    subtitle=p(doc,'Workflow & Agent 课程实验报告（已完成的双题对照）')
    subtitle.alignment=WD_ALIGN_PARAGRAPH.CENTER
    meta=p(doc,f'数据截点：{args.as_of}    模型：Qwen3.5-9B Q4_K_M    框架：LangGraph')
    meta.alignment=WD_ALIGN_PARAGRAPH.CENTER
    p(doc,'姓名：________________    学号：________________    课程：________________')
    p(doc,'说明：本报告分析已经完成并独立判题的两道真实代码修复题。更大规模的 60 题、三随机种子矩阵尚未完成；本报告不把计划数写成实测数。')

    heading(doc,'摘要')
    p(doc,'Coding Agent 在修复代码时会积累文件内容、搜索结果和测试报错。保留全部历史有利于追溯，但增加输入 Token；压缩历史可能节省成本，也可能遗漏关键线索。我们在同一 LangGraph Agent 上实现六种上下文管理策略，固定模型、工具、任务、生成参数和最多 30 次 Agent 决策，以一短一长两道真实仓库修复题进行闭环对照。短题 PySnooper__3 的六组均通过隔离回归测试；长题 astropy__astropy-13398 的六组均在决策上限内未通过 SWE-bench 官方判题。短题中结构化记忆使用 17,108 Token，较完整历史的 27,162 Token 少 37.0%；长题中滑动窗口使用 136,931 Token，较完整历史少 28.9%，但两者都未解决。历史摘要在长题中额外调用模型 25 次，累计 Token 最高。结果说明上下文策略会改变成本和工具轨迹；两题的完成率分别出现天花板与地板效应，尚不足以判定哪种策略总体更优。')
    p(doc,'关键词：Coding Agent；上下文管理；LangGraph；SWE-bench；Token 成本')

    heading(doc,'1 研究问题与实验对象')
    p(doc,'一个 Coding Agent 通常经历“理解问题—查看仓库—搜索与读取—修改代码—运行测试—根据反馈重试”。模型每次做决定前都会收到一部分既往消息。若把所有工具输出都放进去，请求会越来越长；若只保留最近信息，模型可能忘记已经查明的限制。本实验提出两个具体问题：①在相同任务和预算下，策略是否改变修复是否完成？②策略如何影响累计 Token 与模型调用次数？')
    p(doc,'本实验不是不同产品的性能排名。六组都使用同一套 Agent 工具和同一个 Qwen3.5-9B Q4_K_M 模型，只改变“下一次模型调用能看到哪些历史消息”。任务容器里的源码、测试和补丁审批规则保持一致。')
    p(doc,'执行链：公开题目 → 选择模型可见上下文 → 模型决定下一步工具 → 隔离容器执行 → 返回工具结果 → 重复（≤30 次决策） → 导出补丁 → 独立判题。')

    heading(doc,'2 六种上下文策略')
    table(doc,['策略','模型实际看到的历史','可能的代价'],[
        ['完整历史','原始对话与全部工具输出','请求逐步变长'],
        ['滑动窗口','任务说明和最近四组完整交互','早期发现可能丢失'],
        ['历史摘要','旧交互的模型摘要与最近四组交互','摘要可能遗漏事实，且需要额外调用'],
        ['工具输出压缩','旧长输出保留首尾与哈希','中间的报错可能消失'],
        ['历史检索','相关三组旧交互与最近四组交互','词项检索可能选错证据'],
        ['结构化记忆','旧操作的有界事实收据与最近交互','收据不能替代完整日志'],
    ],[3.0,8.0,4.0])
    p(doc,'完整历史始终保存在 SQLite checkpoint；压缩只作用于送给模型的请求，不删除可审计日志。工具调用与工具返回成组保留。')

    heading(doc,'3 受控变量、数据与判题')
    g=cfg['generation'];lim=cfg['limits']
    table(doc,['维度','固定设置'],[
        ['模型与权重',f"{cfg['model']}；SHA-256：{cfg['model_sha256']}"],
        ['生成',f"温度 {g['temperature']}；top-p {g['top_p']}；单次最多 {g['max_tokens']} 输出 Token；上下文 {number(g['context_tokens'])} Token"],
        ['预算',f"最多 {lim['agent_decisions']} 次 Agent 决策、{lim['total_model_calls']} 次模型调用、{number(lim['total_tokens'])} 总 Token、{number(lim['active_seconds'])} 秒活跃时间"],
        ['工具','文件列表、读取与区间读取、字面量搜索、测试发现、补丁应用、隔离命令、结束'],
        ['本报告样本','两道题；同一随机种子 2026；六策略各一次，共 12 次有效独立判题'],
    ],[3.1,11.9])
    p(doc,'候选清单预先保存了 40 道 SWE-bench Verified 与 20 道 BugsInPy，规划三个种子 2026、2027、2028，共 1,080 次运行；这只是完整矩阵的计划，不是本报告的完成量。本报告选取一短一长两道已判题用例解释机制。所有组使用相同题目输入、工具与 30 步上限。')
    p(doc,'SWE-bench 用固定版本的官方隔离判题器判断补丁；BugsInPy 在无网络的新容器中运行其公开回归测试。BugsInPy 先检查“原始提交测试失败、官方修复后测试通过”，不满足者视为环境无效，不计作 Agent 失败。模型不接触参考修复补丁或判题结果。')
    p(doc,'主要指标为独立判题的任务完成情况、总 Token 和模型调用次数。总 Token 为服务端记录的输入与输出用量之和；摘要策略的额外摘要调用同样计入总量，但不占 Agent 决策次数。')

    heading(doc,'4 真实结果')
    p(doc,'表 1 给出 12 次有效判题的逐组结果。短题六组均通过，长题六组均未解决且都用尽 30 次决策。两类任务使用不同判题强度，因此不合并计算一个“总体通过率”。')
    rows=[]
    for policy in CONTEXT_POLICIES:
        a,b=short[policy],long[policy]
        rows.append([POLICY_LABELS[policy],
                     '通过' if a['resolved'] else '未通过',number(a['total_tokens']),str(a['model_calls']),
                     '通过' if b['resolved'] else '未通过',number(b['total_tokens']),str(b['model_calls'])])
    table(doc,['策略','短题判题','短题 Token','短题调用','长题判题','长题 Token','长题调用'],rows)
    full_short=short['full_history']['total_tokens'];full_long=long['full_history']['total_tokens']
    structured=short['structured_memory']['total_tokens'];sliding=long['sliding_window']['total_tokens']
    summary=long['history_summary']
    p(doc,f"在短题中，结构化记忆比完整历史少 {number(full_short-structured)} Token（{100*(full_short-structured)/full_short:.1f}%），两组都通过。在长题中，滑动窗口比完整历史少 {number(full_long-sliding)} Token（{100*(full_long-sliding)/full_long:.1f}%），但两组都未解决。历史摘要在长题中累计 {number(summary['total_tokens'])} Token、{summary['model_calls']} 次模型调用，其中 {summary['summary_calls']} 次是额外摘要调用；因此不能只比较 Agent 决策数而忽略摘要开销。")
    p(doc,'有些压缩方法在长题上并未节省 Token，例如历史检索的总量高于完整历史。策略会改变模型的后续行动与每次请求内容，不能把单次请求变短直接等同于总任务成本下降。')

    heading(doc,'5 一段实际运行轨迹')
    p(doc,'Astropy 长题的完整历史组在后段多次调用 search_code(query="ITRS.*AltAz")。该工具按字面量查找，不把“.*”当作正则表达式；日志中的一次实际返回为 returncode=0、output 为空。模型随后继续重复相同搜索，直到第 30 次决策，最终未解决。')
    p(doc,'滑动窗口组的行动不同：它成功读取 itrs.py，随后数次对另一文件请求过大的 read_file_range 区间。工具分别返回“Range output exceeds 3000 characters; request fewer lines”和“Read range must contain 1 to 120 lines”。模型没有及时把读取范围缩小到可接受大小，最后也未解决。历史摘要组找到了相关测试和源码，但在相同步数内仍未完成修复。')
    p(doc,'这段轨迹说明了“工具反馈—模型下一步”是判断策略影响的关键证据。六组结果相同，不表示过程相同；但我们也不能从这一道题断言失败由上下文策略单独造成，模型的工具使用能力和任务难度同样会影响结果。')

    heading(doc,'6 主流 Harness 的公开机制')
    table(doc,['Harness','公开资料显示的上下文管理','本实验能借鉴的点'],[
        ['DeepSeek Harness','历史摘要、工具结果修剪、图像卸载、手动压缩等独立组件 [1]','拆分策略逐项测量，保留审计日志'],
        ['Codex','超过阈值时自动使用 compact 机制 [2]','重视长会话压缩；本地摘要不是原生 compact API'],
        ['Claude Code','自动摘要、/compact、CLAUDE.md 持久规则、按需加载能力 [3]','区分长期指令与临时工具输出'],
        ['Hermes Agent','阈值摘要、尾部保留、工具输出清理与微压缩 [4]','记录触发阈值和 Token 计量口径'],
    ])
    p(doc,'这里比较的是公开文档可核实的工程机制，不是用本项目的 Qwen 模型成绩给这些产品排名。')

    heading(doc,'7 结论、局限与后续工作')
    p(doc,'已完成的双题对照证实：六种策略能在相同 Agent 上稳定运行并独立判题；上下文选择显著改变了 Token 消耗和工具轨迹。然而，短题的完成率是 6/6、长题是 0/6，出现天花板与地板效应，没有观察到完成率差异。当前不能声称某策略整体最优。')
    p(doc,'局限包括：每题只有一个种子；只有两道已闭环分析的任务；两类基准的测试强度不同；9B 量化模型与本项目工具协议限制了结论外推。后续按预注册清单和固定三个种子扩展，按短、中、长分层，报告同题同种子的配对成功率差、Token 比值、模型调用差，并单独列出环境失效与基础设施错误。')
    p(doc,'原始证据保存在每次运行目录的 controller/config.json、accounting/ledger.json、workspace 操作日志、model.patch 和 judge-result.json；报告数字由这些文件重新汇总，不以 Agent 自述替代判题。')

    heading(doc,'参考资料')
    for ref in [
        '[1] DeepSeek Harness，Compaction package：https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/compaction/README.md',
        '[2] OpenAI，Unrolling the Codex agent loop：https://openai.com/index/unrolling-the-codex-agent-loop/',
        '[3] Anthropic，How Claude Code works：https://code.claude.com/docs/en/how-claude-code-works',
        '[4] NousResearch，Hermes context compression：https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/context-compression-and-caching.md',
    ]:p(doc,ref)

    doc.add_page_break()
    heading(doc,'附录：课堂讲解顺序（约 4—5 分钟）')
    for title,body in [
        ('开场，约 40 秒','我们的 Agent 每读一次文件、跑一次测试，历史就会增加。完整保留有助于记住线索，但会越来越耗 Token；只留最近消息可能忘记早期错误。所以我们研究的是：在不换模型和工具的条件下，管理历史会不会影响修复结果和成本。'),
        ('方法，约 60 秒','我们用同一个 LangGraph Agent 和同一个 Qwen3.5-9B Q4 模型，比较六种上下文策略。每组最多 30 次 Agent 决策。完整历史始终写入 checkpoint，只改变模型下一次看到的内容。短题用公开回归测试，长题用 SWE-bench 官方隔离判题；成功由判题器决定。'),
        ('结果，约 60 秒','请看表 1。短题六组都通过，但结构化记忆比完整历史少约 37% Token。长题六组都未解决，滑动窗口少约 29% Token；历史摘要最贵，因为多用了 25 次摘要模型调用。这里要强调：省 Token 并不等于这两题上提高了通过率。'),
        ('实际轨迹，约 60 秒','完整历史在长题后段反复把带“.*”的词交给字面量搜索，工具返回空结果；滑动窗口成功读到一份源码，但随后读取范围过大，工具给出明确报错。两组都没有有效调整到完成任务。这比只看最后的 0/6 更能说明 Agent 哪里卡住。'),
        ('结尾，约 40 秒','目前是两题、一个种子的已判题报告，不能比较总体最优策略。扩大到多题、多种子后，我们会分难度计算同题配对差异，并把环境错误与模型失败分开。'),
    ]:
        heading(doc,title,2);p(doc,body)

    args.output.parent.mkdir(parents=True,exist_ok=True)
    doc.save(args.output)
    reopened=Document(args.output)
    if len(reopened.tables)<4 or len(reopened.paragraphs)<40:
        raise RuntimeError('Generated Word document is unexpectedly incomplete')
    print(json.dumps({'output':str(args.output),'bytes':args.output.stat().st_size,
                      'tables':len(reopened.tables),'paragraphs':len(reopened.paragraphs)},ensure_ascii=False))


if __name__=='__main__':main()
