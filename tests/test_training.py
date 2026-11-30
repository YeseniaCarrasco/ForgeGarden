"""Training sign-off: volunteers request training with their name and email,
the garden manager sets the training date and confirms it, and only trained
volunteers can book compost routes."""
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


def request_training(client, first="Bob", last="Builder", email="bob@example.com"):
    return client.post("/training", data={"first_name": first, "last_name": last, "email": email})


def set_date(client, tid, day=TRAINING_DAY):
    return client.post(f"/manager/trainings/{tid}/date", data={
        "training_date": day if isinstance(day, str) else day.isoformat(),
    }, follow_redirects=True)


def rows(app, sql="SELECT * FROM trainings ORDER BY id", params=()):
    from db import get_db
    with app.app_context():
        return [dict(r) for r in get_db().execute(sql, params).fetchall()]


def text(resp):
    return resp.get_data(as_text=True).replace("&#39;", "'")


def long_date(day):
    from volunteer import long_date as fmt
    return fmt(day)


# ---- The full workflow ----

def test_full_workflow(app, client):
    from content import short_date

    login(client, "bob")
    dash = client.get("/dashboard").get_data(as_text=True)
    assert "Not trained yet" in dash and 'href="/training"' in dash
    assert b"Compost routes are for trained volunteers" in client.get(f"/calendar/compost/{ROUTE_DAY}").data

    # 1. Bob requests training. No date is chosen by the volunteer.
    page = client.get("/training").get_data(as_text=True)
    assert "Request training" in page and 'name="training_date"' not in page
    assert request_training(client).status_code == 302
    assert "Requested:</strong> the garden manager will email you with available days" in \
        client.get("/dashboard").get_data(as_text=True)
    client.post(f"/calendar/compost/{ROUTE_DAY}")
    assert rows(app, "SELECT * FROM compost_signups") == []  # still can't book routes

    # 2. The manager sees the request with a mailto: link and the request date.
    login(client, "alice")
    assert "Pending trainees (1)" in client.get("/dashboard").get_data(as_text=True)
    [t] = rows(app)
    assert t["status"] == "requested" and t["training_date"] is None
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert "Bob Builder" in page and "<td>bob</td>" in page
    assert '<a href="mailto:bob@example.com">bob@example.com</a>' in page
    assert short_date(t["created_at"]) in page
    assert "Set date" in page and "Mark trained" in page and "Didn't attend" in page

    # 3. She sets the training date, then changes it.
    assert "Training set for" in text(set_date(client, t["id"]))
    login(client, "bob")
    assert f"Scheduled:</strong> {long_date(TRAINING_DAY)} at 10:30 AM" in \
        client.get("/dashboard").get_data(as_text=True)
    login(client, "alice")
    new_day = TRAINING_DAY + timedelta(days=7)
    set_date(client, t["id"], new_day)
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert f"{long_date(new_day)} at 10:30 AM" in page and "Change date" in page
    login(client, "bob")
    assert f"Scheduled:</strong> {long_date(new_day)} at 10:30 AM" in \
        client.get("/dashboard").get_data(as_text=True)

    # 4. She marks him trained. His email is deleted.
    login(client, "alice")
    resp = client.post(f"/manager/trainings/{t['id']}/trained", follow_redirects=True)
    assert "Marked as trained" in text(resp)
    assert "No pending trainees" in client.get("/manager/trainings").get_data(as_text=True)
    [t] = rows(app)
    assert t["status"] == "trained" and t["email"] is None and t["decided_by"] == "alice"

    # 5. Bob is trained and can book a route.
    login(client, "bob")
    assert "Trained." in client.get("/dashboard").get_data(as_text=True)
    assert client.post(f"/calendar/compost/{ROUTE_DAY}").status_code == 302
    assert rows(app, "SELECT username FROM compost_signups") == [{"username": "bob"}]
    assert b"Request training</button>" not in client.get("/training").data
    request_training(client)
    assert len(rows(app)) == 1  # a trained volunteer can't request again


def test_manager_can_decide_without_a_date(app, client):
    login(client, "bob")
    request_training(client)
    login(client, "alice")
    [t] = rows(app)
    client.post(f"/manager/trainings/{t['id']}/trained")
    [t] = rows(app)
    assert t["status"] == "trained" and t["email"] is None


