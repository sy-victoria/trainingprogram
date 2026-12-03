# 上下文管理对照实验：执行与核验

正式执行使用 `studies/context_v9/manifest.json` 的冻结题目清单与 `context-study-v11` 运行目录。先前的 `context-study-v9` 95 条与 `context-study-v10` 56 条均为开发运行，不与正式结果混算。v10 发现 llama.cpp 在下一轮 Token 计数时会重新解析历史中的工具参数：即使 Agent 已把不完整参数当作工具错误，原始坏参数仍使预检持续返回 500。v11 将原始模型响应留在审计文件，在发回模型的历史中改用合法 JSON 错误占位，并把 HTTP 500 与可自动恢复的断线区分开。

长时间从本地调用云端模型时可运行 `scripts/watch_context_matrix.py --config <本地配置文件>` 监护 SSH 隧道与三条队列。配置文件不入库，需给出 `cwd`、`state_path`、每条 `tunnels` 的端口／PID／重启命令及日志路径，以及每条 `controllers` 的名称／PID／原命令／运行根目录／预期判题数／日志路径。监护器只在模型身份或 Token 计数预检失败、可证明生成请求尚未发送时重启队列；未知异常记为 `needs_audit`，不自动重新采样。`watch-state.json` 保留重启次数和当前 PID。电脑关机后进程不会自动恢复，须重新检查状态后启动监护器。

监护器同时核对 PID 对应的完整命令行，因为 Windows 会复用已退出进程的 PID。若生成请求已发出后发生读超时，结果未知，禁止从该模型步骤自动重采样。应先把整个试次归档到实验根目录下的 `infra-attempts/`，记录原始账本与原因；再从同题同策略同种子的冻结输入重新运行整个试次。正式矩阵只取新完成的一次，基础设施重试次数在报告中单列；保留旧尝试供审计。

本研究在第一次作业的 LangGraph Coding Agent 上只改变模型可见历史。目标是回答：不同上下文策略对真实软件修复任务的完成率、累计 Token、模型调用次数有何影响。六种策略的定义和主流 Harness 调研见 [context_management_research.md](context_management_research.md)。

## 正式清单与开发批次的界线

`studies/context_v8/manifest.json` 是最初的 60 题候选清单。环境验收发现其中 10 道 BugsInPy 原题不可运行，按公开元数据顺序、同难度替补并完成红绿验证后，冻结了 [正式 v9 清单](../studies/context_v9/manifest.json)和[替换证据摘要](../studies/context_v9/replacement-audit.json)。正式清单仍为 40 道 SWE-bench Verified、20 道 BugsInPy；BugsInPy 短／中／长分别为 10／5／5 道。清单 SHA-256 为 `635c7331143e57a3a791908f1c4c9b469c7ffbc1eea4fe9955a960c37d1a45a3`。

`context-study-v8`、`*-v10` 等旧清单运行只作为开发和环境预检证据，不计入 v9 的 1,080 次正式矩阵。正式矩阵的所有任务必须使用 v9 manifest；不能跨清单合并成功率或 Token 均值。生成 v9 清单使用 `scripts/freeze_context_manifest.py`，汇集已验证的 20 道 BugsInPy 输入使用 `scripts/assemble_context_prepared.py`；二者均拒绝覆盖内容不同的既有冻结产物。原始红绿日志、源码归档、镜像 ID 和本地生成的 `assembly-lock.json` 随实验结果包保存。

## 预注册设计

