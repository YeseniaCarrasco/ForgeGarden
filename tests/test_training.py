"""Training sign-off: volunteers sign up for a training day, the garden manager
confirms it, and only trained volunteers can book compost routes."""
from datetime import timedelta

import pytest

from conftest import TEST_DATABASE_URL
from helpers import TODAY, login, make_app

TRAINING_DAY = TODAY + timedelta(days=2)
ROUTE_DAY = (TODAY + timedelta(days=5)).isoformat()


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def client(app):
    return app.test_client()


def sign_up_for_training(client, first="Bob", last="Builder", day=TRAINING_DAY):
    return client.post("/training", data={
        "first_name": first, "last_name": last,
        "training_date": day if isinstance(day, str) else day.isoformat(),
    })


def rows(app, sql="SELECT * FROM trainings ORDER BY id", params=()):
    from db import get_db
    with app.app_context():
        return [dict(r) for r in get_db().execute(sql, params).fetchall()]


def set_today(app, day):
    app.config["TODAY"] = day


# ---- The full workflow ----

def test_full_workflow(app, client):
    login(client, "bob")
    dash = client.get("/dashboard").get_data(as_text=True)
    assert "Not trained yet" in dash and 'href="/training"' in dash
    # Untrained: compost routes are refused.
    assert b"Compost routes are for trained volunteers" in client.get(f"/calendar/compost/{ROUTE_DAY}").data

    # 1. Bob signs up for a training day.
    assert sign_up_for_training(client).status_code == 302
    assert "Training scheduled" in client.get("/dashboard").get_data(as_text=True)
    client.post(f"/calendar/compost/{ROUTE_DAY}")
    assert rows(app, "SELECT * FROM compost_signups") == []  # still can't book routes

    # 2. Before the training day, the manager sees him as upcoming and can't confirm yet.
    login(client, "alice")
    assert "Pending trainees (1)" in client.get("/dashboard").get_data(as_text=True)
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert "Bob Builder" in page and "bob" in page and "Upcoming" in page
    [t] = rows(app)
    client.post(f"/manager/trainings/{t['id']}/trained")
    assert rows(app)[0]["status"] == "scheduled"

    # 3. After the training day, Bob is waiting for confirmation.
    set_today(app, TRAINING_DAY + timedelta(days=1))
    login(client, "bob")
    assert "Waiting for confirmation" in client.get("/dashboard").get_data(as_text=True)

    # 4. The manager marks him trained.
    login(client, "alice")
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert "Mark trained" in page and "Didn't attend" in page
    resp = client.post(f"/manager/trainings/{t['id']}/trained", follow_redirects=True)
    assert "Marked as trained" in resp.get_data(as_text=True)
    assert "No pending trainees" in client.get("/manager/trainings").get_data(as_text=True)

    # 5. Bob is trained and can book a route.
    login(client, "bob")
    assert "Trained." in client.get("/dashboard").get_data(as_text=True)
    assert client.post(f"/calendar/compost/{ROUTE_DAY}").status_code == 302
    assert rows(app, "SELECT username FROM compost_signups") == [{"username": "bob"}]
    # A trained volunteer can't sign up for training again.
    assert b"Sign up for training" not in client.get("/training").data


def test_didnt_attend_lets_them_choose_another_day(app, client):
    login(client, "bob")
    sign_up_for_training(client)
    set_today(app, TRAINING_DAY)  # on the training day itself, the manager can decide
    login(client, "alice")
    [t] = rows(app)
    client.post(f"/manager/trainings/{t['id']}/no-show")

    login(client, "bob")
    assert "Training not completed" in client.get("/dashboard").get_data(as_text=True)
    assert b"Compost routes are for trained volunteers" in client.get(f"/calendar/compost/{ROUTE_DAY}").data
    assert b"Sign up for training" in client.get("/training").data
    assert sign_up_for_training(client, day=TRAINING_DAY + timedelta(days=3)).status_code == 302
    assert [r["status"] for r in rows(app)] == ["no_show", "scheduled"]  # history is kept
    assert "Training scheduled" in client.get("/dashboard").get_data(as_text=True)


def test_one_training_day_at_a_time(app, client):
    login(client, "bob")
    sign_up_for_training(client)
    sign_up_for_training(client, day=TRAINING_DAY + timedelta(days=1))
    assert len(rows(app)) == 1
    assert b"Sign up for training" not in client.get("/training").data


def test_decision_can_only_be_made_once(app, client):
    login(client, "bob")
    sign_up_for_training(client)
    set_today(app, TRAINING_DAY)
    login(client, "alice")
    [t] = rows(app)
    client.post(f"/manager/trainings/{t['id']}/trained")
    resp = client.post(f"/manager/trainings/{t['id']}/no-show", follow_redirects=True)
    assert "already confirmed" in resp.get_data(as_text=True)
    assert rows(app)[0]["status"] == "trained"
    assert client.post("/manager/trainings/999/trained").status_code == 404


# ---- Who can see and do what ----

@pytest.mark.parametrize("username", ["bob", "carol"])
def test_non_managers_get_403(app, client, username):
    login(client, "bob")
    sign_up_for_training(client)
    set_today(app, TRAINING_DAY)
    [t] = rows(app)
    login(client, username)
    assert client.get("/manager/trainings").status_code == 403
    assert client.post(f"/manager/trainings/{t['id']}/trained").status_code == 403
    assert client.post(f"/manager/trainings/{t['id']}/no-show").status_code == 403
    assert rows(app)[0]["status"] == "scheduled"  # nothing changed
    assert "Pending trainees" not in client.get("/dashboard").get_data(as_text=True)