def test_didnt_attend_lets_them_request_again(app, client):
    login(client, "bob")
    request_training(client, email="old@example.com")
    login(client, "alice")
    [t] = rows(app)
    set_date(client, t["id"])
    resp = client.post(f"/manager/trainings/{t['id']}/no-show", follow_redirects=True)
    assert "Marked as didn't attend" in text(resp)

    login(client, "bob")
    assert "Training not completed" in client.get("/dashboard").get_data(as_text=True)
    assert b"Compost routes are for trained volunteers" in client.get(f"/calendar/compost/{ROUTE_DAY}").data
    assert b"Request training</button>" in client.get("/training").data
    assert request_training(client, email="new@example.com").status_code == 302
    old, new = rows(app)
    assert (old["status"], new["status"]) == ("no_show", "requested")  # history is kept
    assert old["email"] is None and new["email"] == "new@example.com"  # the old email is gone
    assert "Requested:" in client.get("/dashboard").get_data(as_text=True)


def test_one_open_request_at_a_time(app, client):
    login(client, "bob")
    request_training(client)
    resp = request_training(client, email="other@example.com")
    assert resp.status_code == 302
    assert len(rows(app)) == 1
    assert b"Request training</button>" not in client.get("/training").data


def test_decision_can_only_be_made_once(app, client):
    login(client, "bob")
    request_training(client)
    login(client, "alice")
    [t] = rows(app)
    client.post(f"/manager/trainings/{t['id']}/trained")
    resp = client.post(f"/manager/trainings/{t['id']}/no-show", follow_redirects=True)
    assert "already confirmed" in text(resp)
    assert "already confirmed" in text(set_date(client, t["id"]))
    [t] = rows(app)
    assert t["status"] == "trained" and t["training_date"] is None
    assert client.post("/manager/trainings/999/trained").status_code == 404
    assert client.post("/manager/trainings/999/date", data={"training_date": TRAINING_DAY.isoformat()}).status_code == 404


@pytest.mark.parametrize("day", ["", "not-a-date", TODAY - timedelta(days=1), TODAY + timedelta(days=366)])
def test_invalid_training_dates_are_rejected(app, client, day):
    login(client, "bob")
    request_training(client)
    login(client, "alice")
    [t] = rows(app)
    assert "Please choose a training date" in text(set_date(client, t["id"], day))
    [t] = rows(app)
    assert t["status"] == "requested" and t["training_date"] is None


# ---- The "Emailed" checkbox ----

def mark_emailed(client, tid, checked=True):
    return client.post(f"/manager/trainings/{tid}/emailed",
                       data={"emailed": "1"} if checked else {})


def test_manager_can_mark_and_unmark_emailed(app, client, tmp_path):
    from content import month_day

    login(client, "bob")
    request_training(client)
    login(client, "alice")
    [t] = rows(app)
    assert t["emailed_at"] is None
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert 'name="emailed" value="1">' in page and "emailed-on" not in page  # unchecked, no date

    # Mark: saved with a timestamp, and the page shows it checked with the date.
    resp = mark_emailed(client, t["id"])
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/manager/trainings#trainee-{t['id']}")
    [t] = rows(app)
    first_marked = t["emailed_at"]
    assert first_marked
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert 'name="emailed" value="1" checked>' in page
    assert f"Emailed {month_day(first_marked)}" in page

    # Saving it again while checked keeps the original date.
    mark_emailed(client, t["id"])
    assert rows(app)[0]["emailed_at"] == first_marked

    # It persists for a freshly started app.
    fresh = make_app(tmp_path / "again").test_client()
    login(fresh, "alice")
    assert 'name="emailed" value="1" checked>' in fresh.get("/manager/trainings").get_data(as_text=True)

    # Unmark: cleared.
    mark_emailed(client, t["id"], checked=False)
    assert rows(app)[0]["emailed_at"] is None
    assert 'name="emailed" value="1">' in client.get("/manager/trainings").get_data(as_text=True)


def test_emailed_only_for_open_requests(app, client):
    login(client, "bob")
    request_training(client)
    login(client, "alice")
    [t] = rows(app)
    client.post(f"/manager/trainings/{t['id']}/trained")
    resp = client.post(f"/manager/trainings/{t['id']}/emailed", data={"emailed": "1"}, follow_redirects=True)
    assert "already confirmed" in text(resp)
    assert rows(app)[0]["emailed_at"] is None
    assert mark_emailed(client, 999).status_code == 404


