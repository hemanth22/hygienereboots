-- =============================================================================
-- Change Management schema for Aiven for PostgreSQL
-- Derived from the API's JSON output (DRAFT/SUBMITTED/APPROVED/SCHEDULED/
-- IMPLEMENT *Status.json) and the allowed values in changestatic.json.
--
-- JSON shape -> tables
--   top level + DETAILS          -> change_mgmt.change_ticket          (1 row per ticket)
--   DETAILS.IMPACTED_COUNTRY[]   -> change_mgmt.change_impacted_country (1 row per country)
--   STATUSHISTORY[]              -> change_mgmt.change_status_history   (1 row per event)
--
-- Run (Aiven requires SSL):
--   psql "postgres://avnadmin:<password>@<host>:<port>/defaultdb?sslmode=require" -f db/schema.sql
-- =============================================================================

BEGIN;

CREATE SCHEMA IF NOT EXISTS change_mgmt;
SET search_path TO change_mgmt;

-- CHG0000001, CHG0000002, ... (same format main.py generates)
CREATE SEQUENCE IF NOT EXISTS change_number_seq START 1;

-- -----------------------------------------------------------------------------
-- 1. Ticket header + DETAILS
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS change_ticket (
    change_number                       VARCHAR(10)   PRIMARY KEY
                                        DEFAULT 'CHG' || lpad(nextval('change_mgmt.change_number_seq')::text, 7, '0'),
    change_event                        VARCHAR(20)   NOT NULL DEFAULT 'CREATE',   -- CHANGEEVENT (always CREATE at ticket level)
    created_at                          TIMESTAMPTZ   NOT NULL DEFAULT now(),       -- CREATEDAT
    updated_at                          TIMESTAMPTZ   NOT NULL DEFAULT now(),       -- UPDATEDAT

    -- DETAILS: classification (allowed values live in changestatic.json, validated by the API)
    change_type1                        VARCHAR(30)   NOT NULL,   -- CHANGETYPE1
    change_type2                        VARCHAR(30)   NOT NULL,   -- CHANGETYPE2
    change_type3                        VARCHAR(30)   NOT NULL,   -- CHANGETYPE3
    change_category                     VARCHAR(30)   NOT NULL,   -- CHANGE_CATEGORY
    change_impact                       VARCHAR(10)   NOT NULL,   -- CHANGEIMPACT
    environment                         VARCHAR(20)   NOT NULL,   -- ENVIRONMENT
    status                              VARCHAR(20)   NOT NULL DEFAULT 'DRAFT',  -- STATUS (current)

    -- DETAILS: description
    change_summary                      VARCHAR(200)  NOT NULL,   -- CHANGESUMMARY
    change_description                  TEXT          NOT NULL,   -- CHANGEDESCRIPTION

    -- DETAILS: schedule (defined in changestatic.json, not yet in API output; needed for Phase 4)
    schedule_start_datetime             TIMESTAMPTZ,              -- SCHEDULESTARTDATETIME
    schedule_end_datetime               TIMESTAMPTZ,              -- SCHEDULEENDDATETIME

    -- DETAILS: sign-offs and N/A justifications
    uat_signoff                         VARCHAR(3)    NOT NULL,   -- UATSIGNOFF
    regression_signoff                  VARCHAR(3)    NOT NULL,   -- REGRESSIONSIGNOFF
    performance_signoff                 VARCHAR(3)    NOT NULL,   -- PERFORMANCESIGNOFF
    rollback_signoff                    VARCHAR(3)    NOT NULL,   -- ROLLBACKSIGNOFF
    uat_na_justification                VARCHAR(100),             -- UATNAJUSTIFICATION
    regression_na_justification         VARCHAR(100),             -- REGRESSIONNAJUSTIFICATION
    performance_na_justification        VARCHAR(100),             -- PERFORMANCENAJUSTIFICATION
    rollback_na_justification           VARCHAR(100),             -- ROLLBACKNAJUSTIFICATION

    -- DETAILS: plans
    implementation_plan                 TEXT          NOT NULL,   -- IMPLEMENTATIONPLAN
    post_implementation_validation_plan TEXT          NOT NULL,   -- POSTIMPLEMENTATIONVALIDATIONPLAN
    rollback_plan                       TEXT          NOT NULL,   -- ROLLBACKPLAN
    post_rollback_validation_plan       TEXT          NOT NULL,   -- POSTROLLBACKVALIDATIONPLAN

    CONSTRAINT ck_change_number_format CHECK (change_number ~ '^CHG[0-9]{7}$'),
    CONSTRAINT ck_change_summary_len   CHECK (length(btrim(change_summary)) >= 1),
    CONSTRAINT ck_status CHECK (status IN
        ('DRAFT','SUBMITTED','APPROVED','SCHEDULED','IMPLEMENT','HOLD','REJECTED','CANCELLED','CLOSED')),
    CONSTRAINT ck_signoff_values CHECK (
        uat_signoff         IN ('YES','NO') AND
        regression_signoff  IN ('YES','NO') AND
        performance_signoff IN ('YES','NO') AND
        rollback_signoff    IN ('YES','NO')),
    -- Same rule as main.py: NO -> justification required, YES -> justification must be empty
    CONSTRAINT ck_uat_justification         CHECK ((uat_signoff = 'NO')         = (uat_na_justification IS NOT NULL)),
    CONSTRAINT ck_regression_justification  CHECK ((regression_signoff = 'NO')  = (regression_na_justification IS NOT NULL)),
    CONSTRAINT ck_performance_justification CHECK ((performance_signoff = 'NO') = (performance_na_justification IS NOT NULL)),
    CONSTRAINT ck_rollback_justification    CHECK ((rollback_signoff = 'NO')    = (rollback_na_justification IS NOT NULL)),
    CONSTRAINT ck_schedule_window CHECK (
        schedule_end_datetime IS NULL OR schedule_start_datetime IS NULL
        OR schedule_end_datetime > schedule_start_datetime),
    CONSTRAINT ck_updated_after_created CHECK (updated_at >= created_at)
);

