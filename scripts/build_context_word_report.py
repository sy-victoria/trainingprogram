"""Build the teacher-facing Word report from independently judged context-study runs."""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from summarize_context_study import collect
from trainingprogram.agent_context import CONTEXT_POLICIES

LABELS = {
    "full_history": "完整历史",
    "sliding_window": "滑动窗口",
    "history_summary": "历史摘要",
    "tool_output_pruning": "工具输出压缩",
    "history_retrieval": "历史检索",
    "structured_memory": "结构化记忆",
}


def checked_rows(manifest, root, instance):
    rows = collect(manifest, root)
    if (len(rows) != 6 or {r["policy"] for r in rows} != set(CONTEXT_POLICIES)
            or {r["instance_id"] for r in rows} != {instance}
            or {r["seed"] for r in rows} != {2026}
            or any(not r["judged"] or r["infra_failure"] for r in rows)):
        raise ValueError(f"Expected six independently judged, valid runs: {instance}")
    return {r["policy"]: r for r in rows}


def style_font(style, size, bold=False):
    style.font.name = "微软雅黑" if bold else "宋体"
    style._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), style.font.name)
    style.font.size = Pt(size)
    style.font.bold = bold
    if bold:
        style.font.color.rgb = RGBColor(32, 72, 104)


def setup(doc):
    section = doc.sections[0]
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.1)
    section.left_margin = section.right_margin = Cm(2.4)
    style_font(doc.styles["Normal"], 10.5)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.35
    doc.styles["Normal"].paragraph_format.space_after = Pt(6)
    for name, size in [("Title", 19), ("Heading 1", 15), ("Heading 2", 12)]:
        style_font(doc.styles[name], size, True)
    section.header.paragraphs[0].text = "课程实验报告  |  Coding Agent 上下文管理"
    section.header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    doc.core_properties.title = "上下文管理策略对 Coding Agent 软件修复任务的影响"


def paragraph(doc, text):
    return doc.add_paragraph(text)


def heading(doc, text, level=1):
    return doc.add_heading(text, level)


def table(doc, headers, rows):
    result = doc.add_table(rows=1, cols=len(headers))
    result.style = "Table Grid"
    result.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, value in enumerate(headers):
        cell = result.rows[0].cells[i]
        cell.text = str(value)
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), "DBE7F1")
        cell._tc.get_or_add_tcPr().append(shading)
    repeat = OxmlElement("w:tblHeader")
    repeat.set(qn("w:val"), "true")
    result.rows[0]._tr.get_or_add_trPr().append(repeat)
    for values in rows:
        cells = result.add_row().cells
        for i, value in enumerate(values):
            cells[i].text = str(value)
            cells[i].vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    for row in result.rows:
        for cell in row.cells:
            for line in cell.paragraphs:
                line.paragraph_format.space_after = Pt(2)
                for run in line.runs:
                    run.font.size = Pt(8.5)
                    run.font.name = "宋体"
                    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    doc.add_paragraph()


