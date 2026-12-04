"""
PostgreSQL Analytics Logger
===========================
Manages all database interactions for query logging and usage analytics.

Tables maintained:
  - ``queries``     — one row per student interaction (text, timing, sources, tags)
  - ``usage_stats`` — daily aggregate counters (upserted)
  - ``error_logs``  — full stack traces for post-hoc debugging

Both the Streamlit web kiosk (``app.py``) and the PyQt6 desktop kiosk
(``native_library_app_desktop/main.py``) write to the same database, so the
admin dashboard tracks usage across both surfaces in one place.

Connection parameters are read from environment variables (set in ``.env``):
  DB_NAME, DB_USER, DB_PASSWORD, DB_HOST, DB_PORT
"""

import json
import os
import psycopg
from psycopg.rows import dict_row
from datetime import datetime
import logging

logger = logging.getLogger('DBUtils')

class DatabaseManager:
    """Handles all PostgreSQL reads and writes for the library kiosk.

    On construction the three required tables are created (if absent) and any
    missing columns are added via ``ALTER TABLE … ADD COLUMN IF NOT EXISTS``
    so the class is safe to instantiate against both a fresh database and a
    pre-existing one from an earlier version of the application.
    """

    def __init__(self):
        """Read connection parameters from environment and initialise tables."""
        self.conn_params = {
            'dbname': os.getenv('DB_NAME'),
            'user': os.getenv('DB_USER'),
            'password': os.getenv('DB_PASSWORD'),
            'host': os.getenv('DB_HOST'),
            'port': os.getenv('DB_PORT')
        }
        self._init_db()

    def _init_db(self):
        """
        Initialize database tables.

        Creates queries, usage_stats and error_logs if they do not exist, and adds
        the answer_text, source_tags and language columns to an older queries
        table (questions logged before the language column count as English).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg.connect(**self.conn_params) as conn:
                with conn.cursor() as cur:
                    # Create queries table
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS queries (
                            id SERIAL PRIMARY KEY,
                            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                            query_text TEXT NOT NULL,
                            response_time FLOAT,
                            success BOOLEAN DEFAULT TRUE,
                            error_message TEXT,
                            query_variations TEXT[],
                            sources TEXT[],
                            answer_text TEXT,
                            source_tags JSONB,
                            language VARCHAR(8) NOT NULL DEFAULT 'en'
                        )
                    """)

                    # Migrate existing tables: add new columns if absent
                    cur.execute("""
                        ALTER TABLE queries
                            ADD COLUMN IF NOT EXISTS answer_text TEXT,
                            ADD COLUMN IF NOT EXISTS source_tags JSONB,
                            ADD COLUMN IF NOT EXISTS language VARCHAR(8) NOT NULL DEFAULT 'en'
                    """)

                    # Create usage_stats table
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS usage_stats (
                            id SERIAL PRIMARY KEY,
                            date DATE DEFAULT CURRENT_DATE,
                            total_queries INTEGER DEFAULT 0,
                            successful_queries INTEGER DEFAULT 0,
                            failed_queries INTEGER DEFAULT 0,
                            avg_response_time FLOAT,
                            UNIQUE(date)
                        )
                    """)

                    # Create error_logs table
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS error_logs (
                            id SERIAL PRIMARY KEY,
                            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                            query_text TEXT,
                            error_type TEXT,
                            error_message TEXT,
                            stack_trace TEXT
                        )
                    """)

                    conn.commit()
                    logger.info("Database tables initialized successfully")
        except Exception as e:
            logger.error(f"Error initializing database: {str(e)}")
            raise

    def log_query(self, query_text: str, response_time: float, success: bool = True,
                  error_message: str = None, query_variations: list = None, sources: list = None,
                  answer_text: str = None, source_tags: list = None, language: str = 'en'):
        """
        Log a query, its answer, and source tag metadata.

        Also adds the query to today's row in usage_stats (total, successful or
        failed count, and running average response time).

        Args:
            query_text: The visitor's question as asked.
            response_time: Seconds from receiving the question to the finished answer.
            success: False if answering failed (the visitor saw an apology).
            error_message: What went wrong, for failed queries; None otherwise.
            query_variations: Rephrasings of the question used for the search, if any.
            sources: "Title (url)" strings for the sources behind the answer.
            answer_text: The full answer shown to the visitor.
            source_tags: One dict per source with 'title', 'url' and optional
                'topics', 'keywords' and 'services'; stored as JSONB for the
                admin dashboard's research charts.
            language: The kiosk language the question was asked in ('en' or 'es').

        Returns:
            The id of the new row in the queries table.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        tags_json = json.dumps(source_tags) if source_tags else None
        try:
            with psycopg.connect(**self.conn_params) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO queries (query_text, response_time, success, error_message,
                                           query_variations, sources, answer_text, source_tags,
                                           language)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                        RETURNING id
                    """, (query_text, response_time, success, error_message,
                         query_variations, sources, answer_text, tags_json, language))
                    query_id = cur.fetchone()[0]

                    # Update daily usage stats
                    cur.execute("""
                        INSERT INTO usage_stats (date, total_queries, successful_queries, 
                                               failed_queries, avg_response_time)
                        VALUES (CURRENT_DATE, 1, %s, %s, %s)
                        ON CONFLICT (date) DO UPDATE
                        SET total_queries = usage_stats.total_queries + 1,
                            successful_queries = usage_stats.successful_queries + %s,
                            failed_queries = usage_stats.failed_queries + %s,
                            avg_response_time = (usage_stats.avg_response_time * usage_stats.total_queries + %s) 
                                               / (usage_stats.total_queries + 1)
                    """, (1 if success else 0, 0 if success else 1, response_time,
                         1 if success else 0, 0 if success else 1, response_time))

                    conn.commit()
                    return query_id
        except Exception as e:
            logger.error(f"Error logging query: {str(e)}")
            raise

    def log_error(self, query_text: str, error_type: str, error_message: str, stack_trace: str = None):
        """
        Log an error that occurred during query processing.

        Args:
            query_text: The question being answered when the error happened.
            error_type: The exception's class name, e.g. "ConnectionError".
            error_message: The exception's message.
            stack_trace: The formatted traceback, for debugging; may be None.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg.connect(**self.conn_params) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO error_logs (query_text, error_type, error_message, stack_trace)
                        VALUES (%s, %s, %s, %s)
                    """, (query_text, error_type, error_message, stack_trace))
                    conn.commit()
        except Exception as e:
            logger.error(f"Error logging error: {str(e)}")
            raise

    def get_usage_stats(self, days: int = 30):
        """
        Get usage statistics for the specified number of days.

        Args:
            days: How many days back from today to include.

        Returns:
            One dict-like row per day that had queries, newest first, with keys
            date, total_queries, successful_queries, failed_queries and
            avg_response_time (seconds). Empty if there were no queries.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg.connect(**self.conn_params) as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("""
                        SELECT date, total_queries, successful_queries, failed_queries, avg_response_time
                        FROM usage_stats
                        WHERE date >= CURRENT_DATE - %s
                        ORDER BY date DESC
                    """, (days,))
                    return cur.fetchall()
        except Exception as e:
            logger.error(f"Error getting usage stats: {str(e)}")
            raise

    def get_error_stats(self, days: int = 30):
        """
        Get error statistics for the specified number of days.

        Args:
            days: How many days back from today to include.

        Returns:
            One dict-like row per day and error type, newest day first, with keys
            date (midnight timestamp of the day), error_type and count. Empty if
            no errors were logged.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg.connect(**self.conn_params) as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("""
                        SELECT date_trunc('day', timestamp) as date,
                               error_type,
                               COUNT(*) as count
                        FROM error_logs
                        WHERE timestamp >= CURRENT_DATE - %s
                        GROUP BY date_trunc('day', timestamp), error_type
                        ORDER BY date DESC, error_type
                    """, (days,))
                    return cur.fetchall()
        except Exception as e:
            logger.error(f"Error getting error stats: {str(e)}")
            raise

    def get_recent_errors(self, limit: int = 10):
        """
        Get the most recent errors.

        Args:
            limit: The maximum number of errors to return.

        Returns:
            Dict-like rows, newest first, with keys timestamp, query_text,
            error_type and error_message (stack traces are not included).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg.connect(**self.conn_params) as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("""
                        SELECT timestamp, query_text, error_type, error_message
                        FROM error_logs
                        ORDER BY timestamp DESC
                        LIMIT %s
                    """, (limit,))
                    return cur.fetchall()
        except Exception as e:
            logger.error(f"Error getting recent errors: {str(e)}")
            raise

    def get_failed_queries(self, limit: int = 10):
        """
        Get the most recent failed queries.

        Args:
            limit: The maximum number of queries to return.

        Returns:
            Dict-like rows, newest first, with keys timestamp, query_text,
            error_message and response_time (seconds).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg.connect(**self.conn_params) as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("""
                        SELECT timestamp, query_text, error_message, response_time
                        FROM queries
                        WHERE success = FALSE
                        ORDER BY timestamp DESC
                        LIMIT %s
                    """, (limit,))
                    return cur.fetchall()
        except Exception as e:
            logger.error(f"Error getting failed queries: {str(e)}")
            raise 