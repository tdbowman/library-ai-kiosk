"""
Admin Dashboard for the library kiosk (Flask)
---------------------------------------------
Password-protected pages over the kiosk's analytics database (library_stats):
usage and error overview, query history, response times, research analytics
with CSV export, and a tool to delete test data by date range.

Runs as a service: a LaunchAgent (deploy/launchd/edu.example.kiosk.admin.plist)
or systemd unit (deploy/systemd/library-kiosk-admin.service) -> run-admin.sh ->
gunicorn over HTTPS on port 5000 (certificate in ../certs/).
Settings (DB_*, ADMIN_USERNAME, ADMIN_PASSWORD, ADMIN_SECRET_KEY) come from the
kiosk's .env in the parent folder; it will not start without the admin ones.
The library's name comes from ../institution.json.

Manual start for development:
    cd admin_dashboard && ../venv/bin/python -m flask run --port 5055
"""
from flask import Flask, render_template, request, redirect, url_for, flash, session, Response
from functools import wraps
from pathlib import Path
import hmac
import json
import os

from dotenv import load_dotenv

# Load the kiosk's .env (one folder up) before anything reads settings, so the
# dashboard works however it is started (gunicorn, flask run, python app.py)
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from db_utils import DatabaseManager  # noqa: E402  (needs the settings above)

# Refuse to start without real credentials: a missing password must never mean
# "anyone can log in", and a known secret key would let anyone forge a session.
_PLACEHOLDERS = {'', 'change-me', 'your-secret-key-here'}
for _key in ('ADMIN_USERNAME', 'ADMIN_PASSWORD', 'ADMIN_SECRET_KEY'):
    if os.getenv(_key, '').strip() in _PLACEHOLDERS:
        raise RuntimeError(f"Set {_key} in .env before starting the admin dashboard (see .env.example).")

app = Flask(__name__)
app.secret_key = os.getenv('ADMIN_SECRET_KEY')
# Browsers don't send the login cookie with requests started by other sites, so a
# malicious page can't submit the dashboard's forms (e.g. "delete test data") for you
app.config.update(SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_HTTPONLY=True)
db = DatabaseManager()

# The library's name for page headings (institution.json in the kiosk folder)
_INSTITUTION = json.loads((Path(__file__).resolve().parent.parent / "institution.json").read_text())


@app.context_processor
def library_names():
    """
    Make the library's name available to every page template.

    Returns:
        {"library_name": ..., "institution_name": ...} from institution.json.
    """
    return {"library_name": _INSTITUTION.get("library_name", "Library"),
            "institution_name": _INSTITUTION.get("institution_name", "")}


def _int_arg(name: str, default: int, low: int = 1, high: int = 3650) -> int:
    """
    Read a whole-number query-string argument, kept within a sensible range.

    Args:
        name: Argument name, e.g. "days".
        default: Value when the argument is missing or not a number.
        low: Smallest value allowed.
        high: Largest value allowed.

    Returns:
        The number, clamped to [low, high].
    """
    try:
        return max(low, min(high, int(request.args.get(name, default))))
    except ValueError:
        return default


