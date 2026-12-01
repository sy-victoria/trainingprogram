# Coding Agent 的上下文管理：公开 Harness 调研

核对日期：2026-12-01。这里讨论公开文档和源码能证实的机制，不推断厂商线上未公开的实现。

## 本实验为什么比较六种策略

Coding Agent 的一次任务会反复读取文件、运行测试、看错误、修改代码。模型每一步都需要重新接收一部分此前的信息；若完全保留历史，请求长度和累计输入 Token 会持续增长，最终碰到上下文上限。压缩可能降低成本，也可能丢失早期约束或失败原因。实验在同一任务、模型、工具、生成参数与最多 30 次 Agent 决策下比较：

| 实验策略 | 模型实际看到的信息 | 主要风险 |
| --- | --- | --- |
| 完整历史 `full_history` | 原始对话和全部工具输出 | 累计 Token 高，长任务可能耗尽上下文 |
| 滑动窗口 `sliding_window` | 任务说明和最近四组完整工具交互 | 丢失早期发现与约束 |
| 历史摘要 `history_summary` | 任务说明、模型生成的旧历史摘要、最近四组交互 | 摘要调用消耗 Token，事实可能被压错或遗漏 |
| 工具输出压缩 `tool_output_pruning` | 保留对话结构，旧长输出只保留首尾和哈希 | 中间的重要报错可能消失 |
| 历史检索 `history_retrieval` | 任务说明、与最近上下文词项相关的三组旧交互、最近四组交互 | 词项匹配可能找错证据；索引查询有额外实现成本 |
| 结构化记忆 `structured_memory` | 任务说明、旧工具调用的有界事实收据、最近四组交互 | 收据仍有信息损失，不能代替复核原始日志 |

完整消息保存在 SQLite checkpoint；压缩只改变送给模型的请求。工具调用和返回值作为一组保留，避免破坏 `tool_call_id`。所有策略的转换参数、摘要文件、哈希和原始请求均逐次落盘。

## 主流 Harness 的公开做法

| Harness | 公开证实的机制 | 优点与局限 | 与实验策略的关系 |
| --- | --- | --- | --- |
| DeepSeek Harness | compaction 包提供共享压缩契约；basic 按 Token 压力把旧历史摘要化；tool-result-pruner 修剪过大的工具结果；另有图像卸载和手动 `/compact`。 | 把摘要、工具清理和触发机制分成可替换模块；摘要或裁剪仍可能丢信息。 | `history_summary`、`tool_output_pruning` 分别隔离其两个方向；本实验未复现其完整触发器。 |
| Codex | 官方工程文章说明，超过阈值会自动调用 Responses API 的 `/responses/compact`，以返回的精简条目继续；早期有手动 `/compact` 与摘要版实现。 | 自动维护长会话，支持服务端压缩；压缩条目包含不透明内容，外部难以逐字审计或在本地 Qwen 服务复现。 | `history_summary` 是可审计的本地近似，并非 Codex 原生 compact API。 |
| Claude Code | 官方文档说明接近上下文上限时自动摘要；可用 `/compact` 指定重点，持久规则放在 `CLAUDE.md`；技能和 MCP 工具定义按需加载，子 Agent 有独立上下文。 | 保留长期规则、减少无关工具定义；摘要可能丢失早期细节，文档也提示自动压缩可能反复填满。 | 对应摘要与按需加载思想；本实验的 `history_retrieval` 仅检索同一任务旧交互，不等于技能或子 Agent。 |
| Hermes Agent | 开发文档列出阈值触发的摘要与尾部保留、主动工具结果清理、micro-compaction、缓存及 Token 计数策略。默认示例阈值为窗口的 50%，并保护尾部消息。 | 明确区分多层压缩及 Token 估算，适合长期会话；估算与真实用量可能有偏差，组合机制的效果难单独归因。 | 本实验分别测试摘要、工具输出压缩和结构化记忆，避免混合机制掩盖因果。 |

来源：[DeepSeek Harness compaction 包](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/compaction/README.md)、[Codex Agent Loop 官方说明](https://openai.com/index/unrolling-the-codex-agent-loop/)、[Claude Code 工作原理](https://code.claude.com/docs/en/how-claude-code-works)、[Hermes 上下文压缩开发文档](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/context-compression-and-caching.md)。

## 实验解释边界

六种策略只在本项目的 LangGraph Agent、Qwen3.5-9B Q4、本项目工具协议和所选用例上对照。它们不是上述四个 Harness 的原样复现，也不能把策略结果当成这些产品之间的排名。模型生成的摘要、固定窗口大小、字符截断阈值和词项检索方式均由本项目实现；详细配置见每个运行目录的 `controller/config.json`。成功率使用独立判题结果，不能用 Agent 自述或本地测试返回码替代。
