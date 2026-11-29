# Change Management API

A small FastAPI service for creating change tickets and moving them through an approval workflow. Allowed field values and status transitions are not hard-coded: they are read from [changestatic.json](changestatic.json) at startup.

## Project layout

| File | Purpose |
| --- | --- |
| [main.py](main.py) | The API: request validation, ticket store, endpoints |
| [postgres.py](postgres.py) | PostgreSQL connection pool and the queries that save and load tickets (tables from [db/schema.sql](db/schema.sql)) |
| [changestatic.json](changestatic.json) | Dropdown values for each field and the status transition table |
| [createchange.ps1](createchange.ps1) | Sample PowerShell client that creates a change |
| [getchange.ps1](getchange.ps1) | Sample PowerShell client that fetches a change and walks it from DRAFT to IMPLEMENT |
| [requirements.txt](requirements.txt) | Python dependencies |

## Requirements

- Python 3.10 or later (developed on 3.14)
- The packages in `requirements.txt`: FastAPI, Pydantic v2, Uvicorn

## Setup and run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

python -m uvicorn main:app --reload
```

You can also start it with `python main.py`, which serves on `127.0.0.1:8000` without auto-reload.

Once it is running:

- Interactive API docs: http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/health

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| GET | `/health` | Returns `{"status": "ok"}` |
| GET | `/changes/options` | All allowed values for every dropdown field |
| GET | `/changes/options/{field}` | Allowed values for one field, e.g. `/changes/options/environment` |
| POST | `/changes` | Create a change ticket (returns 201) |
| GET | `/changes` | List tickets; optional filters `?status=DRAFT&environment=PRODUCTION` |
| GET | `/changes/{change_number}` | Get one ticket, e.g. `CHG0000001` |
| PATCH | `/changes/{change_number}/status` | Move a ticket to a new status |
| GET | `/changes/{change_number}/transitions` | Current status and the statuses it can move to next |
| POST | `/sync` | Manually copy all tickets from PostgreSQL to Redis and MongoDB (200 ok, 502 if any target failed) |
| POST | `/sync/redis` | Manually copy all tickets from PostgreSQL to Redis |
| POST | `/sync/mongodb` | Manually copy all tickets from PostgreSQL to MongoDB |
| GET | `/check` | Verify the Redis and MongoDB cache databases both exist |
| GET | `/check/redis` | Verify Redis is reachable and the `changeslist` hash exists (returns its field count, plus the hash as stored in `raw`) |
| GET | `/check/mongodb` | Verify MongoDB is reachable and the `changeslist` database and collection exist (returns the document count, plus the documents as stored in `raw`) |

The `/check` endpoints return 200 when the database exists, 404 when the server is reachable but the database, collection or key is missing, and 503 when the server cannot be reached or its env vars are not set. `/check` returns the worst of the two.

## Creating a change

Request keys use the upper-case names from `changestatic.json`. Snake_case names (for example `change_type1`) are also accepted.

```json
{
  "CHANGETYPE1": "NORMAL",
  "CHANGETYPE2": "BAU",
  "CHANGETYPE3": "MAINTENENACE",
  "CHANGE_CATEGORY": "INFRASTRUCTURE",
  "CHANGEIMPACT": "LOW",
  "CHANGESUMMARY": "Automated hygiene server reboots",
  "CHANGEDESCRIPTION": "Reboot servers not restarted for more than 120 days",
  "UATSIGNOFF": "NO",
  "REGRESSIONSIGNOFF": "NO",
  "PERFORMANCESIGNOFF": "NO",
  "ROLLBACKSIGNOFF": "NO",
  "UATNAJUSTIFICATION": "Restart Servers/Services",
  "REGRESSIONNAJUSTIFICATION": "Restart Servers/Services",
  "PERFORMANCENAJUSTIFICATION": "Restart Servers/Services",
  "ROLLBACKNAJUSTIFICATION": "Restart Servers/Services",
  "IMPLEMENTATIONPLAN": "Reboot the listed servers",
  "POSTIMPLEMENTATIONVALIDATIONPLAN": "Check servers are reachable and uptime has reset",
  "ROLLBACKPLAN": "NA",
  "POSTROLLBACKVALIDATIONPLAN": "NA",
  "IMPACTED_COUNTRY": ["UNITED KINGDOM"],
  "ENVIRONMENT": "PRODUCTION",
  "STATUS": "DRAFT"
}
```

Validation rules:

- Every choice field must match a value in `changestatic.json`. Matching ignores case, and the stored value uses the canonical spelling from the JSON.
- `CHANGESUMMARY` is 1 to 200 characters. The description and all four plan fields must be non-empty.
- `IMPACTED_COUNTRY` needs at least one country; duplicates are removed.
- For each sign-off (`UAT`, `REGRESSION`, `PERFORMANCE`, `ROLLBACK`):
  - `NO` requires the matching `...NAJUSTIFICATION` field, chosen from its allowed list.
  - `YES` requires that justification field to be left empty.
- A new ticket can only start as `DRAFT` (the default) or `SUBMITTED`.
- Fields not defined in the model, such as `SERVERLIST`, are ignored and not stored.

Ticket numbers are assigned in sequence: `CHG0000001`, `CHG0000002`, and so on.

## Status workflow

Status changes must follow the `TRANSITIONS` table in `changestatic.json`:

```
DRAFT      -> SUBMITTED
SUBMITTED  -> APPROVED | REJECTED | CANCELLED
APPROVED   -> SCHEDULED
SCHEDULED  -> IMPLEMENT
IMPLEMENT  -> CLOSED | HOLD | REJECTED | CANCELLED
HOLD, CLOSED, REJECTED, CANCELLED -> (final, no further moves)
```

Example:

```powershell
Invoke-RestMethod -Method Patch -Uri http://127.0.0.1:8000/changes/CHG0000001/status `
  -ContentType 'application/json' -Body '{"STATUS": "SUBMITTED", "COMMENT": "Ready for review"}'
```

An invalid move returns `409 Conflict` with the current status and the allowed next statuses. Every create and status change is recorded in the ticket's `STATUSHISTORY`.

## Sample scripts

With the API running:

```powershell
# Create a change
.\createchange.ps1

# Fetch it and move it DRAFT -> SUBMITTED -> APPROVED -> SCHEDULED -> IMPLEMENT
.\getchange.ps1 CHG0000001
```

`getchange.ps1` takes an optional `-BaseUrl` (default `http://127.0.0.1:8000`).

## Changing allowed values

Edit `changestatic.json` and restart the server. On startup the app checks that every status named in `TRANSITIONS` also appears in the `STATUS` list, and refuses to start if one does not.

## Limitations

- Tickets are held in memory, so they are lost when the server restarts. The `ChangeStore` class in `main.py` is the place to swap in a database.
- There is no authentication or authorisation.
