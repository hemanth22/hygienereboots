"""
PostgreSQL persistence for change tickets.

Tables live in the `change_mgmt` schema created by db/schema.sql:
    change_ticket, change_impacted_country, change_status_history
and the view v_change_ticket_json, which rebuilds the exact JSON the API returns.

Connection settings come from environment variables:
    postgres_host, postgres_port, postgres_db, postgres_user, postgres_password
    postgres_sslmode (optional, default "prefer"; set "require" for Aiven)
    postgres_pool_min / postgres_pool_max (optional, default 1 / 10)

Run this file directly to test the connection:
    python postgres.py
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
from typing import Any, Iterator, Optional

import psycopg2
import psycopg2.extras
import psycopg2.pool

logger = logging.getLogger(__name__)

# Environment Variables
POSTGRES_HOST = os.environ.get("postgres_host")
POSTGRES_DB = os.environ.get("postgres_db")
POSTGRES_PORT = os.environ.get("postgres_port")
POSTGRES_USER = os.environ.get("postgres_user")
POSTGRES_PASSWORD = os.environ.get("postgres_password")
POSTGRES_SSLMODE = os.environ.get("postgres_sslmode", "prefer")
POOL_MIN = int(os.environ.get("postgres_pool_min", "1"))
POOL_MAX = int(os.environ.get("postgres_pool_max", "10"))
IFTTT_WEBHOOK_KEY = os.environ.get("IFTTT_WEBHOOK")

SCHEMA = "change_mgmt"

# API JSON key (DETAILS) -> change_ticket column. IMPACTED_COUNTRY goes to its own table.
DETAIL_COLUMNS: dict[str, str] = {
    "CHANGETYPE1": "change_type1",
    "CHANGETYPE2": "change_type2",
    "CHANGETYPE3": "change_type3",
    "CHANGE_CATEGORY": "change_category",
    "CHANGEIMPACT": "change_impact",
    "CHANGESUMMARY": "change_summary",
    "CHANGEDESCRIPTION": "change_description",
    "SCHEDULESTARTDATETIME": "schedule_start_datetime",
    "SCHEDULEENDDATETIME": "schedule_end_datetime",
    "UATSIGNOFF": "uat_signoff",
    "REGRESSIONSIGNOFF": "regression_signoff",
    "PERFORMANCESIGNOFF": "performance_signoff",
    "ROLLBACKSIGNOFF": "rollback_signoff",
    "UATNAJUSTIFICATION": "uat_na_justification",
    "REGRESSIONNAJUSTIFICATION": "regression_na_justification",
    "PERFORMANCENAJUSTIFICATION": "performance_na_justification",
    "ROLLBACKNAJUSTIFICATION": "rollback_na_justification",
    "IMPLEMENTATIONPLAN": "implementation_plan",
    "POSTIMPLEMENTATIONVALIDATIONPLAN": "post_implementation_validation_plan",
    "ROLLBACKPLAN": "rollback_plan",
    "POSTROLLBACKVALIDATIONPLAN": "post_rollback_validation_plan",
    "ENVIRONMENT": "environment",
    "STATUS": "status",
}


# --------------------------------------------------------------------------- #
# Connections
# --------------------------------------------------------------------------- #
def _connect_kwargs() -> dict[str, Any]:
    return {
        "host": POSTGRES_HOST,
        "dbname": POSTGRES_DB,
        "user": POSTGRES_USER,
        "password": POSTGRES_PASSWORD,
        "port": POSTGRES_PORT,
        "sslmode": POSTGRES_SSLMODE,
        "options": f"-c search_path={SCHEMA}",
    }


def get_db_connection():
    """Single standalone connection (used for quick checks)."""
    try:
        return psycopg2.connect(**_connect_kwargs())
    except psycopg2.Error as e:
        logger.error("Error connecting to PostgreSQL: %s", e)
        return None


_pool: Optional[psycopg2.pool.ThreadedConnectionPool] = None
_pool_lock = threading.Lock()


def init_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = psycopg2.pool.ThreadedConnectionPool(POOL_MIN, POOL_MAX, **_connect_kwargs())
            logger.info("PostgreSQL pool ready (%s:%s/%s)", POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB)


def close_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.closeall()
            _pool = None


@contextmanager
def transaction() -> Iterator[psycopg2.extensions.cursor]:
    """Yield a cursor inside one transaction: commit on success, roll back on any error."""
    if _pool is None:
        init_pool()
    assert _pool is not None
    conn = _pool.getconn()
    broken = False
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except psycopg2.Error:
            broken = True
        raise
    finally:
        _pool.putconn(conn, close=broken or conn.closed != 0)


def ping() -> bool:
    try:
        with transaction() as cur:
            cur.execute("SELECT 1 AS ok")
            return cur.fetchone()["ok"] == 1
    except psycopg2.Error as e:
        logger.error("PostgreSQL ping failed: %s", e)
        return False


# --------------------------------------------------------------------------- #
# Change ticket queries (all take a cursor from transaction())
# --------------------------------------------------------------------------- #
def insert_change(cur, change_event: str, details: dict[str, Any]) -> str:
    """Insert a ticket, its countries and the CREATE history row. Returns the change number."""
    cols = [col for key, col in DETAIL_COLUMNS.items() if details.get(key) is not None]
    vals = [details[key] for key, col in DETAIL_COLUMNS.items() if details.get(key) is not None]
    cur.execute(
        f"""
        INSERT INTO change_ticket (change_event, {", ".join(cols)})
        VALUES (%s, {", ".join(["%s"] * len(cols))})
        RETURNING change_number, created_at
        """,
        [change_event, *vals],
    )
    row = cur.fetchone()
    number, created_at = row["change_number"], row["created_at"]

    psycopg2.extras.execute_values(
        cur,
        "INSERT INTO change_impacted_country (change_number, country) VALUES %s",
        [(number, c) for c in details.get("IMPACTED_COUNTRY", [])],
    )
    cur.execute(
        """
        INSERT INTO change_status_history (change_number, change_event, from_status, to_status, changed_at)
        VALUES (%s, %s, NULL, %s, %s)
        """,
        (number, change_event, details["STATUS"], created_at),
    )
    return number


def lock_change_status(cur, change_number: str) -> Optional[str]:
    """Lock the ticket row for update and return its current status (None if not found)."""
    cur.execute(
        "SELECT status FROM change_ticket WHERE change_number = %s FOR UPDATE",
        (change_number.upper(),),
    )
    row = cur.fetchone()
    return row["status"] if row else None


def update_change_status(
    cur,
    change_number: str,
    change_event: str,
    from_status: str,
    to_status: str,
    comment: Optional[str],
) -> None:
    number = change_number.upper()
    cur.execute(
        "UPDATE change_ticket SET status = %s, updated_at = now() WHERE change_number = %s",
        (to_status, number),
    )
    cur.execute(
        """
        INSERT INTO change_status_history (change_number, change_event, from_status, to_status, comment)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (number, change_event, from_status, to_status, comment),
    )


