"""
Change Management API - change ticket creation driven by changestatic.json.

Tickets are stored in PostgreSQL (see postgres.py and db/schema.sql).
After every create / status change (and once at startup) PostgreSQL is copied
to Redis (redislabs.py) and MongoDB (mongodbatlas.py) in parallel, in the background.
Extra env vars: redis_host / redis_port / redis_username / redis_password, MONGODB_CLOUD

Run:
    python -m pip install -r requirements.txt
    psql "<connection uri>" -f db/schema.sql        # once
    set postgres_host / postgres_port / postgres_db / postgres_user / postgres_password
    python -m uvicorn main:app --reload

Docs: http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Optional

from fastapi import BackgroundTasks, Body, FastAPI, HTTPException, Query, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    WithJsonSchema,
    model_validator,
)

import mongodbatlas
import postgres as db
import redislabs

# --------------------------------------------------------------------------- #
# Logging
#   LOG_LEVEL env var: DEBUG | INFO (default) | WARNING | ERROR
#   Every line carries the request id (also returned as the X-Request-ID header),
#   so all log lines for one API call can be found with a single search.
# --------------------------------------------------------------------------- #
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
REQUEST_ID_HEADER = "X-Request-ID"
_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id.get()
        return True


logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s - %(levelname)s - %(name)s - [%(request_id)s] - %(message)s",
)
for _handler in logging.getLogger().handlers:
    _handler.addFilter(_RequestIdFilter())

logger = logging.getLogger("change_api")

# --------------------------------------------------------------------------- #
# Static data
# --------------------------------------------------------------------------- #
STATIC_FILE = Path(__file__).with_name("changestatic.json")


def load_static(path: Path = STATIC_FILE) -> dict[str, Any]:
    logger.info("Loading static config from %s", path)
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        logger.exception("Failed to load static config %s", path)
        raise


_RAW_STATIC = load_static()
STATIC: dict[str, Any] = _RAW_STATIC["changecreate"]
STATUS_STATIC: dict[str, Any] = _RAW_STATIC["changestatus"]
TRANSITIONS: dict[str, list[str]] = STATUS_STATIC["TRANSITIONS"]

# Fail fast if the JSON's transition table references unknown statuses
_unknown = {
    s for src, dsts in TRANSITIONS.items() for s in [src, *dsts]
} - set(STATIC["STATUS"])
if _unknown:
    logger.critical("changestatic.json TRANSITIONS uses unknown statuses: %s", sorted(_unknown))
    raise RuntimeError(f"changestatic.json TRANSITIONS uses unknown statuses: {sorted(_unknown)}")

logger.info(
    "Static config loaded: %d statuses, %d transition sources, %d option fields",
    len(STATIC["STATUS"]),
    len(TRANSITIONS),
    sum(isinstance(v, list) for v in STATIC.values()),
)
logger.debug("Status transitions: %s", TRANSITIONS)

# Sign-off field -> the N/A justification field required when sign-off is "NO"
SIGNOFF_JUSTIFICATION = {
    "UATSIGNOFF": "UATNAJUSTIFICATION",
    "REGRESSIONSIGNOFF": "REGRESSIONNAJUSTIFICATION",
    "PERFORMANCESIGNOFF": "PERFORMANCENAJUSTIFICATION",
    "ROLLBACKSIGNOFF": "ROLLBACKNAJUSTIFICATION",
}

# Single-choice fields validated against the static lists
CHOICE_FIELDS = [
    "CHANGETYPE1",
    "CHANGETYPE2",
    "CHANGETYPE3",
    "CHANGE_CATEGORY",
    "CHANGEIMPACT",
    "ENVIRONMENT",
    "STATUS",
    *SIGNOFF_JUSTIFICATION.keys(),
]

# A new ticket may only start life in one of these states
CREATE_ALLOWED_STATUS = {"DRAFT", "SUBMITTED"}


# --------------------------------------------------------------------------- #
# Schedule datetimes: exactly "YYYY-MM-DDTHH:MM:SS", taken as UTC
# --------------------------------------------------------------------------- #
SCHEDULE_FORMAT = "%Y-%m-%dT%H:%M:%S"
SCHEDULE_FORMAT_LABEL = "YYYY-MM-DDTHH:MM:SS"


def _parse_schedule(value: Any) -> Any:
    if value is None or isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValueError(f"must be a string in {SCHEDULE_FORMAT_LABEL} format")
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, SCHEDULE_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError(
            f"'{value}' must be in {SCHEDULE_FORMAT_LABEL} format, e.g. 2026-12-03T08:30:00"
        ) from None


ScheduleDateTime = Annotated[
    datetime,
    BeforeValidator(_parse_schedule),
    PlainSerializer(lambda dt: dt.astimezone(timezone.utc).strftime(SCHEDULE_FORMAT), when_used="json"),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$",
            "description": f"{SCHEDULE_FORMAT_LABEL} (UTC)",
            "example": "2026-12-03T08:30:00",
        }
    ),
]

# Example request body shown in /docs
CHANGE_CREATE_EXAMPLE: dict[str, Any] = {
    "CHANGETYPE1": "NORMAL",
    "CHANGETYPE2": "BAU",
    "CHANGETYPE3": "MAINTENENACE",
    "CHANGE_CATEGORY": "INFRASTRUCTURE",
    "CHANGEIMPACT": "LOW",
    "CHANGESUMMARY": "Automated hygiene server reboots change",
    "CHANGEDESCRIPTION": "Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days",
    "SCHEDULESTARTDATETIME": "2026-12-03T08:30:00",
    "SCHEDULEENDDATETIME": "2026-12-03T20:30:00",
    "UATSIGNOFF": "NO",
    "REGRESSIONSIGNOFF": "NO",
    "PERFORMANCESIGNOFF": "NO",
    "ROLLBACKSIGNOFF": "NO",
    "UATNAJUSTIFICATION": "Restart Servers/Services",
    "REGRESSIONNAJUSTIFICATION": "Restart Servers/Services",
    "PERFORMANCENAJUSTIFICATION": "Restart Servers/Services",
    "ROLLBACKNAJUSTIFICATION": "Restart Servers/Services",
    "IMPLEMENTATIONPLAN": "Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days",
    "POSTIMPLEMENTATIONVALIDATIONPLAN": "Once reboot is completed check servers are reachable and check uptime -s and ensure netprobes are up",
    "ROLLBACKPLAN": "NA",
    "POSTROLLBACKVALIDATIONPLAN": "NA",
    "IMPACTED_COUNTRY": ["UNITED KINGDOM"],
    "ENVIRONMENT": "PRODUCTION",
    "STATUS": "DRAFT",
}


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #
class ChangeCreateRequest(BaseModel):
    """Request body. Keys match changestatic.json (snake_case also accepted)."""

    model_config = ConfigDict(populate_by_name=True, str_strip_whitespace=True)

    change_type1: str = Field(alias="CHANGETYPE1")
    change_type2: str = Field(alias="CHANGETYPE2")
    change_type3: str = Field(alias="CHANGETYPE3")
    change_category: str = Field(alias="CHANGE_CATEGORY")
    change_impact: str = Field(alias="CHANGEIMPACT")
    change_summary: str = Field(alias="CHANGESUMMARY", min_length=1, max_length=200)
    change_description: str = Field(alias="CHANGEDESCRIPTION", min_length=1)

    # "YYYY-MM-DDTHH:MM:SS", taken as UTC
    schedule_start_datetime: Optional[ScheduleDateTime] = Field(default=None, alias="SCHEDULESTARTDATETIME")
    schedule_end_datetime: Optional[ScheduleDateTime] = Field(default=None, alias="SCHEDULEENDDATETIME")

    uat_signoff: str = Field(alias="UATSIGNOFF")
    regression_signoff: str = Field(alias="REGRESSIONSIGNOFF")
    performance_signoff: str = Field(alias="PERFORMANCESIGNOFF")
    rollback_signoff: str = Field(alias="ROLLBACKSIGNOFF")

    uat_na_justification: Optional[str] = Field(default=None, alias="UATNAJUSTIFICATION")
    regression_na_justification: Optional[str] = Field(default=None, alias="REGRESSIONNAJUSTIFICATION")
    performance_na_justification: Optional[str] = Field(default=None, alias="PERFORMANCENAJUSTIFICATION")
    rollback_na_justification: Optional[str] = Field(default=None, alias="ROLLBACKNAJUSTIFICATION")

    implementation_plan: str = Field(alias="IMPLEMENTATIONPLAN", min_length=1)
    post_implementation_validation_plan: str = Field(alias="POSTIMPLEMENTATIONVALIDATIONPLAN", min_length=1)
    rollback_plan: str = Field(alias="ROLLBACKPLAN", min_length=1)
    post_rollback_validation_plan: str = Field(alias="POSTROLLBACKVALIDATIONPLAN", min_length=1)

    impacted_country: list[str] = Field(alias="IMPACTED_COUNTRY", min_length=1)
    environment: str = Field(alias="ENVIRONMENT")
    status: str = Field(default="DRAFT", alias="STATUS")

    @model_validator(mode="after")
    def validate_against_static(self) -> "ChangeCreateRequest":
        data = self.model_dump(by_alias=True)
        errors: list[str] = []

        # Single-choice fields: matched case-insensitively, stored as the canonical value
        for key in CHOICE_FIELDS:
            value = data[key]
            match = _match_choice(value, STATIC[key])
            if match is None:
                errors.append(f"{key}: '{value}' is not one of {STATIC[key]}")
            else:
                setattr(self, _attr(key), match)

        # Multi-choice: impacted countries
        countries: list[str] = []
        for c in data["IMPACTED_COUNTRY"]:
            match = _match_choice(c, STATIC["IMPACTED_COUNTRY"])
            if match is None:
                errors.append(f"IMPACTED_COUNTRY: '{c}' is not one of {STATIC['IMPACTED_COUNTRY']}")
            elif match not in countries:
                countries.append(match)
        self.impacted_country = countries

        # Sign-off rules: NO -> justification required (from list); YES -> none allowed
        for signoff_key, just_key in SIGNOFF_JUSTIFICATION.items():
            signoff = getattr(self, _attr(signoff_key))
            justification = data[just_key]
            if signoff == "NO":
                if not justification:
                    errors.append(f"{just_key} is required when {signoff_key} is 'NO'")
                    continue
                match = _match_choice(justification, STATIC[just_key])
                if match is None:
                    errors.append(f"{just_key}: '{justification}' is not an allowed justification")
                else:
                    setattr(self, _attr(just_key), match)
            elif justification:
                errors.append(f"{just_key} must be empty when {signoff_key} is 'YES'")

        # Schedule window: both or neither; end must be after start
        start, end = self.schedule_start_datetime, self.schedule_end_datetime
        if (start is None) != (end is None):
            errors.append("SCHEDULESTARTDATETIME and SCHEDULEENDDATETIME must be given together")
        elif start is not None and end is not None and end <= start:
            errors.append("SCHEDULEENDDATETIME must be after SCHEDULESTARTDATETIME")

        if self.status not in CREATE_ALLOWED_STATUS:
            errors.append(f"STATUS on create must be one of {sorted(CREATE_ALLOWED_STATUS)}")

        if errors:
            raise ValueError("; ".join(errors))
        return self


class StatusUpdateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, str_strip_whitespace=True)

    status: str = Field(alias="STATUS")
    comment: Optional[str] = Field(default=None, alias="COMMENT", max_length=1000)


class StatusHistoryEntry(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    change_event: str = Field(alias="CHANGEEVENT")
    from_status: Optional[str] = Field(alias="FROMSTATUS")
    to_status: str = Field(alias="TOSTATUS")
    comment: Optional[str] = Field(default=None, alias="COMMENT")
    changed_at: datetime = Field(alias="CHANGEDAT")


class ChangeTicket(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    change_number: str = Field(alias="CHANGENUMBER")
    change_event: str = Field(alias="CHANGEEVENT")
    created_at: datetime = Field(alias="CREATEDAT")
    updated_at: datetime = Field(alias="UPDATEDAT")
    details: dict[str, Any] = Field(alias="DETAILS")
    status_history: list[StatusHistoryEntry] = Field(default_factory=list, alias="STATUSHISTORY")


# Map JSON key -> model attribute name
_ALIAS_TO_ATTR = {f.alias: name for name, f in ChangeCreateRequest.model_fields.items()}


def _attr(key: str) -> str:
    return _ALIAS_TO_ATTR[key]


def _match_choice(value: Optional[str], allowed: list[str]) -> Optional[str]:
    """Return the canonical allowed value matching `value` case-insensitively."""
    if value is None:
        return None
    needle = value.strip().casefold()
    for option in allowed:
        if option.casefold() == needle:
            return option
    return None


# --------------------------------------------------------------------------- #
# PostgreSQL store (tables from db/schema.sql, queries in postgres.py)
# --------------------------------------------------------------------------- #
class ChangeStore:
    def create(self, req: ChangeCreateRequest) -> ChangeTicket:
        details = req.model_dump(by_alias=True, exclude_none=True)
        logger.debug(
            "Creating change: status=%s env=%s impact=%s category=%s countries=%s",
            details.get("STATUS"),
            details.get("ENVIRONMENT"),
            details.get("CHANGEIMPACT"),
            details.get("CHANGE_CATEGORY"),
            details.get("IMPACTED_COUNTRY"),
        )
        started = time.perf_counter()
        try:
            with db.transaction() as cur:
                number = db.insert_change(cur, STATIC["CHANGEEVENT"], details)
                ticket = ChangeTicket.model_validate(db.get_change(cur, number))
        except Exception:
            logger.exception("Failed to create change (env=%s)", details.get("ENVIRONMENT"))
            raise
        logger.info(
            "Created change %s status=%s env=%s in %.1f ms",
            number,
            details.get("STATUS"),
            details.get("ENVIRONMENT"),
            (time.perf_counter() - started) * 1000,
        )
        return ticket

    def update_status(self, number: str, req: StatusUpdateRequest) -> ChangeTicket:
        logger.debug("Status update requested: %s -> %s", number, req.status)
        target = _match_choice(req.status, STATIC["STATUS"])
        if target is None:
            logger.warning("Status update rejected for %s: unknown status '%s'", number, req.status)
            raise HTTPException(
                status_code=422,
                detail=f"STATUS: '{req.status}' is not one of {STATIC['STATUS']}",
            )

        started = time.perf_counter()
        with db.transaction() as cur:
            # Row lock serialises concurrent status changes on the same ticket
            current = db.lock_change_status(cur, number)
            logger.debug(
                "Locked %s (current=%s) after %.1f ms",
                number,
                current,
                (time.perf_counter() - started) * 1000,
            )
            if current is None:
                logger.warning("Status update rejected: change %s not found", number)
                raise HTTPException(status_code=404, detail=f"Change {number} not found")

            allowed = TRANSITIONS.get(current, [])
            if target not in allowed:
                logger.warning(
                    "Status update rejected for %s: %s -> %s not allowed (allowed: %s)",
                    number.upper(),
                    current,
                    target,
                    allowed,
                )
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": f"Cannot move {number.upper()} from {current} to {target}",
                        "CURRENTSTATUS": current,
                        "ALLOWEDNEXTSTATUS": allowed,
                    },
                )

            db.update_change_status(
                cur, number, STATUS_STATIC["CHANGEEVENT"], current, target, req.comment
            )
            ticket = ChangeTicket.model_validate(db.get_change(cur, number))

        logger.info(
            "Change %s moved %s -> %s%s in %.1f ms",
            ticket.change_number,
            current,
            target,
            " (with comment)" if req.comment else "",
            (time.perf_counter() - started) * 1000,
        )
        return ticket

    def get(self, number: str) -> Optional[ChangeTicket]:
        started = time.perf_counter()
        with db.transaction() as cur:
            row = db.get_change(cur, number)
        logger.debug(
            "Fetched %s: %s in %.1f ms",
            number,
            "found" if row else "not found",
            (time.perf_counter() - started) * 1000,
        )
        return ChangeTicket.model_validate(row) if row else None

    def list(
        self, status_filter: Optional[str] = None, environment: Optional[str] = None
    ) -> list[ChangeTicket]:
        started = time.perf_counter()
        with db.transaction() as cur:
            rows = db.list_changes(cur, status_filter, environment)
        logger.debug(
            "Listed %d changes (status=%s, environment=%s) in %.1f ms",
            len(rows),
            status_filter,
            environment,
            (time.perf_counter() - started) * 1000,
        )
        return [ChangeTicket.model_validate(r) for r in rows]


store = ChangeStore()

# --------------------------------------------------------------------------- #
# Cache sync: PostgreSQL -> Redis + MongoDB, both targets in parallel
#   The redislabs / mongodbatlas helpers are blocking (psycopg2, redis, pymongo),
#   so each runs in a worker thread and asyncio.gather awaits both together.
#   The lock stops two syncs interleaving their delete-then-write steps.
# --------------------------------------------------------------------------- #
_cache_sync_lock = asyncio.Lock()


def _sync_redis() -> int:
    data = redislabs.get_postgres_data()
    if data is None:
        raise RuntimeError("could not read changes from PostgreSQL for Redis")
    redislabs.update_redis(data)
    return len(data)


def _sync_mongodb() -> int:
    data = mongodbatlas.get_postgres_data_for_calender()
    if data is None:
        raise RuntimeError("could not read changes from PostgreSQL for MongoDB")
    mongodbatlas.update_mongodb_data(data)
    return len(data)


SYNC_TARGETS = {"redis": ("Redis", _sync_redis), "mongodb": ("MongoDB", _sync_mongodb)}


async def sync_caches(reason: str, targets: tuple[str, ...] = tuple(SYNC_TARGETS)) -> dict[str, Any]:
    """Copy all tickets from PostgreSQL to the given targets concurrently.

    Never raises; returns {target: {"status": "ok"|"failed", ...}} for each target.
    """
    async with _cache_sync_lock:
        started = time.perf_counter()
        results = await asyncio.gather(
            *(asyncio.to_thread(SYNC_TARGETS[t][1]) for t in targets),
            return_exceptions=True,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        summary: dict[str, Any] = {}
        for target, result in zip(targets, results):
            label = SYNC_TARGETS[target][0]
            if isinstance(result, BaseException):
                logger.error(
                    "%s sync failed (%s) after %.1f ms: %s",
                    label, reason, elapsed_ms, result, exc_info=result,
                )
                summary[target] = {"status": "failed", "error": str(result)}
            else:
                logger.info(
                    "%s sync done (%s): %d changes in %.1f ms", label, reason, result, elapsed_ms
                )
                summary[target] = {"status": "ok", "changes": result}
        summary["elapsed_ms"] = round(elapsed_ms, 1)
        return summary


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "Starting Change Management API (log level %s); database %s:%s/%s as %s, sslmode=%s",
        LOG_LEVEL,
        db.POSTGRES_HOST,
        db.POSTGRES_PORT,
        db.POSTGRES_DB,
        db.POSTGRES_USER,
        db.POSTGRES_SSLMODE,
    )
    try:
        db.init_pool()
    except Exception:
        logger.critical("Could not open the PostgreSQL pool; check postgres_* env vars", exc_info=True)
        raise
    # Warm the caches without delaying startup
    startup_sync = asyncio.create_task(sync_caches("startup"))
    try:
        yield
    finally:
        if not startup_sync.done():
            startup_sync.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await startup_sync
        logger.info("Shutting down; closing PostgreSQL pool")
        db.close_pool()


app = FastAPI(title="Change Management API", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Tag each request with an id, and log method, path, status and duration."""
    request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex[:12]
    token = _request_id.set(request_id)
    started = time.perf_counter()
    client = request.client.host if request.client else "-"
    logger.debug("--> %s %s from %s", request.method, request.url.path, client)
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "Unhandled error on %s %s after %.1f ms",
            request.method,
            request.url.path,
            (time.perf_counter() - started) * 1000,
        )
        raise
    else:
        elapsed_ms = (time.perf_counter() - started) * 1000
        level = (
            logging.ERROR if response.status_code >= 500
            else logging.WARNING if response.status_code >= 400
            else logging.INFO
        )
        logger.log(
            level,
            "<-- %s %s %d %.1f ms (client %s)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
            client,
        )
        response.headers[REQUEST_ID_HEADER] = request_id
        return response
    finally:
        _request_id.reset(token)


