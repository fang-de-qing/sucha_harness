# 运行证据索引

| 核验内容 | 原始证据 |
|---|---|
| 精准问答与会议综述，同材料两种问法 | [配对实测](meeting-scope-v2-paired.json) |
| 主动澄清、跨轮续答、冲突确认与撤回 | [隔离 HTTP 栈](acceptance-verified-gap-http.json) |
| 补证机制、真实模型用量与追踪 | [三组实验](acceptance-verified-gap-real.json)、[追踪审计](acceptance-verified-gap-audit.json) |
| 多项目接入—反馈—更新—回归 | [真实数据库与模型闭环](wiki-closed-loop-live.json) |
| 与通用模型直接作答的对照 | [逐题回答](harness-quality-paired.json) |

各轮产物只证明各自版本，三组补证实验不是通用模型直答基线。目录还承载发布快照、反馈、备份和运行轨迹，不能当临时缓存整体删除。