def test_logged_out_visitors_are_sent_to_login(app, client):
    login(client, "bob")
    sign_up_for_training(client)
    [t] = rows(app)
    client.post("/logout")
    for method, path in [("get", "/training"), ("post", "/training"),
                         ("get", "/manager/trainings"),
                         ("post", f"/manager/trainings/{t['id']}/trained"),
                         ("post", f"/manager/trainings/{t['id']}/no-show")]:
        resp = getattr(client, method)(path)
        assert resp.status_code == 302, path
        assert resp.headers["Location"].startswith("/login?next="), path
    assert rows(app)[0]["status"] == "scheduled"


def test_names_are_shown_only_to_the_manager(app, client):
    login(client, "bob")
    sign_up_for_training(client, first="Roberta", last="Quillfeather")
    set_today(app, TRAINING_DAY + timedelta(days=1))
    for username in ["bob", "carol"]:
        login(client, username)
        for path in ["/dashboard", "/training", "/calendar", f"/calendar/compost/{ROUTE_DAY}"]:
            page = client.get(path).get_data(as_text=True)
            assert "Roberta" not in page and "Quillfeather" not in page, (username, path)
    client.post("/logout")
    for path in ["/", "/calendar", "/plant-help/", "/farmstand/"]:
        assert "Quillfeather" not in client.get(path).get_data(as_text=True)
    login(client, "alice")
    assert "Roberta Quillfeather" in client.get("/manager/trainings").get_data(as_text=True)


# ---- Validation ----

@pytest.mark.parametrize("first, last, day, message", [
    ("", "Builder", TRAINING_DAY, "First name is required"),
    ("   ", "Builder", TRAINING_DAY, "First name is required"),
    ("Bob", "", TRAINING_DAY, "Last name is required"),
    ("B" * 51, "Builder", TRAINING_DAY, "50 characters or fewer"),
    ("Bob", "B" * 51, TRAINING_DAY, "50 characters or fewer"),
    ("Bob\nSmith", "Builder", TRAINING_DAY, "line breaks or control characters"),
    ("Bob", "Build\x00er", TRAINING_DAY, "line breaks or control characters"),
    ("Bob", "Builder", "", "choose a training day"),
    ("Bob", "Builder", "not-a-date", "choose a training day"),
    ("Bob", "Builder", TODAY - timedelta(days=1), "between today and"),
    ("Bob", "Builder", TODAY + timedelta(days=91), "between today and"),
])
def test_invalid_sign_ups_are_rejected(app, client, first, last, day, message):
    login(client, "bob")
    resp = sign_up_for_training(client, first=first, last=last, day=day)
    assert resp.status_code == 400
    assert message in resp.get_data(as_text=True).replace("&#39;", "'")
    assert rows(app) == []


def test_names_are_trimmed_and_limits_allow_50(app, client):
    login(client, "bob")
    assert sign_up_for_training(client, first="  Bob  ", last="B" * 50, day=TODAY).status_code == 302
    [t] = rows(app)
    assert t["first_name"] == "Bob" and t["last_name"] == "B" * 50


# ---- Stored in the database ----

def test_data_persists_in_the_database(app, client, tmp_path):
    login(client, "bob")
    sign_up_for_training(client)
    [t] = rows(app)
    assert {k: t[k] for k in ["username", "first_name", "last_name", "training_date", "status"]} == {
        "username": "bob", "first_name": "Bob", "last_name": "Builder",
        "training_date": TRAINING_DAY.isoformat(), "status": "scheduled",
    }
    assert t["created_at"] and t["decided_at"] is None

    set_today(app, TRAINING_DAY)
    login(client, "alice")
    client.post(f"/manager/trainings/{t['id']}/trained")
    [t] = rows(app)
    assert t["status"] == "trained" and t["decided_by"] == "alice" and t["decided_at"]

    # A fresh app (like after a restart) reads the same data.
    fresh = make_app(tmp_path / "again").test_client()
    login(fresh, "bob")
    assert "Trained." in fresh.get("/dashboard").get_data(as_text=True)


def test_volunteers_with_existing_routes_count_as_trained(app):
    import db
    from db import connect, init_db

    with connect(TEST_DATABASE_URL) as conn:
        conn.execute("INSERT INTO compost_signups (route_date, username, training_date)"
                     " VALUES ('2026-11-01', 'carol', '2026-10-30'), ('2026-11-05', 'carol', NULL)")
    db._initialized.discard(TEST_DATABASE_URL)  # run startup again, as after a deploy
    init_db(TEST_DATABASE_URL)
    db._initialized.discard(TEST_DATABASE_URL)
    init_db(TEST_DATABASE_URL)  # running it twice changes nothing

    [t] = rows(app)
    assert t["username"] == "carol" and t["status"] == "trained" and t["decided_by"] == "grandfathered"
    assert t["training_date"] == "2026-10-30" and t["first_name"] == ""
    client = app.test_client()
    login(client, "carol")
    assert b"Sign up for this route" in client.get(f"/calendar/compost/{ROUTE_DAY}").data