def test_volunteers_do_not_see_emailed(app, client):
    login(client, "bob")
    request_training(client)
    login(client, "alice")
    [t] = rows(app)
    mark_emailed(client, t["id"])
    login(client, "bob")
    for path in ["/dashboard", "/training"]:
        assert "Emailed" not in client.get(path).get_data(as_text=True), path


def test_pending_trainees_layout(app, client):
    login(client, "bob")
    request_training(client)
    login(client, "alice")
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert 'class="card manager"' in page            # the wider card, only on this page
    assert '<div class="table-scroll">' in page       # scrolls sideways on phones
    assert "<th>Actions</th>" in page
    actions = page.split('<td class="actions">')[1].split("</td>")[0]
    for label in ['name="emailed"', "Save</button>", "Mark trained", "Didn't attend"]:
        assert label in actions                       # all inside the table's Actions column
    assert 'class="card manager"' not in client.get("/dashboard").get_data(as_text=True)


# ---- Who can see and do what ----

@pytest.mark.parametrize("username", ["bob", "carol"])
def test_non_managers_get_403(app, client, username):
    login(client, "bob")
    request_training(client)
    [t] = rows(app)
    login(client, username)
    assert client.get("/manager/trainings").status_code == 403
    assert client.post(f"/manager/trainings/{t['id']}/date",
                       data={"training_date": TRAINING_DAY.isoformat()}).status_code == 403
    assert client.post(f"/manager/trainings/{t['id']}/trained").status_code == 403
    assert client.post(f"/manager/trainings/{t['id']}/no-show").status_code == 403
    assert client.post(f"/manager/trainings/{t['id']}/emailed", data={"emailed": "1"}).status_code == 403
    [after] = rows(app)
    assert after == t  # nothing changed
    assert "Pending trainees" not in client.get("/dashboard").get_data(as_text=True)


def test_logged_out_visitors_are_sent_to_login(app, client):
    login(client, "bob")
    request_training(client)
    [t] = rows(app)
    client.post("/logout")
    for method, path in [("get", "/training"), ("post", "/training"),
                         ("get", "/manager/trainings"),
                         ("post", f"/manager/trainings/{t['id']}/date"),
                         ("post", f"/manager/trainings/{t['id']}/emailed"),
                         ("post", f"/manager/trainings/{t['id']}/trained"),
                         ("post", f"/manager/trainings/{t['id']}/no-show")]:
        resp = getattr(client, method)(path)
        assert resp.status_code == 302, path
        assert resp.headers["Location"].startswith("/login?next="), path
    assert rows(app) == [t]


def test_names_and_emails_are_shown_only_to_the_manager(app, client):
    login(client, "bob")
    request_training(client, first="Roberta", last="Quillfeather", email="rq.secret@example.com")
    for username in ["bob", "carol"]:
        login(client, username)
        for path in ["/dashboard", "/training", "/calendar", f"/calendar/compost/{ROUTE_DAY}"]:
            page = client.get(path).get_data(as_text=True)
            for secret in ["Roberta", "Quillfeather", "rq.secret"]:
                assert secret not in page, (username, path, secret)
    client.post("/logout")
    for path in ["/", "/calendar", "/plant-help/", "/farmstand/"]:
        page = client.get(path).get_data(as_text=True)
        assert "Quillfeather" not in page and "rq.secret" not in page
    login(client, "alice")
    page = client.get("/manager/trainings").get_data(as_text=True)
    assert "Roberta Quillfeather" in page and "mailto:rq.secret@example.com" in page


# ---- Validation ----

