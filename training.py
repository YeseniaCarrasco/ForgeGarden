"""Training sign-off for compost route volunteers.

New volunteers "Request training" with their first name, last name, and
email. The garden manager emails them from her own email app (the app never
sends email), sets the training date (training is always at 10:30 AM), and
then marks them trained or "Didn't attend", which lets them request again.
Only trained volunteers can book compost routes. Volunteers who booked routes
before this existed count as trained (see the trainings table in db.py).

Names and emails are shown only to the garden manager: those routes use
admin_required, so other users get 403 even if they guess the address. The
email is deleted once someone is marked trained.
"""
import re
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from auth import admin_required, login_required
from content import clean
from db import NOW_TEXT, IntegrityError, current_date, get_db
from volunteer import long_date

bp = Blueprint("training", __name__)

TRAINING_TIME = "10:30 AM"  # every training starts at this time
NAME_MAX = 50
EMAIL_MAX = 254
SCHEDULE_AHEAD_DAYS = 365  # how far ahead the manager can set a training date
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
# A deliberately plain address: letters, digits, and . _ + - before the @, and
# a dotted domain. Leaving out characters like ? & % = keeps the manager's
# mailto: link from carrying extra recipients or headers.
_EMAIL = re.compile(r"[A-Za-z0-9._+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,63}")

def latest_training(username):
    return get_db().execute(
        "SELECT * FROM trainings WHERE username = %s ORDER BY id DESC LIMIT 1", (username,),
    ).fetchone()


def is_trained(username):
    return get_db().execute(
        "SELECT 1 FROM trainings WHERE username = %s AND status = 'trained'", (username,),
    ).fetchone() is not None


def volunteer_names(usernames):
    """{username: "First Last (username)"} from each volunteer's trained
    record, for the garden manager's views only. Volunteers grandfathered in
    without a name on file show just their username."""
    rows = get_db().execute(
        "SELECT DISTINCT ON (username) username, first_name, last_name FROM trainings"
        " WHERE username = ANY(%s) AND status = 'trained' ORDER BY username, id DESC",
        (list(usernames),),
    ).fetchall()
    names = {r["username"]: f"{r['first_name']} {r['last_name']}".strip() for r in rows}
    return {u: f"{names[u]} ({u})" if names.get(u) else u for u in usernames}


def status_for(username):
    """The volunteer's training status, for their dashboard and training page.

    state is one of: none, requested, scheduled, trained, missed (marked
    "didn't attend"). date is the training date, if one is set.
    """
    row = latest_training(username)
    if row is None:
        return {"state": "none", "date": None, "time": TRAINING_TIME}
    day = row["training_date"] and date.fromisoformat(row["training_date"])
    state = {"no_show": "missed"}.get(row["status"], row["status"])
    return {"state": state, "date": day, "time": TRAINING_TIME}


def clean_name(form, field, label):
    value, err = clean(form, field, label, NAME_MAX)
    if not err and _CONTROL_CHARS.search(value):
        err = f"{label} can't contain line breaks or control characters."
    return value, err


def clean_email(form):
    value, err = clean(form, "email", "Email", EMAIL_MAX)
    if not err and not _EMAIL.fullmatch(value):
        err = "Please enter a valid email address, like name@example.com."
    return value, err


# ---- Volunteers ----

@bp.route("/training", methods=["GET", "POST"])
@login_required
def signup():
    username = session["username"]
    status = status_for(username)
    can_request = status["state"] in ("none", "missed")
    errors = []

    if request.method == "POST":
        if not can_request:
            flash("You've already requested training.", "error")
            return redirect(url_for("training.signup"))
        values = []
        for check in (lambda f: clean_name(f, "first_name", "First name"),
                      lambda f: clean_name(f, "last_name", "Last name"),
                      clean_email):
            value, err = check(request.form)
            values.append(value)
            errors += [err] if err else []
        if not errors:
            first, last, email = values
            db = get_db()
            try:
                # An earlier "didn't attend" request's email isn't needed any more.
                db.execute(
                    "UPDATE trainings SET email = NULL WHERE username = %s AND status = 'no_show'",
                    (username,),
                )
                db.execute(
                    "INSERT INTO trainings (username, first_name, last_name, email)"
                    " VALUES (%s, %s, %s, %s)",
                    (username, first, last, email),
                )
                db.commit()
            except IntegrityError:  # one open-or-trained row per volunteer
                db.rollback()
                flash("You've already requested training.", "error")
                return redirect(url_for("training.signup"))
            flash("Training requested. The garden manager will email you with available days.",
                  "success")
            return redirect(url_for("dashboard"))

    return render_template(
        "training.html", status=status, can_request=can_request, errors=errors,
    ), (400 if errors else 200)


