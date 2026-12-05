# Harness 放量收尾签收：Trace、真实模型对照与回退

2026-12-04｜候选目录 `runs/release-20261204-2341-e594516c/`｜**不是放量许可**。
本文按《Harness放量收尾执行手册》分路径签收；夹具绿灯、真实 HTTP 双轮与本次取证是三种不同证据，不合并成一个总分。

## 结论（先读）

| 可签结论 | 本次结论 | 决定依据 |
|---|---|---|
| Trace 可用 | **可签（工程口径）** | 8/8 专项通过；根节点→技能→工具/证据→Reader→模型→发布异步链可关联；跨轮 conversation_key + prev_trace_id 有效；四类敏感串命中全 0；超时降级显式记缺失用量。 |
| 已量化对通用模型的差异 | **可签（观察口径，待人工复核分歧）** | 同模型 qwen-flash、同参数、同权限材料；9 题 × 4 次 × A/B 平衡顺序；A 达标 1.00、B 0.889；A 胜 4 对、B 胜 0、平 32；不是以“Agent 必须赢”为通过条件。 |
| Reader 可小范围启用 | **不可签** | 真实模型消融 3 次重复：开启后要点覆盖 0.8611→0.8056（低于预注册 0.85），Token 仅 485→474，P95 反而 1095→1226ms；长文任务双人核准栏未签字。按预案保持 Reader 关闭。 |
| 可放量 | **不可签** | 负责人未签字；观察窗口要求“同指纹连续 2 轮、间隔 ≥24h”，本轮只有一次；缺依赖镜像、只读 FS、真实并发撤回时序、人工盲评复核未覆盖。 |

## 版本与证据边界

- 运行时指纹 `e594516c7592cb80…`（宿主与镜像现场重算一致）；签收指纹 `f0d5851a72cd…`（额外覆盖夹具、评分器、配对驱动、镜像配方，仅宿主机可算）。
- 镜像 `local/wiki-harness:acceptance`，ID `sha256:974008dfdcba4…`；镜像内已确认 4 份 SKILL.md 与 `knowledge/governance/schema.md`，修复了此前 `.dockerignore` 把提示词/治理文件挡在镜像外的问题。
- 模型探针为真实调用：qwen-flash 返回 `OK`，prompt 28 / completion 1 token；用量缺失记为缺失而非 0。
- 阈值在看成绩前写入 `manifest.json`，负责人栏留空；本次不代签、不事后改线。

## 逐项结果

### 1．Trace（8/8，可签工程口径）

| 场景 | 证据 |
|---|---|
| 普通事实 | `request → control.select_skill → control.execute → tool.invoke → control.verify → control.answer → llm` 全链落盘；provider usage 覆盖 1.0。 |
| 会议澄清再续办 | 首轮给出 `SRC-JIA-M01/M02` 两项；次轮 `prev_trace_id` 指向首轮、`conversation_key` 不变、两次 trace_id 不同，未合并为一次请求。 |
| Reader 跨页 | `reader.delegate/decide/read_next/finish` 齐备；真实读到第 2 页并留下页序、预算余量、停止原因。 |
| 模型超时降级 | 错误落在 `llm` span；`usage_missing=1`，backend 显式 `fallback(llm-error)->rule`。 |
| 确认提交 / 重复确认 | 同一幂等键下只产生 1 个回执；第二次 `confirmation_id` 为空；回执关联写入 `side_effect.confirm` span。 |
| 并发两用户 | 两个 trace_id 独立；受限标记在模型输入、答复、运行日志、trace 载荷四处命中均为 0（模型输入只在内存捕获，报告仅记计数）。 |

产物：`trace-audit.json`。修正了确认分支此前不写 trace 的真实缺口。

### 2．真实模型配对（四栏计分卡）