@app.exception_handler(RequestValidationError)
async def log_validation_error(request: Request, exc: RequestValidationError):
    # Log where and why validation failed, without echoing the request body
    problems = [
        f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg')}" for err in exc.errors()
    ]
    logger.warning(
        "Validation failed on %s %s: %s", request.method, request.url.path, "; ".join(problems)
    )
    return await request_validation_exception_handler(request, exc)


@app.get("/health")
def health() -> dict[str, str]:
    db_ok = db.ping()
    if not db_ok:
        logger.error("Health check: database unreachable")
    return {"status": "ok", "database": "ok" if db_ok else "unreachable"}


@app.get("/changes/options")
def get_options() -> dict[str, Any]:
    """Allowed values for each dropdown field (for populating a UI form)."""
    return {k: v for k, v in STATIC.items() if isinstance(v, list)}


@app.get("/changes/options/{field}")
def get_field_options(field: str) -> dict[str, Any]:
    key = field.upper()
    if key not in STATIC or not isinstance(STATIC[key], list):
        logger.warning("Unknown option field requested: %s", field)
        raise HTTPException(status_code=404, detail=f"No option list for field '{field}'")
    return {key: STATIC[key]}


@app.post(
    "/changes",
    response_model=ChangeTicket,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_change(
    req: Annotated[
        ChangeCreateRequest,
        Body(openapi_examples={"draft": {"summary": "New DRAFT change", "value": CHANGE_CREATE_EXAMPLE}}),
    ],
    background_tasks: BackgroundTasks,
) -> ChangeTicket:
    ticket = store.create(req)
    background_tasks.add_task(sync_caches, f"created {ticket.change_number}")
    return ticket


@app.get("/changes", response_model=list[ChangeTicket], response_model_by_alias=True)
def list_changes(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    environment: Optional[str] = None,
) -> list[ChangeTicket]:
    return store.list(status_filter, environment)


@app.get("/changes/{change_number}", response_model=ChangeTicket, response_model_by_alias=True)
def get_change(change_number: str) -> ChangeTicket:
    ticket = store.get(change_number)
    if ticket is None:
        logger.warning("Change %s not found", change_number)
        raise HTTPException(status_code=404, detail=f"Change {change_number} not found")
    return ticket


@app.patch(
    "/changes/{change_number}/status",
    response_model=ChangeTicket,
    response_model_by_alias=True,
)
def update_change_status(
    change_number: str, req: StatusUpdateRequest, background_tasks: BackgroundTasks
) -> ChangeTicket:
    """Move a ticket to a new STATUS, following TRANSITIONS in changestatic.json."""
    ticket = store.update_status(change_number, req)
    background_tasks.add_task(
        sync_caches, f"{ticket.change_number} -> {ticket.details.get('STATUS')}"
    )
    return ticket


@app.get("/changes/{change_number}/transitions")
def get_allowed_transitions(change_number: str) -> dict[str, Any]:
    """Current STATUS of a ticket and the statuses it can move to next."""
    ticket = store.get(change_number)
    if ticket is None:
        logger.warning("Transitions requested for unknown change %s", change_number)
        raise HTTPException(status_code=404, detail=f"Change {change_number} not found")
    current = ticket.details["STATUS"]
    return {
        "CHANGENUMBER": ticket.change_number,
        "CURRENTSTATUS": current,
        "ALLOWEDNEXTSTATUS": TRANSITIONS.get(current, []),
    }


# --------------------------------------------------------------------------- #
# Manual cache sync triggers
#   Wait for the copy to finish and report per-target results.
#   200 when every target succeeded, 502 when any target failed.
# --------------------------------------------------------------------------- #
async def _manual_sync(targets: tuple[str, ...]) -> JSONResponse:
    logger.info("Manual sync requested for %s", ", ".join(targets))
    summary = await sync_caches("manual", targets)
    failed = any(summary[t]["status"] == "failed" for t in targets)
    return JSONResponse(status_code=502 if failed else 200, content=summary)


@app.post("/sync")
async def sync_all() -> JSONResponse:
    """Manually copy all tickets from PostgreSQL to both Redis and MongoDB."""
    return await _manual_sync(("redis", "mongodb"))


@app.post("/sync/redis")
async def sync_redis() -> JSONResponse:
    """Manually copy all tickets from PostgreSQL to Redis."""
    return await _manual_sync(("redis",))


@app.post("/sync/mongodb")
async def sync_mongodb() -> JSONResponse:
    """Manually copy all tickets from PostgreSQL to MongoDB."""
    return await _manual_sync(("mongodb",))


# --------------------------------------------------------------------------- #
# Cache database checks
#   Verify Redis / MongoDB are reachable and the cache database exists.
#   200 = exists, 404 = reachable but database/collection/key missing,
#   503 = unreachable or misconfigured.
# --------------------------------------------------------------------------- #
def _check_redis(include_raw: bool = False) -> dict[str, Any]:
    result = redislabs.check_redis_database(include_raw=include_raw)
    result["exists"] = result["key_exists"]
    return result


def _check_mongodb(include_raw: bool = False) -> dict[str, Any]:
    result = mongodbatlas.check_mongodb_database(include_raw=include_raw)
    result["exists"] = result["database_exists"] and result["collection_exists"]
    return result


CHECK_TARGETS = {"redis": _check_redis, "mongodb": _check_mongodb}


def _check_status_code(result: dict[str, Any]) -> int:
    if not result["reachable"]:
        return 503
    return 200 if result["exists"] else 404


async def _run_checks(targets: tuple[str, ...], include_raw: bool = False) -> JSONResponse:
    results = await asyncio.gather(
        *(asyncio.to_thread(CHECK_TARGETS[t], include_raw) for t in targets)
    )
    summary = dict(zip(targets, results))
    code = max(_check_status_code(r) for r in results)
    if code != 200:
        logger.warning(
            "Database check (%s) returned %d: %s",
            ", ".join(targets),
            code,
            {t: {k: v for k, v in r.items() if k != "raw"} for t, r in summary.items()},
        )
    if len(targets) == 1:
        return JSONResponse(status_code=code, content=summary[targets[0]])
    return JSONResponse(status_code=code, content=summary)


@app.get("/check")
async def check_all() -> JSONResponse:
    """Verify both the Redis and MongoDB cache databases exist."""
    return await _run_checks(("redis", "mongodb"))


@app.get("/check/redis")
async def check_redis() -> JSONResponse:
    """Verify Redis is reachable and the 'changeslist' hash exists; 'raw' holds the hash as stored."""
    return await _run_checks(("redis",), include_raw=True)


@app.get("/check/mongodb")
async def check_mongodb() -> JSONResponse:
    """Verify MongoDB is reachable and the 'changeslist' collection exists; 'raw' holds its documents."""
    return await _run_checks(("mongodb",), include_raw=True)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level=LOG_LEVEL.lower())
