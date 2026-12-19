-- SPDX-License-Identifier: Apache-2.0
-- Copyright 2026 Andexor Network, Inc.
-- Author: Ed Jenkins <ed@andexor.net>

-- One row per contact_us row once Andexor Carmen has been tried: the outcome of the hand-off,
-- and when a failed one is retried next. IF NOT EXISTS because an early revision of this change
-- created the table at runtime on the preview database; the definition there is identical.
CREATE TABLE IF NOT EXISTS carmen_handoff (
  contact_id INTEGER PRIMARY KEY REFERENCES contact_us(id),
  status TEXT NOT NULL,
  attempts INTEGER NOT NULL,
  next_attempt_at TEXT,
  last_error TEXT,
  updated_at TEXT NOT NULL
);