def login_required(f):
    """
    Decorator for pages that need a logged-in administrator.

    Args:
        f: The view function to protect.

    Returns:
        A view that redirects to the login page when nobody is logged in.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        """Run the view if logged in, otherwise redirect to /login."""
        if 'logged_in' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

@app.route('/login', methods=['GET', 'POST'])
def login():
    """
    Show the login form, and log in on a correct username and password.

    Returns:
        The login page, or a redirect to the dashboard after a successful login.
    """
    if request.method == 'POST':
        username = request.form.get('username', '')
        password = request.form.get('password', '')
        # compare_digest takes the same time whether or not the start matches
        ok_user = hmac.compare_digest(username.encode(), os.getenv('ADMIN_USERNAME', '').encode())
        ok_pass = hmac.compare_digest(password.encode(), os.getenv('ADMIN_PASSWORD', '').encode())
        if ok_user and ok_pass:
            session.clear()
            session['logged_in'] = True
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid credentials', 'error')
    
    return render_template('login.html')

@app.route('/logout')
def logout():
    """Log out and return to the login page."""
    session.pop('logged_in', None)
    return redirect(url_for('login'))

@app.route('/')
@login_required
def dashboard():
    """
    Overview page: usage, errors, recent errors and failed questions.

    Query string: days (default 30), the period the statistics cover.

    Returns:
        The rendered dashboard.html page, with daily usage and error counts for
        the period and the 10 most recent errors and failed questions.
    """
    days = _int_arg('days', 30)
    
    usage_stats = db.get_usage_stats(days)
    error_stats = db.get_error_stats(days)
    recent_errors = db.get_recent_errors(10)
    failed_queries = db.get_failed_queries(10)
    
    return render_template('dashboard.html',
                         usage_stats=usage_stats,
                         error_stats=error_stats,
                         recent_errors=recent_errors,
                         failed_queries=failed_queries,
                         days=days)

@app.route('/queries')
@login_required
def queries():
    """
    Question history: each question with its answer, newest first.

    Query string: page (default 1) and per_page (default 20, at most 200).

    Returns:
        The rendered queries.html page for the requested page of questions.
    """
    page = _int_arg('page', 1, high=100000)
    per_page = _int_arg('per_page', 20, high=200)
    
    queries_data = db.get_queries_and_answers(page, per_page)
    
    return render_template('queries.html',
                         queries_data=queries_data)

@app.route('/response-times')
@login_required
def response_times():
    """
    Response-time statistics and distribution.

    Query string: days (default 7).

    Returns:
        The rendered response_times.html page: daily averages, overall figures
        and unusually slow questions for the period.
    """
    days = _int_arg('days', 7)
    response_stats = db.get_response_time_stats(days)
    return render_template('response_times.html',
                         response_stats=response_stats,
                         days=days)

@app.route('/research')
@login_required
def research():
    """
    Research analytics page: when people ask, which topics and keywords come up.

    Also lists the questions and answers from the same period, 25 to a page,
    optionally only those asked in one kiosk language.

    Query string: days (default 30), page (default 1) and language ("en" or
    "es"; anything else lists every language).

    Returns:
        The rendered research.html page.
    """
    days = _int_arg('days', 30)
    page = _int_arg('page', 1, high=100000)
    per_page = 25

    summary = db.get_research_summary(days)
    hourly = db.get_hourly_distribution(days)
    by_day = db.get_dayofweek_distribution(days)
    topics = db.get_topic_frequency(days)
    keywords = db.get_keyword_frequency(days)
    language = request.args.get('language') if request.args.get('language') in ('en', 'es') else None
    queries_data = db.get_queries_and_answers(page, per_page, days=days, language=language)

    return render_template('research.html',
                           summary=summary,
                           hourly=hourly,
                           by_day=by_day,
                           topics=topics,
                           keywords=keywords,
                           queries_data=queries_data,
                           days=days,
                           language=language)


@app.route('/export-research')
@login_required
def export_research():
    """
    Download questions, answers and tags as a CSV file.

    Query string: days (default 90).

    Returns:
        A CSV attachment named library_rag_research_<days>days.csv.
    """
    days = _int_arg('days', 90)
    csv_data = db.get_research_export(days)
    filename = f"library_rag_research_{days}days.csv"
    return Response(
        csv_data,
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={filename}'}
    )


@app.route('/cleanup-test-data', methods=['POST'])
@login_required
def cleanup_test_data():
    """
    Delete analytics records (questions, errors, daily totals) between two dates.

    For example, questions asked while testing. Form fields: start_date,
    end_date (YYYY-MM-DD), both inclusive. Errors are shown as a message
    rather than raised.

    Returns:
        A redirect to the dashboard, with a message saying what was removed.
    """
    try:
        start_date = request.form.get('start_date')
        end_date = request.form.get('end_date')
        
        if not start_date or not end_date:
            flash('Please provide both start and end dates', 'error')
            return redirect(url_for('dashboard'))
            
        stats = db.cleanup_test_data(start_date, end_date)
        flash(f"Successfully removed {stats['queries_removed']} queries, {stats['errors_removed']} errors, and {stats['stats_removed']} stats from {stats['date_range']}", 'success')
        return redirect(url_for('dashboard'))
        
    except Exception as e:
        flash(f"Error cleaning up test data: {str(e)}", 'error')
        return redirect(url_for('dashboard'))

if __name__ == '__main__':
    # Development only, on this computer; run-admin.sh serves it properly (HTTPS, gunicorn)
    app.run(host='127.0.0.1', port=5000) 