CREATE INDEX IF NOT EXISTS ix_change_ticket_status      ON change_ticket (status);
CREATE INDEX IF NOT EXISTS ix_change_ticket_environment ON change_ticket (environment);
CREATE INDEX IF NOT EXISTS ix_change_ticket_sched_start ON change_ticket (schedule_start_datetime)
    WHERE status = 'SCHEDULED';

-- -----------------------------------------------------------------------------
-- 2. DETAILS.IMPACTED_COUNTRY (array -> child table)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS change_impacted_country (
    change_number VARCHAR(10) NOT NULL REFERENCES change_ticket (change_number) ON DELETE CASCADE,
    country       VARCHAR(50) NOT NULL,
    PRIMARY KEY (change_number, country)
);

CREATE INDEX IF NOT EXISTS ix_impacted_country_country ON change_impacted_country (country);

-- -----------------------------------------------------------------------------
-- 3. STATUSHISTORY (array -> append-only audit table)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS change_status_history (
    history_id    BIGINT        GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    change_number VARCHAR(10)   NOT NULL REFERENCES change_ticket (change_number) ON DELETE CASCADE,
    change_event  VARCHAR(20)   NOT NULL,   -- CHANGEEVENT: CREATE | STATUS_UPDATE
    from_status   VARCHAR(20),              -- FROMSTATUS (NULL only on CREATE)
    to_status     VARCHAR(20)   NOT NULL,   -- TOSTATUS
    comment       VARCHAR(1000),            -- COMMENT
    changed_at    TIMESTAMPTZ   NOT NULL DEFAULT now(),  -- CHANGEDAT

    CONSTRAINT ck_history_event CHECK (change_event IN ('CREATE','STATUS_UPDATE')),
    CONSTRAINT ck_history_from_null_on_create CHECK ((change_event = 'CREATE') = (from_status IS NULL))
);

CREATE INDEX IF NOT EXISTS ix_status_history_change ON change_status_history (change_number, changed_at, history_id);

-- -----------------------------------------------------------------------------
-- 4. View that rebuilds the exact JSON the API returns (for checks / caching)
--    json_build_object (not jsonb) keeps the key order of the API output.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_change_ticket_json AS
SELECT
    t.change_number,
    json_build_object(
        'CHANGENUMBER', t.change_number,
        'CHANGEEVENT',  t.change_event,
        'CREATEDAT',    to_char(t.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'UPDATEDAT',    to_char(t.updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'DETAILS', json_strip_nulls(json_build_object(
            'CHANGETYPE1',                      t.change_type1,
            'CHANGETYPE2',                      t.change_type2,
            'CHANGETYPE3',                      t.change_type3,
            'CHANGE_CATEGORY',                  t.change_category,
            'CHANGEIMPACT',                     t.change_impact,
            'CHANGESUMMARY',                    t.change_summary,
            'CHANGEDESCRIPTION',                t.change_description,
            'SCHEDULESTARTDATETIME',            to_char(t.schedule_start_datetime AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS'),
            'SCHEDULEENDDATETIME',              to_char(t.schedule_end_datetime   AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS'),
            'UATSIGNOFF',                      t.uat_signoff,
            'REGRESSIONSIGNOFF',                t.regression_signoff,
            'PERFORMANCESIGNOFF',               t.performance_signoff,
            'ROLLBACKSIGNOFF',                  t.rollback_signoff,
            'UATNAJUSTIFICATION',               t.uat_na_justification,
            'REGRESSIONNAJUSTIFICATION',        t.regression_na_justification,
            'PERFORMANCENAJUSTIFICATION',       t.performance_na_justification,
            'ROLLBACKNAJUSTIFICATION',          t.rollback_na_justification,
            'IMPLEMENTATIONPLAN',               t.implementation_plan,
            'POSTIMPLEMENTATIONVALIDATIONPLAN', t.post_implementation_validation_plan,
            'ROLLBACKPLAN',                     t.rollback_plan,
            'POSTROLLBACKVALIDATIONPLAN',       t.post_rollback_validation_plan,
            'IMPACTED_COUNTRY', COALESCE(
                (SELECT json_agg(c.country ORDER BY c.country)
                   FROM change_impacted_country c
                  WHERE c.change_number = t.change_number), '[]'::json),
            'ENVIRONMENT',                      t.environment,
            'STATUS',                           t.status
        )),
        'STATUSHISTORY', COALESCE(
            (SELECT json_agg(json_build_object(
                        'CHANGEEVENT', h.change_event,
                        'FROMSTATUS',  h.from_status,
                        'TOSTATUS',    h.to_status,
                        'COMMENT',     h.comment,
                        'CHANGEDAT',   to_char(h.changed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))
                    ORDER BY h.changed_at, h.history_id)
               FROM change_status_history h
              WHERE h.change_number = t.change_number), '[]'::json)
    ) AS ticket_json
FROM change_ticket t;

COMMIT;