def number(value):
    return f"{value:,}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--short-root", type=Path, required=True)
    parser.add_argument("--long-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--as-of", default=date.today().isoformat())
    args = parser.parse_args()
    short = checked_rows(args.manifest, args.short_root, "PySnooper__3")
    long = checked_rows(args.manifest, args.long_root, "astropy__astropy-13398")
    configs = [json.loads((root / "config.json").read_text(encoding="utf-8"))
               for root in (args.short_root, args.long_root)]
    for key in ("manifest_sha256", "model", "model_sha256", "generation", "limits", "policies"):
        if configs[0][key] != configs[1][key]:
            raise ValueError(f"Pilot configurations differ in {key}")
    if sum(r["resolved"] for r in short.values()) != 6 or sum(r["resolved"] for r in long.values()) != 0:
        raise ValueError("Observed judgments changed; update interpretation before generating")
    config = configs[0]
    generation, limits = config["generation"], config["limits"]

    doc = Document()
    setup(doc)
    title = doc.add_paragraph(style="Title")
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.add_run("上下文管理策略对 Coding Agent\n软件修复任务的影响")
    subtitle = paragraph(doc, "课程实验报告：真实代码修复与独立判题")
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta = paragraph(doc, f"数据截点：{args.as_of}    模型：Qwen3.5-9B Q4_K_M    框架：LangGraph")
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph(doc, "姓名：_______________    学号：_______________    课程：_______________")

    heading(doc, "摘要")
    paragraph(doc, "Coding Agent 在查找文件、读取代码和运行测试时会不断积累历史消息。保留全部消息有助于追溯线索，却持续占用上下文；压缩消息节省输入空间，也可能丢掉修复所需的证据。本实验在同一 LangGraph Agent 上比较六种上下文管理策略，用两道长短不同的真实仓库修复题，考察独立判题结果、累计 Token 和模型调用次数。已完成的 12 次运行中，短题六组全部通过，长题六组全部未通过；策略明显改变了 Token 消耗和工具轨迹，但这两题尚未呈现完成率差异。报告据实分析实际反馈，并在最后对比四种主流 Harness 的公开设计。")
    paragraph(doc, "关键词：Coding Agent；上下文管理；代码修复；SWE-bench；Token")

    heading(doc, "1 研究目的：为什么比较上下文管理")
    paragraph(doc, "设想 Agent 已经从测试失败信息中找到一个关键约束，又继续读取大量源文件和搜索结果。下一步修改代码时，它是否还能看到这个约束，取决于 Harness 如何组织消息。完整历史可能逐步变得昂贵；只留最近几轮可能丢掉早期发现；摘要和检索则需要额外计算，且可能选错信息。因此，上下文管理影响的不只是请求长度，还可能改变 Agent 下一步调用什么工具、能否根据报错重试。")
    paragraph(doc, "本实验回答两个问题：在模型、工具、任务和行动预算一致时，六种策略是否改变任务完成情况？它们如何改变一次完整修复尝试的总 Token、模型调用和实际行动？我们将“修复完成”交给任务的隔离判题器判断，而不采信 Agent 在对话中声称的完成。")

    heading(doc, "2 我们做了什么实验")
    paragraph(doc, "我们沿用第一阶段的 LangGraph Coding Agent。Agent 可列文件、读取代码、字面量搜索、查看测试、应用补丁和执行受限命令；模型观察工具返回后决定下一步，直到主动结束或触及统一预算。六组只改变模型每轮能看到的历史内容，完整原始轨迹仍写入 checkpoint 和日志。")
    table(doc, ["策略", "每轮提供给模型的主要信息", "可能的代价"], [
        ["完整历史", "全部对话与工具输出", "请求逐渐变长"],
        ["滑动窗口", "任务说明与最近四组完整交互", "早期线索可能消失"],
        ["历史摘要", "旧交互的模型摘要与最近四组交互", "额外模型调用；摘要可能遗漏事实"],
        ["工具输出压缩", "保留对话，压缩较旧的长工具输出", "可能裁掉报错中段"],
        ["历史检索", "相关旧交互与最近四组交互", "检索可能选错证据"],
        ["结构化记忆", "从旧操作提取的有界事实与最近交互", "事实收据不能代替完整日志"],
    ])
    paragraph(doc, "用例一是 BugsInPy 的 PySnooper__3：较短的代码修复及公开回归测试。用例二是 SWE-bench Verified 的 astropy__astropy-13398：需要在较大仓库中定位代码，并由官方隔离判题器验收补丁。前者检验基本修复链条，后者观察长流程里历史增长和反馈调整。两题各运行六组策略，种子均为 2026。")

    heading(doc, "3 实验设置与可复现边界")
    table(doc, ["项目", "本次已完成对照的设置"], [
        ["模型", f"{config['model']}（Qwen3.5-9B Q4_K_M）；GGUF SHA-256：{config['model_sha256']}"],
        ["生成", f"温度 {generation['temperature']}，top-p {generation['top_p']}，单次输出上限 {number(generation['max_tokens'])} Token，上下文窗口 {number(generation['context_tokens'])} Token"],
        ["共同上限", f"{limits['agent_decisions']} 次 Agent 决策、{limits['total_model_calls']} 次总模型调用、{number(limits['total_tokens'])} 总 Token、{number(limits['active_seconds'])} 秒活跃时间"],
        ["题目与种子", "PySnooper__3、astropy__astropy-13398；种子 2026；每题每策略一次"],
        ["判题", "BugsInPy 先验证原版失败与参考修复通过，再在无网络容器运行公开测试；Astropy 使用 SWE-bench 官方隔离判题"],
        ["计数", "总 Token 包含模型服务记录的输入和输出；摘要调用也计入调用与 Token，但不占 Agent 决策步数"],
    ])
    paragraph(doc, "实验原定扩展到 40 道 SWE-bench Verified、20 道 BugsInPy、三个随机种子与六种策略，共 1,080 次运行。本报告只分析已经完成独立判题的双题 12 次运行；计划矩阵不能写成已完成成绩。原始配置、模型哈希、每步调用账本、补丁与判题结果均保存在各运行目录，便于复核。")

    heading(doc, "4 实验过程和实际结果")
    heading(doc, "4.1 准备与预检", 2)
    paragraph(doc, "首先检查题目环境和判题器，排除依赖安装失败等基础设施问题。BugsInPy 用例必须满足原始代码的目标测试失败、参考修复后的测试通过。长题预检时，六组在 120,000 Token 上限下均未进入有效修复阶段，因预算不足而结束；因此在后续成组对照前，所有策略统一改用 300,000 Token 上限，预检不计入下表。")
    heading(doc, "4.2 两题的逐策略结果", 2)
    rows = []
    for policy in CONTEXT_POLICIES:
        a, b = short[policy], long[policy]
        rows.append([LABELS[policy], "通过" if a["resolved"] else "未通过",
                     number(a["total_tokens"]), str(a["model_calls"]),
                     "通过" if b["resolved"] else "未通过",
                     number(b["total_tokens"]), str(b["model_calls"])])
    table(doc, ["策略", "短题", "短题 Token", "短题调用", "长题", "长题 Token", "长题调用"], rows)
    paragraph(doc, "短题六组全部通过公开回归测试，说明六种策略都能支持本例的基本查找、修改和验证。长题六组都运行到 30 次 Agent 决策上限，官方判题均未解决 issue。两个基准的验收强度不同，因此不把十二次运行合成一个“总体通过率”。")
    heading(doc, "4.3 工具反馈怎样影响后续行动", 2)
    paragraph(doc, "在 Astropy 长题的完整历史组，后段多次向字面量搜索工具提交 search_code(query=\"ITRS.*AltAz\")。该工具不解析正则表达式；日志记录的一次返回是 returncode=0、output 为空。Agent 此后仍重复类似搜索，最后在第 30 次决策结束，没有给出通过判题的补丁。")
    paragraph(doc, "滑动窗口组的轨迹不同：它先成功读到 itrs.py，之后对另一文件多次请求过大的 read_file_range 区间。工具明确返回“Range output exceeds 3000 characters; request fewer lines”和“Read range must contain 1 to 120 lines”。Agent 没有及时把区间缩小到工具接受的大小，也未通过判题。历史摘要组找到了相关测试和源文件，但 30 次决策内仍未修复，并额外调用模型做了 25 次摘要。")
    paragraph(doc, "这些过程记录显示，相同的最终失败可以对应不同的停滞点。这里能直接观察到的是工具返回和后续行动；不能仅凭这两题断定失败由某一种上下文策略单独造成，模型对工具协议的理解和任务难度也可能起作用。")

    heading(doc, "5 我们发现了什么")
    full_short = short["full_history"]["total_tokens"]
    full_long = long["full_history"]["total_tokens"]
    memory_short = short["structured_memory"]["total_tokens"]
    window_long = long["sliding_window"]["total_tokens"]
    summary_long = long["history_summary"]
    paragraph(doc, f"第一，同样完成短题时，成本有明显差异。结构化记忆消耗 {number(memory_short)} Token，完整历史消耗 {number(full_short)} Token，少 {100*(full_short-memory_short)/full_short:.1f}%；两者都通过判题。这说明本例中较少的历史信息足以完成修复，但不说明它对所有题都足够。")
    paragraph(doc, f"第二，长题中节省 Token 没有转化为成功率提升。滑动窗口使用 {number(window_long)} Token，比完整历史的 {number(full_long)} 少 {100*(full_long-window_long)/full_long:.1f}%，但两组均未解决。历史检索使用 {number(long['history_retrieval']['total_tokens'])} Token，反而高于完整历史；因为策略会改变整个后续轨迹，不能把单次提示缩短等同于全程成本下降。")
    paragraph(doc, f"第三，压缩本身有成本。长题历史摘要组累计 {number(summary_long['total_tokens'])} Token、{summary_long['model_calls']} 次模型调用，其中 {summary_long['summary_calls']} 次用于摘要。若只看 30 次 Agent 决策，就会漏算这部分开销。")
    paragraph(doc, "第四，当前两题分别出现通过率天花板（6/6）和地板（0/6）。因此目前能确认“策略改变成本与轨迹”，尚不能给六种策略按完成率排名。下一步需要在预注册的长、中、短任务上完成更多配对运行及多个种子，并把环境失败单列，才能估计稳定的成功率差异。")

    heading(doc, "6 主流 Agent Harness 怎样管理上下文")
    paragraph(doc, "以下是对公开文档的工程调研，不是本项目对四个产品的实测成绩。比较重点是：何时压缩、保留什么、由谁承担额外成本，以及这些机制给本实验的启发。")
    table(doc, ["Harness", "公开机制", "特点与取舍"], [
        ["DeepSeek Harness [1]", "compaction 包将摘要、工具结果修剪、图像卸载及手动压缩拆成组件。", "模块可分别替换和测量；裁剪或摘要仍可能丢掉关键证据。"],
        ["Codex [2]", "超过阈值时调用 Responses API 的 compact，并以返回的精简条目续接会话。", "自动维持长任务；服务端压缩条目不完全透明，本实验的本地摘要不能等同其原生机制。"],
        ["Claude Code [3]", "自动摘要与 /compact；CLAUDE.md 放持久规则；技能按需加载，子 Agent 有独立上下文。", "区分长期指令和临时交互；摘要质量及组件协同会影响可追溯性。"],
        ["Hermes Agent [4]", "阈值摘要、尾部保留、工具输出清理、micro-compaction、缓存和 Token 计数。", "压缩粒度丰富；触发阈值、估算误差和组合机制增加调优与归因难度。"],
    ])
    paragraph(doc, "对我们后续 Coding Agent 的直接启发是：把“长期规则”“当前任务事实”“原始工具证据”分层保存；为每次压缩记录触发原因、输入输出 Token 和被保留的证据；在长任务里提供回查原日志的路径。六策略实验刻意一次只变更一种管理方式，避免把这些 Harness 的多项机制混在一起后无法解释结果。")
    heading(doc, "参考资料", 2)
    for source in [
        "[1] DeepSeek Harness compaction package：https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/compaction/README.md",
        "[2] OpenAI, Unrolling the Codex agent loop：https://openai.com/index/unrolling-the-codex-agent-loop/",
        "[3] Anthropic, How Claude Code works：https://code.claude.com/docs/en/how-claude-code-works",
        "[4] NousResearch, Context compression and caching：https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/context-compression-and-caching.md",
    ]:
        paragraph(doc, source)

    doc.add_page_break()
    heading(doc, "附录：课堂讲解稿（约 5 分钟）")
    for part, script in [
        ("开场：为什么做", "我们做的是一个会读代码、改代码、跑测试的 Agent。每一步都会产生历史消息。历史太多会消耗 Token，压缩过头又可能忘掉关键报错。所以这次不是比较不同模型，而是问：同一个 Agent 管理历史的方式改变后，修复效果和成本会怎样变化？"),
        ("实验：做了什么", "我们保留同一 LangGraph Agent、同一个 9B 量化模型和同一套工具，只切换完整历史、滑动窗口、历史摘要、工具输出压缩、历史检索和结构化记忆六种策略。选了一道短的 BugsInPy 题和一道长的 SWE-bench 题，每种策略各跑一次。"),
        ("设置：如何保证可比", "六组共用温度 0.2、top-p 0.95、最多 30 次 Agent 决策、300,000 总 Token 和同一个随机种子。摘要额外调用也计算成本。最后由隔离判题器检查补丁，而不是让 Agent 自己说完成了。最初 120,000 Token 的长题预检提前耗尽，因此正式双题对照统一提高预算，预检没有混入统计。"),
        ("结果：看见了什么", "请看结果表：短题六组都通过，长题六组都没有通过。短题的结构化记忆比完整历史少约 37% Token；长题的滑动窗口少约 29%，但仍失败。历史摘要在长题额外做了 25 次摘要调用，总成本最高。"),
        ("过程：为何不能只看通过率", "在长题里，完整历史组把带星号的字符串交给字面量搜索工具，工具回空结果，Agent 后续还重复搜索；滑动窗口组则多次请求超过工具限制的文件范围。最终都失败，但卡住的位置不同。我们只能说策略改变了轨迹，不能把失败全归因于某一种压缩方法。"),
        ("结尾：发现与调研", "目前的两题分别是全部通过和全部失败，无法据此宣布最优策略。后续要做更多题和种子。最后我们查了 DeepSeek Harness、Codex、Claude Code 和 Hermes：它们分别采用模块化压缩、服务端 compact、长期规则与按需加载、多层压缩等设计。这启发我们在自己的 Agent 里分层保存事实与原始证据，并记录每次压缩的成本。"),
    ]:
        heading(doc, part, 2)
        paragraph(doc, script)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    doc.save(args.output)
    reopened = Document(args.output)
    if len(reopened.tables) < 4 or len(reopened.paragraphs) < 35:
        raise RuntimeError("Generated document is incomplete")
    print(json.dumps({"output": str(args.output), "bytes": args.output.stat().st_size,
                      "tables": len(reopened.tables), "paragraphs": len(reopened.paragraphs)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
