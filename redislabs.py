import redis
import os
import psycopg2
import logging
import sys
import json
from datetime import datetime
from zoneinfo import ZoneInfo


# Configure logging
logger = logging.getLogger(__name__)

# Environment variables
POSTGRES_HOST = os.environ.get('postgres_host')
POSTGRES_DB = os.environ.get('postgres_db')
POSTGRES_PORT = os.environ.get('postgres_port')
POSTGRES_USER = os.environ.get('postgres_user')
POSTGRES_PASSWORD = os.environ.get('postgres_password')

# Redis variables
redis_host = os.environ.get('redis_host')
redis_port = int(os.environ.get('redis_port', '6379'))
redis_password = os.environ.get('redis_password')
redis_username = os.environ.get('redis_username')

# Hash that update_redis() writes the ticket cache to
REDIS_KEY = 'changeslist'

# Global Redis client
redis_client = redis.StrictRedis(
    host=redis_host,
    port=redis_port,
    username=redis_username,
    password=redis_password,
    decode_responses=True
)


def get_db_connection():
    try:
        connection = psycopg2.connect(
            host=POSTGRES_HOST,
            database=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            port=POSTGRES_PORT
        )
        return connection
    except psycopg2.Error as e:
        logger.error(f"Error connecting to PostgreSQL: {e}")
        return None

def get_postgres_data():
    """
    Connects to PostgreSQL and fetches reminders for the current date.
    Returns a list of dictionaries or None if error/no data.
    """
    connection = get_db_connection()
    if not connection:
        logger.error("Database connection failed during processing.")
        return None

    logger.info("Database connection successful.")
    
    # Timezone setup
    try:
        ist_timezone = ZoneInfo("Asia/Kolkata")
        current_dt = datetime.now(ist_timezone)
        formatted_date = current_dt.strftime("%Y-%m-%d")
        logger.info(f"Processing for date: {formatted_date}")
    except Exception as e:
        logger.error(f"Timezone error: {str(e)}")
        connection.close()
        return None

    cursor = connection.cursor()
    query = """
    SELECT
    'changeslist' AS redis_key,
    change_number AS redis_field,
    ticket_json::jsonb::text AS redis_value
    FROM change_mgmt.v_change_ticket_json
    ORDER BY change_number;
    """

    try:
        logger.info(f"Executing query for date: {formatted_date}")
        cursor.execute(query)
        rows = cursor.fetchall()

        # {change_number: ticket_json text} -> stored as fields of the 'changeslist' hash
        messages = {field: value for _key, field, value in rows}
        logger.info(f"Fetched {len(messages)} messages from DB.")
        return messages

    except Exception as e:
        logger.error(f"Error during processing: {e}")
        return None
    finally:
        cursor.close()
        connection.close()

def update_redis(data):
    """
    Replaces the 'changeslist' hash in Redis with {change_number: ticket_json}.
    Raises on failure so callers can report the error.
    """
    try:
        logger.info(f"Redis connection check {redis_client.ping()}")

        # Delete + rewrite in one MULTI/EXEC so readers never see a half-written hash
        pipe = redis_client.pipeline(transaction=True)
        pipe.delete('changeslist')
        if data:
            logger.debug(f"Data to be stored in Redis: {json.dumps(data)}")
            pipe.hset('changeslist', mapping=data)
        else:
            logger.info("Data is empty. Clearing Redis key.")
        pipe.execute()
        logger.info(f"Successfully updated 'changeslist' hash in Redis ({len(data or {})} fields).")

    except redis.ConnectionError as e:
        logger.error(f"Redis connection error: {e}")
        raise
    except Exception as e:
        logger.error(f"Error updating Redis: {e}")
        raise

def check_redis_database(key=REDIS_KEY, include_raw=False):
    """
    Checks that Redis is reachable and that the cache hash exists.
    With include_raw, also returns the hash's fields exactly as stored ({change_number: ticket_json text}).
    Returns a dict; never raises (connection errors are reported as "reachable": False).
    """
    result = {
        "reachable": False,
        "key": key,
        "key_exists": False,
        "type": None,
        "fields": None,
    }
    if not redis_host:
        result["error"] = "redis_host environment variable not set"
        return result

    try:
        redis_client.ping()
        result["reachable"] = True
        result["key_exists"] = bool(redis_client.exists(key))
        if result["key_exists"]:
            result["type"] = redis_client.type(key)
            if result["type"] == "hash":
                result["fields"] = redis_client.hlen(key)
        logger.info(f"Redis check: {result}")
        if include_raw:
            if result["type"] == "hash":
                result["raw"] = redis_client.hgetall(key)
            elif result["type"] == "string":
                result["raw"] = redis_client.get(key)
            else:
                result["raw"] = None
    except Exception as e:
        logger.error(f"Redis check failed: {e}")
        result["error"] = str(e)
    return result

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')
    data = get_postgres_data()
    if data is not None:
        update_redis(data)
    else:
        logger.error("Failed to fetch data from PostgreSQL.")
        sys.exit(1)