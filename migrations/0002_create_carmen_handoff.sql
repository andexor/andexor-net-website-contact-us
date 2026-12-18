-- SPDX-License-Identifier: Apache-2.0
-- Copyright 2026 Andexor Network, Inc.
-- Author: Ed Jenkins <ed@andexor.net>

-- One row per contact_us row once Andexor Carmen has been tried: the outcome of the hand-off,
-- and when a failed one is retried next.
CREATE TABLE carmen_handoff (
  contact_id INTEGER PRIMARY KEY REFERENCES contact_us(id),
  status TEXT NOT NULL,
  attempts INTEGER NOT NULL,
  next_attempt_at TEXT,
  last_error TEXT,
  updated_at TEXT NOT NULL
);