# ---- Garden manager ----

def pending_count():
    return get_db().execute(
        "SELECT COUNT(*) AS n FROM trainings WHERE status IN ('requested', 'scheduled')"
    ).fetchone()["n"]


@bp.route("/manager/trainings")
@admin_required
def manager_list():
    rows = get_db().execute(
        "SELECT id, username, first_name, last_name, email, training_date, created_at, emailed_at"
        " FROM trainings WHERE status IN ('requested', 'scheduled') ORDER BY created_at, id"
    ).fetchall()
    trainees = [
        {**r, "day": r["training_date"] and date.fromisoformat(r["training_date"])}
        for r in rows
    ]
    today = current_date()
    return render_template(
        "manager_trainings.html", trainees=trainees, training_time=TRAINING_TIME,
        min_date=today, max_date=today + timedelta(days=SCHEDULE_AHEAD_DAYS),
    )


def _not_open(db, tid):
    """After an UPDATE matched nothing: 404 for an unknown id, else explain."""
    if db.execute("SELECT 1 FROM trainings WHERE id = %s", (tid,)).fetchone() is None:
        abort(404)
    flash("That training was already confirmed.", "error")
    return redirect(url_for("training.manager_list"))


@bp.route("/manager/trainings/<int:tid>/date", methods=["POST"])
@admin_required
def set_date(tid):
    today = current_date()
    latest = today + timedelta(days=SCHEDULE_AHEAD_DAYS)
    try:
        day = date.fromisoformat(request.form.get("training_date", ""))
    except ValueError:
        day = None
    if day is None or not today <= day <= latest:
        flash(f"Please choose a training date between today and {latest.isoformat()}.", "error")
        return redirect(url_for("training.manager_list"))
    db = get_db()
    updated = db.execute(
        "UPDATE trainings SET training_date = %s, status = 'scheduled'"
        " WHERE id = %s AND status IN ('requested', 'scheduled')",
        (day.isoformat(), tid),
    ).rowcount
    db.commit()
    if not updated:
        return _not_open(db, tid)
    flash(f"Training set for {long_date(day)} at {TRAINING_TIME}.", "success")
    return redirect(url_for("training.manager_list"))


@bp.route("/manager/trainings/<int:tid>/emailed", methods=["POST"])
@admin_required
def set_emailed(tid):
    """The manager's "Emailed" checkbox. Checked keeps the first time it was
    marked; unchecked clears it. Only for open requests."""
    emailed = request.form.get("emailed") == "1"
    db = get_db()
    updated = db.execute(
        f"UPDATE trainings SET emailed_at = CASE WHEN %s THEN COALESCE(emailed_at, {NOW_TEXT}) END"
        " WHERE id = %s AND status IN ('requested', 'scheduled')",
        (emailed, tid),
    ).rowcount
    db.commit()
    if not updated:
        return _not_open(db, tid)
    return redirect(url_for("training.manager_list", _anchor=f"trainee-{tid}"))


def decide(tid, new_status, message):
    """Record the manager's decision on an open request. Marking someone
    trained deletes their email, since it's no longer needed."""
    db = get_db()
    updated = db.execute(
        f"UPDATE trainings SET status = %s, decided_at = {NOW_TEXT}, decided_by = %s,"
        " email = CASE WHEN %s THEN NULL ELSE email END"
        " WHERE id = %s AND status IN ('requested', 'scheduled')",
        (new_status, session["username"], new_status == "trained", tid),
    ).rowcount
    db.commit()
    if not updated:
        return _not_open(db, tid)
    flash(message, "success")
    return redirect(url_for("training.manager_list"))


@bp.route("/manager/trainings/<int:tid>/trained", methods=["POST"])
@admin_required
def mark_trained(tid):
    return decide(tid, "trained", "Marked as trained. They can now sign up for compost routes.")


@bp.route("/manager/trainings/<int:tid>/no-show", methods=["POST"])
@admin_required
def mark_no_show(tid):
    return decide(tid, "no_show", "Marked as didn't attend. They can request training again.")
