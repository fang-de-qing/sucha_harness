"""初始化三表；将旧知识版本表迁移到精简内容表，确认后可清理旧表。"""
import argparse
import json
import sys
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.config.settings import settings
from app.store.mysql_client import mysql_conn,query
from app.model.limits import MAX_KNOWLEDGE_CHARS

KNOWLEDGE_TYPES=("rule","progress","operation","lesson","uncategorized","feedback")
SOURCE_TYPES=("product_doc","project_plan","meeting_note","group_chat","case","chat_record","feedback")
from app.service.wiki_release_store import SCHEMA as WIKI_SCHEMA
from app.service.wiki_lint import SCHEMA as LINT_SCHEMA
SCHEMA_SQL=[*WIKI_SCHEMA,LINT_SCHEMA,
"""CREATE TABLE IF NOT EXISTS project_members (
project_id VARCHAR(64) NOT NULL,user_id VARCHAR(64) NOT NULL,
role ENUM('member','owner') NOT NULL,created_by VARCHAR(64) NOT NULL,
created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
PRIMARY KEY(project_id,user_id),KEY idx_pm_user(user_id)) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS source_documents (
source_id VARCHAR(64) PRIMARY KEY,name VARCHAR(255) NOT NULL,
generated_at DATETIME NULL,
source_type ENUM('product_doc','project_plan','meeting_note','group_chat','case','chat_record','feedback') NOT NULL,
content MEDIUMTEXT NULL) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
f"""CREATE TABLE IF NOT EXISTS knowledge_contents (
id VARCHAR(32) PRIMARY KEY,title VARCHAR(255) NOT NULL,content MEDIUMTEXT NOT NULL,
type ENUM('rule','progress','operation','lesson','uncategorized','feedback') NOT NULL DEFAULT 'uncategorized',
project_id VARCHAR(64) NOT NULL,source_id VARCHAR(64) NOT NULL,
effective_from DATE NULL,
`start` INT UNSIGNED NULL,`end` INT UNSIGNED NULL,
section_path JSON NULL,
replaced_by VARCHAR(32) NULL,
updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
active BOOLEAN NOT NULL DEFAULT FALSE,
CONSTRAINT fk_knowledge_document FOREIGN KEY(source_id) REFERENCES source_documents(source_id),
CONSTRAINT chk_knowledge_active CHECK(active IN (0,1)),
CONSTRAINT chk_knowledge_content_len CHECK(CHAR_LENGTH(content)<={MAX_KNOWLEDGE_CHARS}),
KEY idx_knowledge_project_active(project_id,active),KEY idx_knowledge_source(source_id),
KEY idx_kb_history (project_id,title,effective_from)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
]

# 已存在的表不会因 CREATE TABLE IF NOT EXISTS 补列；逐列检查后补，保持幂等。
# start/end 是 MySQL 保留字，DDL 里必须反引号。
UPGRADE_COLUMNS = {
    'replaced_by': 'ALTER TABLE knowledge_contents ADD COLUMN replaced_by VARCHAR(32) NULL',
    'effective_from': 'ALTER TABLE knowledge_contents ADD COLUMN effective_from DATE NULL',
    'start': 'ALTER TABLE knowledge_contents ADD COLUMN `start` INT UNSIGNED NULL',
    'end': 'ALTER TABLE knowledge_contents ADD COLUMN `end` INT UNSIGNED NULL',
    'section_path': 'ALTER TABLE knowledge_contents ADD COLUMN section_path JSON NULL',
}
UPGRADE_INDEXES = {
    'idx_kb_history': 'ALTER TABLE knowledge_contents ADD KEY idx_kb_history (project_id,title,effective_from)',
}
UPGRADE_CONSTRAINTS = {
    'chk_knowledge_content_len':
        f'ALTER TABLE knowledge_contents ADD CONSTRAINT chk_knowledge_content_len '
        f'CHECK(CHAR_LENGTH(content)<={MAX_KNOWLEDGE_CHARS})',
}


def upgrade_existing_schema(db):
    """给旧三表补齐新增列、索引与约束；已存在则跳过，保持幂等。"""
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT COLUMN_NAME FROM information_schema.COLUMNS '
                        'WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s', (db, 'knowledge_contents'))
            have_cols = {r[0] for r in cur.fetchall()}
            for name, ddl in UPGRADE_COLUMNS.items():
                if name not in have_cols:
                    cur.execute(ddl)
            cur.execute('SELECT INDEX_NAME FROM information_schema.STATISTICS '
                        'WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s', (db, 'knowledge_contents'))
            have_idx = {r[0] for r in cur.fetchall()}  # 只 SELECT 了 INDEX_NAME 一列
            for name, ddl in UPGRADE_INDEXES.items():
                if name not in have_idx:
                    cur.execute(ddl)
            cur.execute('SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS '
                        'WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND CONSTRAINT_TYPE=%s',
                        (db, 'knowledge_contents', 'CHECK'))
            have_cons = {r[0] for r in cur.fetchall()}
            for name, ddl in UPGRADE_CONSTRAINTS.items():
                if name not in have_cons:
                    cur.execute(ddl)
    print('已补齐新增列、索引与约束（幂等）')


