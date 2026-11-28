import os
import psycopg2
import requests
import logging



# Environment Variables
POSTGRES_HOST = os.environ.get('postgres_host')
POSTGRES_DB = os.environ.get('postgres_db')
POSTGRES_PORT = os.environ.get('postgres_port')
POSTGRES_USER = os.environ.get('postgres_user')
POSTGRES_PASSWORD = os.environ.get('postgres_password')
IFTTT_WEBHOOK_KEY = os.environ.get('IFTTT_WEBHOOK')

def get_db_connection():
    # logger.debug("Attempting to connect to the database...") # Reduced noise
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

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')
    logger = logging.getLogger(__name__)

    conn = get_db_connection()
    if conn:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT version();")
            logger.info("Postgres connected: %s", cur.fetchone()[0])
        conn.close()
    else:
        logger.error("Postgres connection failed")