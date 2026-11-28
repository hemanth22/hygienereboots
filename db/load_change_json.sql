-- =============================================================================
-- change_mgmt.load_change_json(jsonb)
--
-- Loads one API JSON document (DRAFT/SUBMITTED/APPROVED/SCHEDULED/IMPLEMENT
-- *Status.json shape) into:
--   change_ticket            (upsert: header + DETAILS)
--   change_impacted_country  (replaced with DETAILS.IMPACTED_COUNTRY)
--   change_status_history    (new STATUSHISTORY events appended, no duplicates)
--
-- Safe to re-run and to load snapshots in any order:
--   * the ticket header / countries are only overwritten when the incoming
--     UPDATEDAT is >= the stored updated_at (an older snapshot never
--     moves a ticket backwards, e.g. IMPLEMENT -> DRAFT);
--   * history events already stored (same event, from, to, changed_at) are skipped.
--
-- CHANGENUMBER missing/empty -> a new number is taken from change_number_seq.
-- Returns the change_number.
--
-- Install (after schema.sql):
--   psql "<aiven service uri>" -f db/load_change_json.sql
-- =============================================================================

CREATE OR REPLACE FUNCTION change_mgmt.load_change_json(p_doc jsonb)
RETURNS varchar
LANGUAGE plpgsql
AS $$
DECLARE
    d            jsonb := p_doc -> 'DETAILS';
    v_chg        varchar(10) := NULLIF(btrim(p_doc ->> 'CHANGENUMBER'), '');
    v_created    timestamptz := COALESCE((p_doc ->> 'CREATEDAT')::timestamptz, now());
    v_updated    timestamptz := COALESCE((p_doc ->> 'UPDATEDAT')::timestamptz, now());
    v_header_rows int;
    v_hist_rows   int;
