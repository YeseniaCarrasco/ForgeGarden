"""Training sign-off for compost route volunteers.

New volunteers sign up for a training day with their first and last name.
After the training day, the garden manager confirms who was actually trained
("Mark trained") or records that they didn't come ("Didn't attend"), which
lets them pick another training day. Only trained volunteers can book compost
routes. Volunteers who booked routes before this existed count as trained
(see the trainings table in db.py).

Names and the trainee list are shown only to the garden manager: those routes
use admin_required, so other users get 403 even if they guess the address.
"""
import re
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from auth import admin_required, login_required
from content import clean
from db import NOW_TEXT, IntegrityError, current_date, get_db
from volunteer import long_date

bp = Blueprint("training", __name__)

NAME_MAX = 50
BOOK_AHEAD_DAYS = 90  # how far ahead a training day can be booked
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def latest_training(username):
    return get_db().execute(
        "SELECT * FROM trainings WHERE username = %s ORDER BY id DESC LIMIT 1", (username,),
    ).fetchone()


def is_trained(username):
    return get_db().execute(
        "SELECT 1 FROM trainings WHERE username = %s AND status = 'trained'", (username,),
    ).fetchone() is not None


def status_for(username):
    """The volunteer's training status, for their dashboard and training page.

    state is one of: none, scheduled, waiting (training day has passed, not
    confirmed yet), trained, missed (marked "didn't attend").
    """
    row = latest_training(username)
    if row is None:
        return {"state": "none", "date": None}
    day = date.fromisoformat(row["training_date"])
    if row["status"] == "trained":
        return {"state": "trained", "date": day}
    if row["status"] == "no_show":
        return {"state": "missed", "date": day}
    return {"state": "scheduled" if day >= current_date() else "waiting", "date": day}


def clean_name(form, field, label):
    value, err = clean(form, field, label, NAME_MAX)
    if not err and _CONTROL_CHARS.search(value):
        err = f"{label} can't contain line breaks or control characters."
    return value, err


# ---- Volunteers ----

@bp.route("/training", methods=["GET", "POST"])
@login_required
def signup():
    username = session["username"]
    status = status_for(username)
    today = current_date()
    latest = today + timedelta(days=BOOK_AHEAD_DAYS)
    can_sign_up = status["state"] in ("none", "missed")
    errors = []

    if request.method == "POST":
        if not can_sign_up:
            flash("You already have a training day.", "error")
            return redirect(url_for("training.signup"))
        first, err = clean_name(request.form, "first_name", "First name")
        errors += [err] if err else []
        last, err = clean_name(request.form, "last_name", "Last name")
        errors += [err] if err else []
        try:
            day = date.fromisoformat(request.form.get("training_date", ""))
        except ValueError:
            errors.append("Please choose a training day.")
        else:
            if not today <= day <= latest:
                errors.append(f"Your training day must be between today and {latest.isoformat()}.")
        if not errors:
            db = get_db()
            try:
                db.execute(
                    "INSERT INTO trainings (username, first_name, last_name, training_date)"
                    " VALUES (%s, %s, %s, %s)",
                    (username, first, last, day.isoformat()),
                )
                db.commit()
            except IntegrityError:  # one scheduled-or-trained row per volunteer
                db.rollback()
                flash("You already have a training day.", "error")
                return redirect(url_for("training.signup"))
            flash(f"You're signed up for training on {long_date(day)}.", "success")
            return redirect(url_for("dashboard"))

    return render_template(
        "training.html", status=status, can_sign_up=can_sign_up, errors=errors,
        min_date=today, max_date=latest,
    ), (400 if errors else 200)


# ---- Garden manager ----

def pending_count():
    return get_db().execute(
        "SELECT COUNT(*) AS n FROM trainings WHERE status = 'scheduled'"
    ).fetchone()["n"]


@bp.route("/manager/trainings")
@admin_required
def manager_list():
    rows = get_db().execute(
        "SELECT id, username, first_name, last_name, training_date FROM trainings"
        " WHERE status = 'scheduled' ORDER BY training_date, id"
    ).fetchall()
    today = current_date()
    trainees = [
        {**r, "day": date.fromisoformat(r["training_date"]),
         "can_decide": date.fromisoformat(r["training_date"]) <= today}
        for r in rows
    ]
    return render_template("manager_trainings.html", trainees=trainees)


def decide(tid, new_status, message):
    """Record the manager's decision on a scheduled training, on or after its day."""
    db = get_db()
    updated = db.execute(
        f"UPDATE trainings SET status = %s, decided_at = {NOW_TEXT}, decided_by = %s"
        " WHERE id = %s AND status = 'scheduled' AND training_date <= %s",
        (new_status, session["username"], tid, current_date().isoformat()),
    ).rowcount
    db.commit()
    if updated:
        flash(message, "success")
    else:
        row = db.execute("SELECT status FROM trainings WHERE id = %s", (tid,)).fetchone()
        if row is None:
            abort(404)
        if row["status"] != "scheduled":
            flash("That training was already confirmed.", "error")
        else:
            flash("You can confirm a training only on or after its training day.", "error")
    return redirect(url_for("training.manager_list"))


@bp.route("/manager/trainings/<int:tid>/trained", methods=["POST"])
@admin_required
def mark_trained(tid):
    return decide(tid, "trained", "Marked as trained. They can now sign up for compost routes.")


@bp.route("/manager/trainings/<int:tid>/no-show", methods=["POST"])
@admin_required
def mark_no_show(tid):
    return decide(tid, "no_show", "Marked as didn't attend. They can pick another training day.")
