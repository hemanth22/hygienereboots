-- Loads the five *Status.json snapshots through change_mgmt.load_change_json().
-- Run from the repo root (file paths below are relative), after load_change_json.sql:
--
--   psql "<aiven service uri>" -f db/load_status_files.sql
--
-- psql's backtick runs a shell command: `type` is for Windows (cmd.exe).
-- On Linux/macOS replace `type` with `cat`.

\set ON_ERROR_STOP on

\set j_draft     `type DRAFTStatus.json`
\set j_submitted `type SUBMMITEDStatus.json`
\set j_approved  `type APPROVEDStatus.json`
\set j_scheduled `type SCHEDULEDStatus.json`
\set j_implement `type IMPLEMENTStatus.json`

BEGIN;
SELECT change_mgmt.load_change_json(:'j_draft'::jsonb)     AS draft;
SELECT change_mgmt.load_change_json(:'j_submitted'::jsonb) AS submitted;
SELECT change_mgmt.load_change_json(:'j_approved'::jsonb)  AS approved;
SELECT change_mgmt.load_change_json(:'j_scheduled'::jsonb) AS scheduled;
SELECT change_mgmt.load_change_json(:'j_implement'::jsonb) AS implement;
COMMIT;

-- Check
SELECT change_number, status, updated_at FROM change_mgmt.change_ticket ORDER BY change_number;
SELECT change_number, change_event, from_status, to_status, comment, changed_at
  FROM change_mgmt.change_status_history
 ORDER BY change_number, changed_at, history_id;
