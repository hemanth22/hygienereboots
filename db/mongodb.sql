SELECT COALESCE(
    jsonb_agg(
        ticket_json::jsonb ||
        jsonb_build_object('_id', change_number)
        ORDER BY change_number
    ),
    '[]'::jsonb
) AS mongodb_json
FROM change_mgmt.v_change_ticket_json;