@pytest.mark.parametrize("first, last, email, message", [
    ("", "Builder", "bob@example.com", "First name is required"),
    ("   ", "Builder", "bob@example.com", "First name is required"),
    ("Bob", "", "bob@example.com", "Last name is required"),
    ("B" * 51, "Builder", "bob@example.com", "50 characters or fewer"),
    ("Bob", "B" * 51, "bob@example.com", "50 characters or fewer"),
    ("Bob\nSmith", "Builder", "bob@example.com", "line breaks or control characters"),
    ("Bob", "Build\x00er", "bob@example.com", "line breaks or control characters"),
    ("Bob", "Builder", "", "Email is required"),
    ("Bob", "Builder", "not-an-email", "valid email address"),
    ("Bob", "Builder", "bob@example", "valid email address"),
    ("Bob", "Builder", "@example.com", "valid email address"),
    ("Bob", "Builder", "bob@@example.com", "valid email address"),
    ("Bob", "Builder", "bob smith@example.com", "valid email address"),
    ("Bob", "Builder", "bob@exa\nmple.com", "valid email address"),
    ("Bob", "Builder", "bob@example..com", "valid email address"),
    ("Bob", "Builder", "bob?cc=eve@example.com", "valid email address"),
    ("Bob", "Builder", "<script>@example.com", "valid email address"),
    ("Bob", "Builder", "b" * 65 + "@example.com", "valid email address"),
    ("Bob", "Builder", "bob@" + ("e" * 60 + ".") * 5 + "com",  # 312 characters
     "254 characters or fewer"),
])
def test_invalid_requests_are_rejected(app, client, first, last, email, message):
    login(client, "bob")
    resp = request_training(client, first=first, last=last, email=email)
    assert resp.status_code == 400
    assert message in text(resp)
    assert rows(app) == []


def test_values_are_trimmed_and_limits_allowed(app, client):
    login(client, "bob")
    email = "b" * 64 + "@example.com"
    resp = request_training(client, first="  Bob  ", last="B" * 50, email=f"  {email}  ")
    assert resp.status_code == 302
    [t] = rows(app)
    assert (t["first_name"], t["last_name"], t["email"]) == ("Bob", "B" * 50, email)


@pytest.mark.parametrize("email", ["bob@example.com", "Bob.O-Neil+garden@mail.scu.edu", "b_b@x-y.co"])
def test_valid_emails_are_accepted(app, client, email):
    login(client, "bob")
    assert request_training(client, email=email).status_code == 302
    assert rows(app)[0]["email"] == email


# ---- Stored in the database ----

def test_data_persists_and_email_is_gone_after_trained(app, client, tmp_path):
    login(client, "bob")
    request_training(client)
    [t] = rows(app)
    assert {k: t[k] for k in ["username", "first_name", "last_name", "email", "training_date", "status"]} == {
        "username": "bob", "first_name": "Bob", "last_name": "Builder", "email": "bob@example.com",
        "training_date": None, "status": "requested",
    }
    assert t["created_at"] and t["decided_at"] is None

    login(client, "alice")
    set_date(client, t["id"])
    [t] = rows(app)
    assert t["training_date"] == TRAINING_DAY.isoformat() and t["status"] == "scheduled"
    assert t["email"] == "bob@example.com"  # kept until training is confirmed

    client.post(f"/manager/trainings/{t['id']}/trained")
    [t] = rows(app)
    assert t["status"] == "trained" and t["decided_by"] == "alice" and t["decided_at"]
    assert t["email"] is None
    assert rows(app, "SELECT 1 FROM trainings WHERE email = 'bob@example.com'") == []

    # A fresh app (like after a restart) reads the same data.
    fresh = make_app(tmp_path / "again").test_client()
    login(fresh, "bob")
    assert "Trained." in fresh.get("/dashboard").get_data(as_text=True)


def test_startup_deletes_emails_of_trained_volunteers(app):
    import db
    from db import connect, init_db

    with connect(TEST_DATABASE_URL) as conn:
        conn.execute("INSERT INTO trainings (username, first_name, last_name, email, status)"
                     " VALUES ('carol', 'Carol', 'C', 'carol@example.com', 'trained'),"
                     " ('bob', 'Bob', 'B', 'bob@example.com', 'requested')")
    db._initialized.discard(TEST_DATABASE_URL)
    init_db(TEST_DATABASE_URL)
    assert [(r["username"], r["email"]) for r in rows(app)] == [("carol", None), ("bob", "bob@example.com")]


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
    assert t["training_date"] == "2026-10-30" and t["first_name"] == "" and t["email"] is None
    client = app.test_client()
    login(client, "carol")
    assert b"Sign up for this route" in client.get(f"/calendar/compost/{ROUTE_DAY}").data