BEGIN
    -- ---------------------------------------------------------------- validate
    IF p_doc IS NULL OR jsonb_typeof(p_doc) <> 'object' THEN
        RAISE EXCEPTION 'load_change_json: document must be a JSON object';
    END IF;
    IF d IS NULL OR jsonb_typeof(d) <> 'object' THEN
        RAISE EXCEPTION 'load_change_json: DETAILS object is missing';
    END IF;
    IF d ? 'IMPACTED_COUNTRY' AND jsonb_typeof(d -> 'IMPACTED_COUNTRY') <> 'array' THEN
        RAISE EXCEPTION 'load_change_json: DETAILS.IMPACTED_COUNTRY must be an array';
    END IF;
    IF p_doc ? 'STATUSHISTORY' AND jsonb_typeof(p_doc -> 'STATUSHISTORY') <> 'array' THEN
        RAISE EXCEPTION 'load_change_json: STATUSHISTORY must be an array';
    END IF;

    -- ------------------------------------------------------- change number
    IF v_chg IS NULL THEN
        v_chg := 'CHG' || lpad(nextval('change_mgmt.change_number_seq')::text, 7, '0');
    ELSIF v_chg ~ '^CHG[0-9]{7}$' THEN
        -- explicit number: keep the sequence ahead of it
        PERFORM setval('change_mgmt.change_number_seq',
                       GREATEST((SELECT last_value FROM change_mgmt.change_number_seq),
                                substring(v_chg FROM 4)::bigint));
    END IF;   -- a malformed number is rejected by ck_change_number_format

    -- ------------------------------------------------- 1. ticket header
    INSERT INTO change_mgmt.change_ticket AS t (
        change_number, change_event, created_at, updated_at,
        change_type1, change_type2, change_type3, change_category, change_impact,
        environment, status, change_summary, change_description,
        schedule_start_datetime, schedule_end_datetime,
        uat_signoff, regression_signoff, performance_signoff, rollback_signoff,
        uat_na_justification, regression_na_justification,
        performance_na_justification, rollback_na_justification,
        implementation_plan, post_implementation_validation_plan,
        rollback_plan, post_rollback_validation_plan
    ) VALUES (
        v_chg,
        COALESCE(NULLIF(p_doc ->> 'CHANGEEVENT', ''), 'CREATE'),
        v_created,
        v_updated,
        d ->> 'CHANGETYPE1',
        d ->> 'CHANGETYPE2',
        d ->> 'CHANGETYPE3',
        d ->> 'CHANGE_CATEGORY',
        d ->> 'CHANGEIMPACT',
        d ->> 'ENVIRONMENT',
        COALESCE(NULLIF(d ->> 'STATUS', ''), 'DRAFT'),
        d ->> 'CHANGESUMMARY',
        d ->> 'CHANGEDESCRIPTION',
        NULLIF(d ->> 'SCHEDULESTARTDATETIME', '')::timestamptz,
        NULLIF(d ->> 'SCHEDULEENDDATETIME',   '')::timestamptz,
        d ->> 'UATSIGNOFF',
        d ->> 'REGRESSIONSIGNOFF',
        d ->> 'PERFORMANCESIGNOFF',
        d ->> 'ROLLBACKSIGNOFF',
        NULLIF(btrim(d ->> 'UATNAJUSTIFICATION'),         ''),
        NULLIF(btrim(d ->> 'REGRESSIONNAJUSTIFICATION'),  ''),
        NULLIF(btrim(d ->> 'PERFORMANCENAJUSTIFICATION'), ''),
        NULLIF(btrim(d ->> 'ROLLBACKNAJUSTIFICATION'),    ''),
        d ->> 'IMPLEMENTATIONPLAN',
        d ->> 'POSTIMPLEMENTATIONVALIDATIONPLAN',
        d ->> 'ROLLBACKPLAN',
        d ->> 'POSTROLLBACKVALIDATIONPLAN'
    )
    ON CONFLICT (change_number) DO UPDATE SET
        -- created_at / change_event are kept from the first load
        updated_at                          = EXCLUDED.updated_at,
        change_type1                        = EXCLUDED.change_type1,
        change_type2                        = EXCLUDED.change_type2,
        change_type3                        = EXCLUDED.change_type3,
        change_category                     = EXCLUDED.change_category,
        change_impact                       = EXCLUDED.change_impact,
        environment                         = EXCLUDED.environment,
        status                              = EXCLUDED.status,
        change_summary                      = EXCLUDED.change_summary,
        change_description                  = EXCLUDED.change_description,
        schedule_start_datetime             = EXCLUDED.schedule_start_datetime,
        schedule_end_datetime               = EXCLUDED.schedule_end_datetime,
        uat_signoff                         = EXCLUDED.uat_signoff,
        regression_signoff                  = EXCLUDED.regression_signoff,
        performance_signoff                 = EXCLUDED.performance_signoff,
        rollback_signoff                    = EXCLUDED.rollback_signoff,
        uat_na_justification                = EXCLUDED.uat_na_justification,
        regression_na_justification         = EXCLUDED.regression_na_justification,
        performance_na_justification        = EXCLUDED.performance_na_justification,
        rollback_na_justification           = EXCLUDED.rollback_na_justification,
        implementation_plan                 = EXCLUDED.implementation_plan,
        post_implementation_validation_plan = EXCLUDED.post_implementation_validation_plan,
        rollback_plan                       = EXCLUDED.rollback_plan,
        post_rollback_validation_plan       = EXCLUDED.post_rollback_validation_plan
    WHERE t.updated_at <= EXCLUDED.updated_at;   -- never apply an older snapshot

    GET DIAGNOSTICS v_header_rows = ROW_COUNT;

    -- --------------------------------------------- 2. impacted countries
    IF v_header_rows = 1 THEN
        DELETE FROM change_mgmt.change_impacted_country WHERE change_number = v_chg;

        INSERT INTO change_mgmt.change_impacted_country (change_number, country)
        SELECT DISTINCT v_chg, btrim(c)
          FROM jsonb_array_elements_text(COALESCE(d -> 'IMPACTED_COUNTRY', '[]'::jsonb)) AS c
         WHERE btrim(c) <> '';
    ELSE
        RAISE NOTICE 'load_change_json: % snapshot (UPDATEDAT %) is older than stored ticket; header and countries left unchanged',
                     v_chg, v_updated;
    END IF;

    -- ------------------------------------------------ 3. status history
    INSERT INTO change_mgmt.change_status_history
           (change_number, change_event, from_status, to_status, comment, changed_at)
    SELECT v_chg,
           h.e ->> 'CHANGEEVENT',
           NULLIF(h.e ->> 'FROMSTATUS', ''),
           h.e ->> 'TOSTATUS',
           NULLIF(h.e ->> 'COMMENT', ''),
           (h.e ->> 'CHANGEDAT')::timestamptz
      FROM jsonb_array_elements(COALESCE(p_doc -> 'STATUSHISTORY', '[]'::jsonb))
           WITH ORDINALITY AS h(e, ord)
     WHERE NOT EXISTS (
           SELECT 1
             FROM change_mgmt.change_status_history x
            WHERE x.change_number = v_chg
              AND x.change_event  = h.e ->> 'CHANGEEVENT'
              AND x.from_status IS NOT DISTINCT FROM NULLIF(h.e ->> 'FROMSTATUS', '')
              AND x.to_status     = h.e ->> 'TOSTATUS'
              AND x.changed_at    = (h.e ->> 'CHANGEDAT')::timestamptz)
     ORDER BY (h.e ->> 'CHANGEDAT')::timestamptz, h.ord;

    GET DIAGNOSTICS v_hist_rows = ROW_COUNT;

    RAISE NOTICE 'load_change_json: % status=% header_applied=% new_history_rows=%',
                 v_chg, d ->> 'STATUS', (v_header_rows = 1), v_hist_rows;

    RETURN v_chg;
END;
$$;

COMMENT ON FUNCTION change_mgmt.load_change_json(jsonb) IS
    'Upserts one change-ticket API JSON document into change_ticket, change_impacted_country and change_status_history. Idempotent; older snapshots do not overwrite newer ones.';
