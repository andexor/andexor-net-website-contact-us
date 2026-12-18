-- SPDX-License-Identifier: Apache-2.0
-- Copyright 2026 Andexor Network, Inc.
-- Author: Ed Jenkins <ed@andexor.net>

CREATE TABLE IF NOT EXISTS contact_us (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT,
  email TEXT,
  phone TEXT,
  website TEXT,
  help TEXT,
  source_path TEXT,
  received_at TEXT NOT NULL,
  client_ip TEXT,
  country TEXT,
  user_agent TEXT,
  referer TEXT,
  ray_id TEXT
);

-- One row per contact_us row once Andexor Carmen has been tried. The Worker also creates
-- this table on first use if it is missing, so a deploy needs no manual migration.
CREATE TABLE IF NOT EXISTS carmen_handoff (
  contact_id INTEGER PRIMARY KEY REFERENCES contact_us(id),
  status TEXT NOT NULL,
  attempts INTEGER NOT NULL,
  next_attempt_at TEXT,
  last_error TEXT,
  updated_at TEXT NOT NULL
);