- 模型：Qwen3.5-9B 的 Q4_K_M GGUF，SHA-256 `f98cb7d46bc71178ba42e3ff6e95c5d037cc4ed707456829eee0216175def7e8`。同一 llama.cpp 服务供全部组使用。模型大小和量化格式固定，不把此前第一作业不同模型的成绩混入本实验。
- 任务：`studies/context_v9/manifest.json` 锁定 40 道 SWE-bench Verified 和 20 道经环境验证的 BugsInPy。短、中、长三档；SWE 使用 Verified 的人工估时，Bugs 使用官方修复补丁复杂度作选题代理，选题信息不进 Agent 容器。
- 随机种子：2026、2027、2028。每组同题同种子配对。采样温度 0.2、top-p 0.95、每步最多 2048 输出 Token，16,384 Token 上下文。
- 同一 Agent 工具、系统提示、审批策略、30 次 Agent 决策上限、60 次总模型调用上限、300,000 总 Token 上限、1,800 秒活跃时间上限。历史摘要的额外模型调用计入总调用和 Token，不占 Agent 决策步数。预检的 120,000 Token 上限导致六组长题都在修复前耗尽；正式矩阵因此统一改为 300,000，上述预检数据不计入正式统计。
- 主要指标：独立判题的任务解决率和每运行总 Token；次要指标：输入、输出、缓存输入 Token、Agent 决策次数、摘要调用次数、工具次数、活跃时长。上下文耗尽和预算耗尽均计为真实运行结果；基础设施失败单独列出。
- 预定规模：60 题 × 6 策略 × 3 种子 = 1,080 次运行。报告须给出实际完成分母，未完成不能写成 1,080 次实测。

## 数据与隔离