def get_change(cur, change_number: str) -> Optional[dict[str, Any]]:
    """Ticket in API JSON shape, or None."""
    cur.execute(
        "SELECT ticket_json FROM v_change_ticket_json WHERE change_number = %s",
        (change_number.upper(),),
    )
    row = cur.fetchone()
    return row["ticket_json"] if row else None


def list_changes(
    cur, status: Optional[str] = None, environment: Optional[str] = None
) -> list[dict[str, Any]]:
    """All tickets in API JSON shape, optionally filtered (case-insensitive)."""
    cur.execute(
        """
        SELECT v.ticket_json
          FROM v_change_ticket_json v
          JOIN change_ticket t USING (change_number)
         WHERE (%(status)s::text IS NULL OR lower(t.status) = lower(%(status)s))
           AND (%(env)s::text IS NULL OR lower(t.environment) = lower(%(env)s))
         ORDER BY t.change_number
        """,
        {"status": status, "env": environment},
    )
    return [row["ticket_json"] for row in cur.fetchall()]


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s - %(levelname)s - %(message)s")

    conn = get_db_connection()
    if conn:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT version();")
            logger.info("Postgres connected: %s", cur.fetchone()[0])
            cur.execute("SELECT to_regclass('change_mgmt.change_ticket')")
            if cur.fetchone()[0] is None:
                logger.warning("change_mgmt schema missing: run db/schema.sql first")
        conn.close()
    else:
        logger.error("Postgres connection failed")
