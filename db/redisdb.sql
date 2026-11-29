SELECT COALESCE(
    jsonb_object_agg(
        change_number,
        ticket_json::jsonb
    ),
    '{}'::jsonb
) AS redisdb_json
FROM change_mgmt.v_change_ticket_json;