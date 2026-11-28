-- Loads CHG0000001 exactly as captured in IMPLEMENTStatus.json (full history
-- DRAFT -> SUBMITTED -> APPROVED -> SCHEDULED -> IMPLEMENT).
-- Run after schema.sql:
--   psql "<aiven service uri>" -f db/seed_chg0000001.sql

BEGIN;
SET search_path TO change_mgmt;

INSERT INTO change_ticket (
    change_number, change_event, created_at, updated_at,
    change_type1, change_type2, change_type3, change_category, change_impact,
    environment, status, change_summary, change_description,
    uat_signoff, regression_signoff, performance_signoff, rollback_signoff,
    uat_na_justification, regression_na_justification,
    performance_na_justification, rollback_na_justification,
    implementation_plan, post_implementation_validation_plan,
    rollback_plan, post_rollback_validation_plan
) VALUES (
    'CHG0000001', 'CREATE', '2026-11-28T13:27:09.275953Z', '2026-11-28T13:33:29.610122Z',
    'NORMAL', 'BAU', 'MAINTENENACE', 'INFRASTRUCTURE', 'LOW',
    'PRODUCTION', 'IMPLEMENT',
    'Automated hygiene server reboots change',
    'Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days',
    'NO', 'NO', 'NO', 'NO',
    'Restart Servers/Services', 'Restart Servers/Services',
    'Restart Servers/Services', 'Restart Servers/Services',
    'Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days',
    'Once reboot is completed check servers are reachable and check uptime -s and ensure netprobes are up',
    'NA', 'NA'
);

INSERT INTO change_impacted_country (change_number, country)
VALUES ('CHG0000001', 'UNITED KINGDOM');

INSERT INTO change_status_history (change_number, change_event, from_status, to_status, comment, changed_at) VALUES
    ('CHG0000001', 'CREATE',        NULL,        'DRAFT',     NULL,                                             '2026-11-28T13:27:09.275953Z'),
    ('CHG0000001', 'STATUS_UPDATE', 'DRAFT',     'SUBMITTED', 'Ready for review',                               '2026-11-28T13:29:37.047470Z'),
    ('CHG0000001', 'STATUS_UPDATE', 'SUBMITTED', 'APPROVED',  'Approved Changes',                               '2026-11-28T13:31:38.379272Z'),
    ('CHG0000001', 'STATUS_UPDATE', 'APPROVED',  'SCHEDULED', 'Post Approval System moved to Scheduled status', '2026-11-28T13:32:34.167856Z'),
    ('CHG0000001', 'STATUS_UPDATE', 'SCHEDULED', 'IMPLEMENT', 'Change request available for implementation',    '2026-11-28T13:33:29.610122Z');

-- Explicit change_number above bypassed the sequence; move it past existing rows
SELECT setval('change_number_seq',
              (SELECT max(substring(change_number FROM 4)::bigint) FROM change_ticket));

COMMIT;

-- Check: should match IMPLEMENTStatus.json
-- SELECT ticket_json FROM change_mgmt.v_change_ticket_json WHERE change_number = 'CHG0000001';
