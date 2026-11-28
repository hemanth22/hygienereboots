"""
Change Management API - change ticket creation driven by changestatic.json.

Run:
    python -m pip install fastapi uvicorn --user
    python -m uvicorn main:app --reload

Docs: http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
import logging

logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Static data
# --------------------------------------------------------------------------- #
STATIC_FILE = Path(__file__).with_name("changestatic.json")

logger.debug("LOADED STATIC PATH:", STATIC_FILE)


def load_static(path: Path = STATIC_FILE) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


_RAW_STATIC = load_static()
STATIC: dict[str, Any] = _RAW_STATIC["changecreate"]
STATUS_STATIC: dict[str, Any] = _RAW_STATIC["changestatus"]
TRANSITIONS: dict[str, list[str]] = STATUS_STATIC["TRANSITIONS"]

# Fail fast if the JSON's transition table references unknown statuses
_unknown = {
    s for src, dsts in TRANSITIONS.items() for s in [src, *dsts]
} - set(STATIC["STATUS"])
if _unknown:
    raise RuntimeError(f"changestatic.json TRANSITIONS uses unknown statuses: {sorted(_unknown)}")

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
# In-memory store (swap for a DB in production)
# --------------------------------------------------------------------------- #
class ChangeStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._tickets: dict[str, ChangeTicket] = {}

    def create(self, req: ChangeCreateRequest) -> ChangeTicket:
        with self._lock:
            self._seq += 1
            number = f"CHG{self._seq:07d}"
            now = datetime.now(timezone.utc)
            details = req.model_dump(by_alias=True, exclude_none=True)
            ticket = ChangeTicket(
                CHANGENUMBER=number,
                CHANGEEVENT=STATIC["CHANGEEVENT"],
                CREATEDAT=now,
                UPDATEDAT=now,
                DETAILS=details,
                STATUSHISTORY=[
                    StatusHistoryEntry(
                        CHANGEEVENT=STATIC["CHANGEEVENT"],
                        FROMSTATUS=None,
                        TOSTATUS=details["STATUS"],
                        CHANGEDAT=now,
                    )
                ],
            )
            self._tickets[number] = ticket
            return ticket

    def update_status(self, number: str, req: StatusUpdateRequest) -> ChangeTicket:
        with self._lock:
            ticket = self._tickets.get(number.upper())
            if ticket is None:
                raise HTTPException(status_code=404, detail=f"Change {number} not found")

            target = _match_choice(req.status, STATIC["STATUS"])
            if target is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"STATUS: '{req.status}' is not one of {STATIC['STATUS']}",
                )

            current = ticket.details["STATUS"]
            allowed = TRANSITIONS.get(current, [])
            if target not in allowed:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": f"Cannot move {ticket.change_number} from {current} to {target}",
                        "CURRENTSTATUS": current,
                        "ALLOWEDNEXTSTATUS": allowed,
                    },
                )

            now = datetime.now(timezone.utc)
            ticket.details["STATUS"] = target
            ticket.updated_at = now
            ticket.status_history.append(
                StatusHistoryEntry(
                    CHANGEEVENT=STATUS_STATIC["CHANGEEVENT"],
                    FROMSTATUS=current,
                    TOSTATUS=target,
                    COMMENT=req.comment,
                    CHANGEDAT=now,
                )
            )
            return ticket

    def get(self, number: str) -> Optional[ChangeTicket]:
        return self._tickets.get(number.upper())

    def list(self) -> list[ChangeTicket]:
        return list(self._tickets.values())


store = ChangeStore()

# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
app = FastAPI(title="Change Management API", version="1.0.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/changes/options")
def get_options() -> dict[str, Any]:
    """Allowed values for each dropdown field (for populating a UI form)."""
    return {k: v for k, v in STATIC.items() if isinstance(v, list)}


@app.get("/changes/options/{field}")
def get_field_options(field: str) -> dict[str, Any]:
    key = field.upper()
    if key not in STATIC or not isinstance(STATIC[key], list):
        raise HTTPException(status_code=404, detail=f"No option list for field '{field}'")
    return {key: STATIC[key]}


@app.post(
    "/changes",
    response_model=ChangeTicket,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_change(req: ChangeCreateRequest) -> ChangeTicket:
    return store.create(req)


@app.get("/changes", response_model=list[ChangeTicket], response_model_by_alias=True)
def list_changes(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    environment: Optional[str] = None,
) -> list[ChangeTicket]:
    tickets = store.list()
    if status_filter:
        tickets = [t for t in tickets if t.details["STATUS"].casefold() == status_filter.casefold()]
    if environment:
        tickets = [t for t in tickets if t.details["ENVIRONMENT"].casefold() == environment.casefold()]
    return tickets


@app.get("/changes/{change_number}", response_model=ChangeTicket, response_model_by_alias=True)
def get_change(change_number: str) -> ChangeTicket:
    ticket = store.get(change_number)
    if ticket is None:
        raise HTTPException(status_code=404, detail=f"Change {change_number} not found")
    return ticket


@app.patch(
    "/changes/{change_number}/status",
    response_model=ChangeTicket,
    response_model_by_alias=True,
)
def update_change_status(change_number: str, req: StatusUpdateRequest) -> ChangeTicket:
    """Move a ticket to a new STATUS, following TRANSITIONS in changestatic.json."""
    return store.update_status(change_number, req)


@app.get("/changes/{change_number}/transitions")
def get_allowed_transitions(change_number: str) -> dict[str, Any]:
    """Current STATUS of a ticket and the statuses it can move to next."""
    ticket = store.get(change_number)
    if ticket is None:
        raise HTTPException(status_code=404, detail=f"Change {change_number} not found")
    current = ticket.details["STATUS"]
    return {
        "CHANGENUMBER": ticket.change_number,
        "CURRENTSTATUS": current,
        "ALLOWEDNEXTSTATUS": TRANSITIONS.get(current, []),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
