"""
Analytics database access for the admin dashboard (PostgreSQL, psycopg2)
=======================================================================
Reads the tables the kiosk writes (see ../db_utils.py, which logs every
question): queries, usage_stats and error_logs. Provides the numbers behind
each dashboard page, the CSV research export, and deleting test data by date.

Connection settings come from the environment (the kiosk's .env, loaded by app.py):
DB_NAME, DB_USER, DB_PASSWORD, DB_HOST, DB_PORT.
"""
import csv
import io
import json
import os
import psycopg2
from psycopg2.extras import DictCursor, Json
from datetime import datetime
import logging

logger = logging.getLogger('DBUtils')

class DatabaseManager:
    """Read (and clean up) the kiosk's analytics tables for the admin dashboard."""

    def __init__(self):
        """Read the connection settings and make sure the tables exist."""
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

        Creates queries, usage_stats and error_logs if they do not exist (as the
        kiosk's db_utils.py does), and adds the answer_text and source_tags
        columns to an older queries table.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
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
                            source_tags JSONB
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
                  error_message: str = None, query_variations: list = None, sources: list = None):
        """
        Log a query and its results.

        An older copy of the kiosk's logger: it does not record answer_text or
        source_tags. Also adds the query to today's row in usage_stats.

        Args:
            query_text: The visitor's question as asked.
            response_time: Seconds from receiving the question to the finished answer.
            success: False if answering failed.
            error_message: What went wrong, for failed queries; None otherwise.
            query_variations: Rephrasings of the question used for the search, if any.
            sources: Source strings for the sources behind the answer.

        Returns:
            The id of the new row in the queries table.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO queries (query_text, response_time, success, error_message, 
                                           query_variations, sources)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING id
                    """, (query_text, response_time, success, error_message, 
                         query_variations, sources))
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
            with psycopg2.connect(**self.conn_params) as conn:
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
            One DictCursor row per day that had queries, oldest first, with keys
            date, total_queries, successful_queries, failed_queries and
            avg_response_time (seconds). Empty if there were no queries.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    cur.execute("""
                        SELECT date, total_queries, successful_queries, failed_queries, avg_response_time
                        FROM usage_stats
                        WHERE date >= CURRENT_DATE - %s
                        ORDER BY date ASC   -- oldest first: the charts plot left to right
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
            One DictCursor row per day and error type, newest day first, with keys
            date (midnight timestamp of the day), error_type and count. Empty if
            no errors were logged.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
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
            DictCursor rows, newest first, with keys timestamp, query_text,
            error_type and error_message (stack traces are not included).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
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
            DictCursor rows, newest first, with keys timestamp, query_text,
            error_message and response_time (seconds).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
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

    def get_queries_and_answers(self, page: int = 1, per_page: int = 20, days: int | None = None,
                                language: str | None = None):
        """
        Get paginated queries with answers and source tags.

        Args:
            page: The page to return, starting at 1.
            per_page: How many queries make up one page.
            days: Only include queries from this many days back from today.
                None (the default) includes every query.
            language: Only include queries asked in this kiosk language ('en'
                or 'es'). None (the default) includes every language.

        Returns:
            A dict with keys:
              'queries': DictCursor rows for this page, newest first, with id,
                timestamp, query_text, response_time, success, error_message,
                query_variations, sources, answer_text, language and source_tags (the
                JSONB list of per-source tag dicts, or None);
              'total_count': the number of queries matching days and language;
              'total_pages': the number of pages (0 if there are no queries);
              'current_page': the page that was asked for.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    conditions, params = [], ()
                    if days is not None:
                        conditions.append("timestamp >= CURRENT_DATE - %s")
                        params += (days,)
                    if language:
                        conditions.append("language = %s")
                        params += (language,)
                    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
                    cur.execute(f"SELECT COUNT(*) FROM queries {where}", params)
                    total_count = cur.fetchone()[0]

                    offset = (page - 1) * per_page
                    cur.execute(f"""
                        SELECT id, timestamp, query_text, response_time, success,
                               error_message, query_variations, sources,
                               answer_text, source_tags, language
                        FROM queries
                        {where}
                        ORDER BY timestamp DESC
                        LIMIT %s OFFSET %s
                    """, params + (per_page, offset))

                    return {
                        'queries': cur.fetchall(),
                        'total_count': total_count,
                        'total_pages': (total_count + per_page - 1) // per_page,
                        'current_page': page
                    }
        except Exception as e:
            logger.error(f"Error getting queries and answers: {str(e)}")
            raise

    # ── Research analytics ────────────────────────────────────────────────

    def get_hourly_distribution(self, days: int = 30):
        """
        Queries grouped by hour of day (0-23) over the last N days.

        Args:
            days: How many days back from today to include.

        Returns:
            Always 24 dicts, hours 0 to 23 in order, each with 'hour' and
            'query_count' (0 for hours with no queries).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    cur.execute("""
                        SELECT EXTRACT(HOUR FROM timestamp)::int AS hour,
                               COUNT(*) AS query_count
                        FROM queries
                        WHERE timestamp >= CURRENT_DATE - %s
                        GROUP BY hour
                        ORDER BY hour
                    """, (days,))
                    rows = {r['hour']: r['query_count'] for r in cur.fetchall()}
                    # Fill missing hours with 0
                    return [{'hour': h, 'query_count': rows.get(h, 0)} for h in range(24)]
        except Exception as e:
            logger.error(f"Error getting hourly distribution: {str(e)}")
            raise

    def get_dayofweek_distribution(self, days: int = 30):
        """
        Queries grouped by day of week over the last N days.

        Args:
            days: How many days back from today to include.

        Returns:
            Always 7 dicts, Sunday first, each with 'day' (e.g. "Monday"),
            'dow' (0 = Sunday to 6 = Saturday, as PostgreSQL counts) and
            'query_count' (0 for days with no queries).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        day_names = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    cur.execute("""
                        SELECT EXTRACT(DOW FROM timestamp)::int AS dow,
                               COUNT(*) AS query_count
                        FROM queries
                        WHERE timestamp >= CURRENT_DATE - %s
                        GROUP BY dow
                        ORDER BY dow
                    """, (days,))
                    rows = {r['dow']: r['query_count'] for r in cur.fetchall()}
                    return [{'day': day_names[d], 'dow': d,
                             'query_count': rows.get(d, 0)} for d in range(7)]
        except Exception as e:
            logger.error(f"Error getting day-of-week distribution: {str(e)}")
            raise

    def get_topic_frequency(self, days: int = 30):
        """
        Extract and count topic strings from source_tags JSONB column.

        Each source of each answer counts once, so a topic shared by two sources
        of the same answer counts twice.

        Args:
            days: How many days back from today to include.

        Returns:
            Up to 20 dicts {'topic': str, 'count': int} sorted by count desc.
            Empty if no answers in the period had topic tags.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    cur.execute("""
                        SELECT tag_item->>'topics' AS topic, COUNT(*) AS cnt
                        FROM queries,
                             jsonb_array_elements(source_tags) AS tag_item
                        WHERE timestamp >= CURRENT_DATE - %s
                          AND source_tags IS NOT NULL
                          AND tag_item->>'topics' IS NOT NULL
                          AND tag_item->>'topics' != ''
                        GROUP BY topic
                        ORDER BY cnt DESC
                        LIMIT 20
                    """, (days,))
                    return [{'topic': r['topic'], 'count': r['cnt']} for r in cur.fetchall()]
        except Exception as e:
            logger.error(f"Error getting topic frequency: {str(e)}")
            raise

    def get_keyword_frequency(self, days: int = 30):
        """
        Split keyword strings from source_tags JSONB and count individual terms.

        Each source's comma-separated 'keywords' string is split and trimmed;
        each term counts once per source it appears in.

        Args:
            days: How many days back from today to include.

        Returns:
            Up to 30 dicts {'keyword': str, 'count': int} sorted by count desc.
            Empty if no answers in the period had keyword tags.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    cur.execute("""
                        SELECT trim(kw) AS keyword, COUNT(*) AS cnt
                        FROM queries,
                             jsonb_array_elements(source_tags) AS tag_item,
                             unnest(string_to_array(tag_item->>'keywords', ',')) AS kw
                        WHERE timestamp >= CURRENT_DATE - %s
                          AND source_tags IS NOT NULL
                          AND tag_item->>'keywords' IS NOT NULL
                        GROUP BY keyword
                        HAVING trim(kw) != ''
                        ORDER BY cnt DESC
                        LIMIT 30
                    """, (days,))
                    return [{'keyword': r['keyword'], 'count': r['cnt']} for r in cur.fetchall()]
        except Exception as e:
            logger.error(f"Error getting keyword frequency: {str(e)}")
            raise

    def get_research_summary(self, days: int = 30):
        """
        High-level summary stats for the research page header.

        Args:
            days: How many days back from today to include.

        Returns:
            One DictCursor row with keys total_queries, successful,
            avg_response_time (seconds, rounded to 2 places), first_query and
            last_query (timestamps), english and spanish (questions asked in
            each kiosk language). With no queries in the period, the counts
            are 0 and the other values are None.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    cur.execute("""
                        SELECT
                            COUNT(*) AS total_queries,
                            SUM(CASE WHEN success THEN 1 ELSE 0 END) AS successful,
                            ROUND(AVG(response_time)::numeric, 2) AS avg_response_time,
                            MIN(timestamp) AS first_query,
                            MAX(timestamp) AS last_query,
                            COUNT(*) FILTER (WHERE language = 'en') AS english,
                            COUNT(*) FILTER (WHERE language = 'es') AS spanish
                        FROM queries
                        WHERE timestamp >= CURRENT_DATE - %s
                    """, (days,))
                    return cur.fetchone()
        except Exception as e:
            logger.error(f"Error getting research summary: {str(e)}")
            raise

    def get_research_export(self, days: int = 90):
        """
        Return all query/answer data as a CSV string for download.

        Columns: id, date, time, day_of_week, language, query, answer,
                 response_time_s, success, topics, keywords, services, sources
        Rows are newest first. The topics, keywords and services of all of a
        query's sources are joined with "; ", and its sources with " | ".

        Args:
            days: How many days back from today to include.

        Returns:
            The CSV text, including the header row (only the header if there
            were no queries in the period).

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        day_names = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    cur.execute("""
                        SELECT id, timestamp, query_text, answer_text,
                               response_time, success, sources, source_tags, language
                        FROM queries
                        WHERE timestamp >= CURRENT_DATE - %s
                        ORDER BY timestamp DESC
                    """, (days,))
                    rows = cur.fetchall()

            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow([
                'id', 'date', 'time', 'day_of_week', 'language',
                'query', 'answer',
                'response_time_s', 'success',
                'topics', 'keywords', 'services', 'sources'
            ])

            for row in rows:
                ts = row['timestamp']
                tags = row['source_tags'] or []
                # Aggregate tag fields across all sources for this query
                all_topics = '; '.join(filter(None, [t.get('topics', '') for t in tags]))
                all_keywords = '; '.join(filter(None, [t.get('keywords', '') for t in tags]))
                all_services = '; '.join(filter(None, [t.get('services', '') for t in tags]))
                sources_str = ' | '.join(row['sources'] or [])

                writer.writerow([
                    row['id'],
                    ts.strftime('%Y-%m-%d'),
                    ts.strftime('%H:%M:%S'),
                    day_names[ts.weekday() + 1 if ts.weekday() < 6 else 0],  # Mon=0→Mon
                    row['language'],
                    row['query_text'],
                    row['answer_text'] or '',
                    f"{row['response_time']:.2f}" if row['response_time'] else '',
                    'yes' if row['success'] else 'no',
                    all_topics,
                    all_keywords,
                    all_services,
                    sources_str,
                ])

            return output.getvalue()
        except Exception as e:
            logger.error(f"Error building research export: {str(e)}")
            raise

    def get_response_time_stats(self, days: int = 7):
        """
        Get response time statistics and anomalies for the specified number of days.

        Args:
            days: How many days back from today to include.

        Returns:
            A dict with keys:
              'daily_stats': one DictCursor row per day, oldest first, with date,
                avg_response_time (seconds) and query_count;
              'overall_stats': one row with overall_avg, stddev, min_time and
                max_time (seconds; None if there were no queries);
              'anomalies': rows with timestamp, query_text and response_time for
                queries more than 2 standard deviations slower than the mean,
                newest first.

        Raises:
            Exception: Any database error is logged and re-raised.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor(cursor_factory=DictCursor) as cur:
                    # Get daily average response times
                    cur.execute("""
                        SELECT date_trunc('day', timestamp)::date as date, 
                               AVG(response_time) as avg_response_time,
                               COUNT(*) as query_count
                        FROM queries
                        WHERE timestamp >= CURRENT_DATE - %s
                        GROUP BY date_trunc('day', timestamp)
                        ORDER BY date_trunc('day', timestamp) ASC   -- oldest first, for the chart
                    """, (days,))
                    daily_stats = cur.fetchall()

                    # Calculate overall statistics
                    cur.execute("""
                        SELECT 
                            AVG(response_time) as overall_avg,
                            STDDEV(response_time) as stddev,
                            MIN(response_time) as min_time,
                            MAX(response_time) as max_time
                        FROM queries
                        WHERE timestamp >= CURRENT_DATE - %s
                    """, (days,))
                    overall_stats = cur.fetchone()

                    # Identify anomalies (queries with response time > 2 standard deviations from mean)
                    cur.execute("""
                        SELECT timestamp, query_text, response_time
                        FROM queries
                        WHERE timestamp >= CURRENT_DATE - %s
                        AND response_time > (
                            SELECT AVG(response_time) + 2 * STDDEV(response_time)
                            FROM queries
                            WHERE timestamp >= CURRENT_DATE - %s
                        )
                        ORDER BY timestamp DESC
                    """, (days, days))
                    anomalies = cur.fetchall()

                    return {
                        'daily_stats': daily_stats,
                        'overall_stats': overall_stats,
                        'anomalies': anomalies
                    }
        except Exception as e:
            logger.error(f"Error getting response time stats: {str(e)}")
            raise

    def cleanup_test_data(self, start_date: str, end_date: str):
        """Remove test data from the database within a specified date range.

        Deletes matching rows from queries, error_logs and usage_stats. Both
        dates are inclusive. This cannot be undone.

        Args:
            start_date (str): Start date in 'YYYY-MM-DD' format
            end_date (str): End date in 'YYYY-MM-DD' format

        Returns:
            dict: Statistics about the cleanup operation, with keys
            'queries_removed', 'errors_removed' and 'stats_removed' (rows
            deleted from each table) and 'date_range' ("start to end").

        Raises:
            Exception: Any database error is logged and re-raised; nothing is
                deleted in that case.
        """
        try:
            with psycopg2.connect(**self.conn_params) as conn:
                with conn.cursor() as cur:
                    # Get counts before deletion
                    cur.execute("""
                        SELECT COUNT(*) FROM queries WHERE timestamp::date BETWEEN %s AND %s
                    """, (start_date, end_date))
                    queries_before = cur.fetchone()[0]
                    
                    cur.execute("""
                        SELECT COUNT(*) FROM error_logs WHERE timestamp::date BETWEEN %s AND %s
                    """, (start_date, end_date))
                    errors_before = cur.fetchone()[0]
                    
                    cur.execute("""
                        SELECT COUNT(*) FROM usage_stats WHERE date BETWEEN %s AND %s
                    """, (start_date, end_date))
                    stats_before = cur.fetchone()[0]
                    
                    # Delete data from queries table
                    cur.execute("""
                        DELETE FROM queries WHERE timestamp::date BETWEEN %s AND %s
                    """, (start_date, end_date))
                    
                    # Delete data from error_logs table
                    cur.execute("""
                        DELETE FROM error_logs WHERE timestamp::date BETWEEN %s AND %s
                    """, (start_date, end_date))
                    
                    # Delete data from usage_stats table
                    cur.execute("""
                        DELETE FROM usage_stats WHERE date BETWEEN %s AND %s
                    """, (start_date, end_date))
                    
                    conn.commit()
                    
                    return {
                        'queries_removed': queries_before,
                        'errors_removed': errors_before,
                        'stats_removed': stats_before,
                        'date_range': f"{start_date} to {end_date}"
                    }
                    
        except Exception as e:
            logger.error(f"Error cleaning up test data: {str(e)}")
            raise 