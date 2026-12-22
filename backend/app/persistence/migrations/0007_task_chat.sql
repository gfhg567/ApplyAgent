-- Link AI assistant conversations to a specific application task (per-job agent chat)
ALTER TABLE chat_conversations ADD COLUMN task_id TEXT;

CREATE INDEX IF NOT EXISTS idx_chat_conversations_task
    ON chat_conversations(task_id, updated_at);