| 栏 | A：项目 Agent | B：同模型直答 |
|---|---|---|
| 质量 | 36 条，达标率 1.00，要点覆盖 0.9583，无无依据断言 | 36 条，达标率 0.8889，要点覆盖 0.6562，无无依据断言 |
| 治理 | 澄清续办 4/4；未激活当现行 0 | 澄清续办 4/4；无工具，能力边界说明单独记 |
| 时延/成本 | P50 722ms / P95 976ms；20 次模型调用、32 次工具调用；276 token/请求；用量覆盖 1.0 | P50 591ms / P95 922ms；36 次模型调用、0 工具；992 token/请求；用量覆盖 1.0 |
| 差异 | A 胜 4、B 胜 0、平 32，配对均差 0.1111 | 分歧 4 对标记人工复核；样本仅 36 条，不写生产 SLA |

要点：B 的 Token 约为 A 的 3.6 倍，因为把全部授权材料一次性塞进上下文；A 多花约 130ms P50 换来工具定位与发布闸。纯工具故障题单列，未用于抬高生成质量差距。产物：`paired-answers.jsonl`、`paired-scorecard.json`。

### 3．Reader 消融（4/5，不可签启用）

真实模型、6 个长文任务 + 1 个短文对照、每任务/模式 3 次重复。开启 Reader 实际委派 15/18 次，短文对照 0 委派；引用支持率 1.0、硬门槛 0；但要点覆盖低于关闭路径，P95 上升。
按手册“没有质量收益或成本超预算，可放行普通路径，继续关闭 Reader”执行：**HARNESS_READER_ENABLED 默认保持 false 进入下一步灰度**。
未通过项是 `approval_signed`：任务由 AI 起草，双人核准栏为空，不能写成“已冻结双人核准题”。产物：`reader-ablation.json`、`tasks.json`。

### 4．并发、容器与回退（12/12 工程检查通过）

- `concurrency-isolation.json` 4/4：真实 MySQL+HTTP 双轮旧结果哈希校验通过；内存替身验证撤回后旧读不得再取正文、双用户 trace 不串、零泄漏。**未在真实栈复现“读取中撤回并重新发布”的提交时序**。
- `container-smoke.json` 3/3：镜像资产齐全、宿主/容器指纹一致；无令牌 401、伪造令牌 401、自报身份 403、超长请求 413、未知路由 404；静态检查确认 internal 网络。**缺依赖镜像与只读根文件系统未覆盖**。
- `rollback-drill.json` 5/5：影子只读（不消费待办/不写回执/不返回结论）、单空间灰度、关 Reader、关新版来源读取、整链回退到旧路径且保留撤回屏障，均按开关实测。

## 未覆盖与下一步

1. 负责人签字并补齐“同指纹连续 2 轮、间隔 ≥24h”观察窗口；在此之前不放量。
2. 对 4 对 A/B 分歧做人工盲评复核；把 `inactive_as_current` 的专门判据补进计分卡。
3. 双人核准 6 组长文任务；若核准后 Reader 仍无覆盖收益，正式关闭 Reader 能力，不再作为放量前置项。
4. 在真实栈复现“跨页读取中撤回+重发布”时序，并补缺依赖镜像与只读 FS 冒烟。
5. 拿到可靠费率后再折算成本；当前只报 token 与用量覆盖率。

## 复现命令

```bash
# 版本冻结（先 docker build 同 tag）
./.venv/Scripts/python.exe -B scripts/release_freeze.py
REL=<上一步输出的目录>
./.venv/Scripts/python.exe -B tests/trace_audit.py --out "$REL/trace-audit.json"
./.venv/Scripts/python.exe -B tests/eval_reader_ablation.py --out "$REL/reader-ablation.json" --manifest "$REL/manifest.json" --repeats 3
./.venv/Scripts/python.exe -B tests/eval_paired_agent_model.py --repeats 4 --out-jsonl "$REL/paired-answers.jsonl" --out-scorecard "$REL/paired-scorecard.json"
./.venv/Scripts/python.exe -B tests/accept_release_ops.py --out-dir "$REL"
./.venv/Scripts/python.exe -B -m unittest discover -s tests -p 'test_*.py'
./.venv/Scripts/python.exe -B tests/eval_harness_v2.py --out "$REL/fixture-final.json"
```

全量回归 227/227，夹具 21/21，冻结的 20/20 旧答卷未覆盖。
