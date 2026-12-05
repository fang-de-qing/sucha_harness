# 当前字段说明

业务库 `team_knowledge_demo` 包含三张业务表与六张 Wiki 治理表，建表脚本为 `scripts/migrate.py`。本文是字段说明；运行时编译与工作流约定位于 `knowledge/governance/`。

## knowledge_contents（知识内容）

| 字段 | 类型 | 含义 |
|---|---|---|
| id | VARCHAR(32)，主键 | 知识编号，回答引用该编号 |
| title | VARCHAR(255)，必填 | 知识标题 |
| content | MEDIUMTEXT，必填 | 切分后的知识正文，**硬上限 2000 字符**（CHECK 约束 `chk_knowledge_content_len`） |
| type | ENUM，必填 | rule / progress / operation / lesson / uncategorized |
| project_id | VARCHAR(64)，必填 | 所属项目；general 表示通用知识 |
| source_id | VARCHAR(64)，外键、必填 | 对应 source_documents.source_id |
| effective_from | DATE，可空 | 业务生效日，负责人确认时填写；当前全部为 NULL，查询逻辑未接入 |
| start | INT UNSIGNED，可空 | 正文在原文中的起始字符位置（左闭） |
| end | INT UNSIGNED，可空 | 正文在原文中的结束字符位置（右开） |
| section_path | JSON，可空 | 该块所在的 Markdown 标题路径，如 `["预算管理","投放规则"]` |
| updated_at | DATETIME(6)，自动更新 | 知识记录最后更新时间 |
| active | BOOLEAN，默认 0 | 上传默认未激活，负责人确认后设为 1 |

## source_documents（来源文档）

| 字段 | 类型 | 含义 |
|---|---|---|
| source_id | VARCHAR(64)，主键 | 来源编号，与知识表一对多关联 |
| name | VARCHAR(255)，必填 | 文档名称 |
| generated_at | DATETIME | 文档实际生成时间；新上传必填，旧数据未知允许 NULL |
| source_type | ENUM，必填 | product_doc / project_plan / meeting_note / group_chat / case |
| content | MEDIUMTEXT | 文档原文，上限 200 万字符；迁移时原文缺失允许 NULL，不伪造拼接原文 |

知识类型与来源类型互不替代；文档生成时间不使用入库时间推算。数据库与接口时间均按北京时间处理。

**两层长度约束**：来源文档可存整篇原文（最多 200 万字符），单条知识正文最多 2000 字符。常量定义在 `app/model/limits.py`，同时作用于接口校验、切分出口硬切与数据库 CHECK 约束，避免任一层绕过。

## project_members（项目成员）

沿用项目编号、用户编号、member/owner 角色、创建人和创建时间；所有读写权限均来自此表。

## 关系与行为

`source_documents.source_id` → 多条 `knowledge_contents.source_id`。
问答只加载当前用户所属项目中 active=1 的知识，再按所问项目隔离；general 知识同样要求公共项目成员资格。
编辑会将 active 置 0，负责人需要重新确认。停用来源不删除原文。
不再提供版本链、标签、独立空间授权、生效区间或历史日期回放；`effective_from` 列已预留但查询层尚未接入，当前全部为 NULL。
旧 JSON 文件只作为离线历史样例，不是在线业务事实来源。
