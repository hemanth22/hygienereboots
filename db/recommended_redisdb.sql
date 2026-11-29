SELECT
    'changeslist' AS redis_key,
    change_number AS redis_field,
    ticket_json::jsonb::text AS redis_value
FROM change_mgmt.v_change_ticket_json
ORDER BY change_number;