`studies/context_v8/verified-dataset.manifest.json` 锁定 500 题官方测试集的 revision、SHA 和题目 ID。SWE 任务的 Agent 输入只有题目说明、仓库名、基准提交和镜像摘要；官方 gold patch、隐藏测试和判题脚本不进任务容器。判题用固定 revision 的 SWE-bench Harness 独立执行，结果存为 `judge-result.json`。优先使用本地已有的官方任务镜像；Docker Hub 不可达时，可使用 [Epoch AI 发布的同题优化镜像](https://epoch.ai/latest/swebench-docker)，记录其 digest，并给官方判题器创建本地标签别名。每个任务只选定一个镜像版本，所有策略和种子共享它。

BugsInPy 须先用官方 `bug.info`、`requirements.txt`、`setup.sh`、`run_test.sh` 和记录的 buggy commit 构建独立镜像。每题在模型运行前必须验证：基准测试失败，官方修复补丁在另一只干净容器中通过。未达到 red/green 条件的题标记为环境无效；须按预注册排序从同难度候选中替补，不能将环境错误计为 Agent 失败。模型补丁在新容器中应用并运行同一公开回归测试，改动测试文件直接判失败。这个基准的公开测试与 SWE 的隐藏测试强度不同，两者的解决率分开报告。

所有 Agent 任务容器使用无网络、无主机挂载、内存/CPU/PID 限制；模型服务、gold 数据和判题器只在任务容器外。审批采用统一的 `fixed_policy`，逐次记录批准动作；没有人工按策略差别介入。每个试验目录独立保存 SQLite checkpoint、完整消息、模型请求与用量、工具日志、补丁和判题记录。断点恢复必须匹配原配置；代码或配置改变时开新运行目录。

## 环境准备和命令

在可连接模型服务、可访问本地 Docker 的机器中建立项目 Python 环境，安装 `requirements/agent.lock`，并构建 `trainingprogram-swebench:02e7a74` 官方判题镜像。构建脚本见 `scripts/build_swebench_worker.ps1`。模型服务须返回准确的 `context-qwen35-9b-q4` alias，且其权重哈希与上文一致。

先执行一题一个种子的闭环：

```powershell
python scripts/run_context_study.py `
  --manifest studies/context_v9/manifest.json `
  --dataset D:\path\verified-v5.json `
  --dataset-manifest studies/context_v8/verified-dataset.manifest.json `
  --run-root D:\path\context-study\swe `
  --base-url http://127.0.0.1:28109/v1 `
  --model context-qwen35-9b-q4 `
  --model-sha256 f98cb7d46bc71178ba42e3ff6e95c5d037cc4ed707456829eee0216175def7e8 `
  --case-id astropy__astropy-14309 --seed 2026
```

去掉 `--case-id` 和 `--seed` 即按 manifest 跑全部 SWE 题、三种子、六策略。运行中断时原样重试；脚本跳过已完成和已判题的运行，绝不把不同参数写进同一目录。BugsInPy 先为每题准备其 buggy commit 源码 tar.gz（文件名 `<project>__<bug-id>.tar.gz`），再运行：

```powershell
python scripts/prepare_bugsinpy_cases.py `
  --manifest studies/context_v9/manifest.json `
  --bugsinpy-root D:\path\BugsInPy `
  --archives D:\path\bug-archives --output D:\path\bug-prepared

python scripts/run_bugsinpy_study.py `
  --manifest studies/context_v9/manifest.json `
  --prepared D:\path\context-study-v9\bug-prepared `
  --run-root D:\path\context-study\bugs `
  --base-url http://127.0.0.1:28109/v1 `
  --model context-qwen35-9b-q4 `
  --model-sha256 f98cb7d46bc71178ba42e3ff6e95c5d037cc4ed707456829eee0216175def7e8
```

`prepare_bugsinpy_cases.py` 的源码归档必须从 `project.info` 指定的 GitHub URL 的 `bug.info` 所列 commit 生成；若无法验证，禁止直接开始模型实验。正式运行日志和模型请求不要提交 GitHub。

一张 GPU 对应一个模型服务时，可用 `run_context_queue.py` 按预注册顺序连续运行 SWE 题。每题独立目录，包含三个种子、六种策略；一题的判题缺失、基础设施错误或运行器报错会停止队列并保留日志。原样重启命令会跳过已完成试验，不允许配置变化混入旧目录。

```powershell
python scripts/run_context_queue.py `
  --manifest studies/context_v9/manifest.json `
  --dataset D:\path\verified-v5.json `
  --dataset-manifest studies/context_v8/verified-dataset.manifest.json `
  --run-root-parent D:\path\context-study\swe-queue `
  --base-url http://127.0.0.1:28109/v1 `
  --model context-qwen35-9b-q4 `
  --model-sha256 f98cb7d46bc71178ba42e3ff6e95c5d037cc4ed707456829eee0216175def7e8 `
  --start-at astropy__astropy-14309
```

仓库历史下载不稳定时，可在能访问 GitHub 的机器上运行 `fetch_bugsinpy_codeload.py`，按官方 commit 从 codeload 获取源码与 `test_file` 指定的固定版测试文件；逐题输出源归档 SHA-256。使用 `--continue-on-error` 会记录缺失的旧提交并继续准备其他题，不会把这些题算作 Agent 失败。`prepare_bugsinpy_cases.py` 同样支持 `--continue-on-error`，将构建失败、原版测试未失败或官方补丁后仍未通过的题写入 `preparation-failure.json`。旧版 requirements 中的 UTF-16 编码会转为 UTF-8；Linux 镜像只排除 `pywin32`／`pypiwin32` 这两类 Windows 专用依赖，并在 `validation.json` 记录原始与实际安装文件的哈希。其他失效依赖不自动替换版本。失效题需按 `list_bugs_replacements.py` 的固定排序寻找同难度替补，替补也必须先完成红绿验证。

```bash
python3 scripts/fetch_bugsinpy_codeload.py \
  --manifest studies/context_v9/manifest.json \
  --bugsinpy-root /path/to/BugsInPy \
  --archives /path/to/bug-archives \
  --continue-on-error --max-download-seconds 900
```

生成可核验的逐运行 CSV、分组统计和相对完整历史的配对差值：

```powershell
python scripts/summarize_context_study.py `
  --manifest studies/context_v9/manifest.json `
  --run-root D:\path\context-study\swe `
  --output D:\path\context-study\swe-summary
```

对 Bugs 根目录重复一次统计。正式报告应给出各组的有效判题分母、短中长任务分层、三个种子的波动范围、配对任务差值，并引用至少一段原始工具与模型轨迹说明成败。小样本预检只能证明管线可用，不能代替 1,080 次研究矩阵。

分布在多个运行目录中的正式结果可以重复指定 `--run-root`，或指定含逐题目录的 `--run-root-parent` 合并汇总。汇总器会检查模型、权重哈希、种子、生成设置、预算、共享实现文件哈希，并拒绝重复的“题目／种子／策略”组合。`coverage.csv` 列出完整矩阵每个组合的状态；进行中可生成快照，但报告统计须以 `judged=true`、`infra_failure=0` 的运行作为有效分母；未判题和缺失运行单列。

```powershell
python scripts/summarize_context_study.py `
  --manifest studies/context_v9/manifest.json `
  --run-root D:\path\context-study-v11\bugs-gpu0 `
  --run-root-parent D:\path\context-study-v11\swe-gpu6 `
  --run-root-parent D:\path\context-study-v11\swe-gpu7 `
  --output D:\path\context-study-v11\summary
```

正式报告统计需要再运行完整性门禁：

```powershell
python scripts/analyze_context_study.py `
  --summary D:\path\context-study-v11\summary `
  --output D:\path\context-study-v11\analysis
```

若 1,080 个预定组合中仍有缺失、未判题或基础设施失败，脚本会报错；仅制作标明“阶段性”的预览时可加 `--allow-partial`。输出的 `seed-summary.csv` 按基准、难度、随机种子和策略列出分母、完成率与资源消耗；`paired-strata.csv` 在同题同种子下比较各策略与完整历史，95% 区间按题目为单位进行固定种子的 bootstrap，避免把同一题的三个种子当成三个独立题目。`audit.json` 保留预定、已记录和各状态数量。正式报告只引用门禁通过的输出。

还需逐条核对独立判题与资源账本原件。以下审计会对照 `coverage.csv`、各运行的 `judge-result.json`、BugsInPy 源码与镜像锁、SWE-bench 官方逐题 `report.json`，以及模型调用账本、逐次 Token 用量、请求数量与 CSV 数值；空补丁算任务失败，基础设施、模糊或错误判题会阻止正式报告。运行中只可用 `--allow-partial` 制作阶段性快照：

```powershell
python scripts/audit_context_judges.py `
  --summary D:\path\context-study-v11\summary `
  --prepared D:\path\bug-prepared `
  --output D:\path\context-study-v11\judge-audit.json
```

全部独立判题齐全后，可用相同的完整性门禁生成教师版 Word 正式报告。报告自动写入总体、分层、逐种子、配对区间和一段实际轨迹；不覆盖此前人工修改的先导报告。先安装可选依赖 `python -m pip install -e ".[report]"`，然后运行：

```powershell
python scripts/build_context_final_report.py `
  --manifest studies/context_v9/manifest.json `
  --summary D:\path\context-study-v11\summary `
  --analysis D:\path\context-study-v11\analysis `
  --judge-audit D:\path\context-study-v11\judge-audit.json `
  --infra-attempts D:\path\context-study-v11\infra-attempts `
  --output deliverables/Coding_Agent_上下文管理实验报告_正式版.docx
```

课堂录屏可先生成一页真实轨迹讲解稿，再按其中四步录制屏幕。脚本优先选择同题同种子、独立判题结果不同的两组；若暂无结果分叉，就选择 Token 差异最大的已判题配对，并明确注明。演示页展示工具调用及原始返回的有限摘录、补丁哈希、判题依据、Token 和模型调用数：

```powershell
python scripts/render_context_demo.py `
  --manifest studies/context_v9/manifest.json `
  --summary D:\path\context-study-v11\summary `
  --output deliverables/context_study_demo.md
```

录制前先核对演示页与对应运行目录中的 `judge-result.json`、`accounting/ledger.json` 和 `workspace/control/operations/`；短摘录只帮助讲解，完整证据仍以原始文件为准。正式提交时要重新从完整矩阵生成演示页，不用阶段性预览冒充最终统计。

最后导出公开结果目录与本地完整证据包。导出器要求 1,080 条全部完成且统计审计、逐题判题审计的输入哈希一致；公开 CSV 将本机绝对路径改为相对路径，并附每条运行的状态、配置、Token 账本、补丁、判题文件哈希。原始模型请求、工具轨迹和判题输出只进入单独的本地 ZIP，需检查体积与内容后再决定分享方式，不把模型权重、工作区源码快照或 SSH 配置打包。

```powershell
python scripts/export_context_results.py `
  --manifest studies/context_v9/manifest.json `
  --replacement-audit studies/context_v9/replacement-audit.json `
  --shards studies/context_v9/shards.json `
  --summary D:\path\context-study-v11\summary `
  --analysis D:\path\context-study-v11\analysis `
  --judge-audit D:\path\context-study-v11\judge-audit.json `
  --public-dir deliverables/context_v11_results `
  --infra-attempts D:\path\context-study-v11\infra-attempts `
  --raw-zip D:\path\context-study-v11\raw-evidence.zip
```

若发生完整试次的基础设施重试，公开目录中的 `infra-retries.json` 列出原因、次数与原始账本哈希；本地原始 ZIP 同时保存失败尝试的账本、请求和日志。正式结果的 1,080 条分母仍只包含每组最终完成且通过审计的一次。
