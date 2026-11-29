## Phase 1

Save database to postgresql database using pgplsql -> Completed

## Phase 2

Update data from database to redis lab and mongodb atlas using postgresql triggers and functions -> Completed

## Phase 3

For table: hygienereboot_schedular.schedular

input:

```json
{
    "change_number": "CHG0000001",
    "change_scheduleat": "2024-06-01T10:00:00"
}
```

output: 

```json
{
    "change_number": "CHG0000005",
    "change_status": "DRAFT",
    "change_window": "2026-12-03T20:30:00",
    "change_scheduleat": "2026-12-03T20:30:00",
    "status": "TASK_SCHEDULED",
    "schedular_id": 1
}
```

### STATUS: TASK_SCHEDULED -> TASK_IN_PROGRESS -> TASK_COMPLETED
### STATUS: TASK_SCHEDULED -> TASK_IN_PROGRESS -> TASK_FAILED

## Phase 4

Create PGPLSQL function to get below colums from table: change_mgmt.change_ticket

change_number,
change_status,
schedule_start_datetime

and insert into table: hygienereboot_schedular.schedular

in below format

```json
{
    "change_number": "CHG0000005",
    "change_status": "DRAFT",
    "change_window": "2026-12-03T20:30:00",
    "change_scheduleat": "2026-12-03T20:30:00",
    "status": "TASK_SCHEDULED",
    "schedular_id": 1
}
```

### Phase 5 Create APscheduler job to run the above function every 1 minutes 

Create APscheduler job to run the above function every 1 minutes
When date and time is matched to with hygienereboot_schedular.schedular.change_scheduleat
then validate if change_number in table: change_mgmt.change_ticket is in status: "IMPLEMENT" then update the status in table: hygienereboot_schedular.schedular to "TASK_IN_PROGRESS" and trigger ADO webhook

if change_number in table: change_mgmt.change_ticket is not in status: "IMPLEMENT" then update the status in table: hygienereboot_schedular.schedular to "TASK_FAILED" and DO NOT trigger ADO webhook