# 反馈提交会写入候选来源与"反馈"信息类型，需扩两张表的 ENUM；
# 已存在的表不会因 CREATE TABLE IF NOT EXISTS 改枚举，单独幂等升级。
# 每项 = (目标列, 完整枚举DDL, 必须存在的值列表)。chat_record 保留兼容历史数据。
UPGRADE_ENUMS = {
    'source_documents.source_type': (
        "ALTER TABLE source_documents MODIFY source_type "
        "ENUM('product_doc','project_plan','meeting_note','group_chat','case','chat_record','feedback') NOT NULL",
        ("chat_record", "feedback"),
    ),
    'knowledge_contents.type': (
        "ALTER TABLE knowledge_contents MODIFY type "
        "ENUM('rule','progress','operation','lesson','uncategorized','feedback') NOT NULL DEFAULT 'uncategorized'",
        ("feedback",),
    ),
}


def upgrade_enum_types(db):
    """幂等扩展 ENUM：缺值时才 ALTER，避免每次迁移都锁表。"""
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            for target, (ddl, required) in UPGRADE_ENUMS.items():
                table, column = target.split('.', 1)
                cur.execute('SELECT COLUMN_TYPE FROM information_schema.COLUMNS '
                            'WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND COLUMN_NAME=%s',
                            (db, table, column))
                row = cur.fetchone()
                if not row:
                    continue
                column_type = row[0]
                if any(f"'{value}'" not in column_type for value in required):
                    cur.execute(ddl)
                    print(f'已扩展 {target} 枚举')
    print('ENUM 类型检查完成（幂等）')


def main(check_only=False,prune_old=False):
    db=settings.mysql.demo_db
    if not db or not all(c.isalnum() or c=='_' for c in db):
        raise ValueError('数据库名称不合法')
    if check_only:
        print('当前表：',[next(iter(r.values())) for r in query('SHOW TABLES')]);return
    with mysql_conn(None) as conn:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE IF NOT EXISTS `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            for ddl in SCHEMA_SQL:cur.execute(ddl)
    upgrade_existing_schema(db)
    upgrade_enum_types(db)
    tables={next(iter(r.values())) for r in query('SHOW TABLES')}
    migrated=0
    if 'knowledge_versions' in tables:
        rows=query('SELECT * FROM knowledge_versions ORDER BY source_revision_id,version_id')
        docs={}
        for r in rows:
            docs.setdefault(r['source_revision_id'],r)
        with mysql_conn() as conn:
            with conn.cursor() as cur:
                for sid,r in docs.items():
                    snapshot=settings.mysql.snapshot_dir/(sid+'.txt')
                    original=snapshot.read_text(encoding='utf-8') if snapshot.exists() else None
                    # 旧表只记录入库、确认、生效时间，均不冒充文档生成时间。
                    cur.execute('INSERT IGNORE INTO source_documents(source_id,name,generated_at,source_type,content) VALUES(%s,%s,NULL,%s,%s)',
                                (sid,r['source_locator'].split('#[',1)[0],r['source_type'],original))
                today=date.today()
                for r in rows:
                    active=(r['review_status']=='confirmed' and not r['withdrawn']
                            and r['effective_from'] is not None and r['effective_from']<=today
                            and (r['effective_to'] is None or today<r['effective_to']))
                    cur.execute('INSERT IGNORE INTO knowledge_contents(id,title,content,type,project_id,source_id,updated_at,active) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                                (r['version_id'],r['topic'],r['content'],r['knowledge_type'],r['project_id'],r['source_revision_id'],
                                 r['confirmed_at'] or r['created_at'],int(active)))
                    migrated+=1
                cur.execute('SELECT COUNT(*) FROM knowledge_versions v JOIN knowledge_contents k ON k.id=v.version_id AND k.content=v.content AND k.source_id=v.source_revision_id')
                if cur.fetchone()[0]!=len(rows):raise RuntimeError('迁移核对失败，保留旧表')
    boot=json.loads((ROOT/'config/bootstrap.json').read_text(encoding='utf-8'))
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            members=[]
            for p in boot.get('projects',[]):
                members.extend((p['project_id'],u,'owner') for u in p.get('owners',[]))
                members.extend((p['project_id'],u,'member') for u in p.get('members',[]))
            pub=boot.get('public_space',{})
            members.extend(('general',u,'owner') for u in pub.get('maintainers',[]))
            members.extend(('general',u,'member') for u in pub.get('readers',[]))
            for pid,user,role in members:
                cur.execute('INSERT IGNORE INTO project_members(project_id,user_id,role,created_by) VALUES(%s,%s,%s,%s)',(pid,user,role,'bootstrap'))
    if prune_old:
        with mysql_conn() as conn:
            with conn.cursor() as cur:cur.execute('DROP TABLE IF EXISTS knowledge_versions')
    print(f'三表已就绪，核对旧知识 {migrated} 条；文档生成时间未知的保留 NULL。')
    main(check_only=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='三表初始化与迁移')
    parser.add_argument('--check',action='store_true',help='只读检查')
    parser.add_argument('--prune-old',action='store_true',help='备份并完成迁移核对后删除旧版本表')
    args=parser.parse_args();main(check_only=args.check,prune_old=args.prune_old)
