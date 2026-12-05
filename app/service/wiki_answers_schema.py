"""回答专题治理表结构。"""
SAVED_ANSWERS_SCHEMA = """CREATE TABLE IF NOT EXISTS wiki_saved_answers (
id CHAR(32) PRIMARY KEY, space_id VARCHAR(128) NOT NULL,
creator VARCHAR(64) NOT NULL, title VARCHAR(255) NOT NULL,
question TEXT NOT NULL, answer MEDIUMTEXT NOT NULL, dependencies JSON NOT NULL,
run_id VARCHAR(120) NOT NULL, release_id CHAR(32) NOT NULL,
status VARCHAR(16) NOT NULL DEFAULT 'draft', reviewer VARCHAR(64) NULL,
created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
INDEX ix_saved_answers_space (space_id,status))
CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
