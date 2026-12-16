-- Sprint 03 addendum: persist event-time task revision for SSE frames (07_DB §8)

ALTER TABLE task_events ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
