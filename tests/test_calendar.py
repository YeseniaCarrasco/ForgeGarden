from datetime import date, time

import pytest

import volunteer

TODAY = date(2026, 11, 11)  # a Wednesday


@pytest.fixture
def client(make_client):
    return make_client(TODAY=TODAY)


def login(client, username="alice", password="password123"):
    client.post("/login", data={"username": username, "password": password})


def sign_up(client, day, training=None):
    data = {"training_date": training} if training else {}
    return client.post(f"/calendar/compost/{day}", data=data)


# ---- schedule ----

def titles(day):
    return [o.title for o in volunteer.opportunities_for(day)]


def test_weekly_schedule():
    assert titles(date(2026, 11, 16)) == ["Compost Route", "Nourish Night Prep"]  # Mon
    assert titles(date(2026, 11, 17)) == ["Compost Route", "Glean Team", "Garden Work"]  # Tue
    assert titles(date(2026, 11, 18)) == ["Compost Route"]  # Wed
    assert titles(date(2026, 11, 20)) == ["Farmstand Harvest", "Compost Route", "Farmstand"]  # Fri


def test_time_labels():
    assert volunteer.COMPOST_ROUTE.time_label == "10:20am"
    assert volunteer.GLEAN_TEAM.time_label == "1–2pm"
    assert volunteer.GARDEN_WORK.time_label == "2:30–4pm"
    assert volunteer.FARMSTAND_HARVEST.time_label == "9:30–11:30am"
    assert volunteer.FARMSTAND.time_label == "11:30am–1:30pm"
    assert volunteer.NOURISH_PREP.time_label == "4:30–6pm"
    assert volunteer.fmt_range(time(12, 0)) == "12pm"


def test_kinds():
    assert volunteer.COMPOST_ROUTE.kind == volunteer.SIGN_UP
    assert volunteer.FARMSTAND.kind == volunteer.EVENT
    assert volunteer.GLEAN_TEAM.kind == volunteer.DROP_IN


def test_week_starts_on_sunday():
    assert volunteer.week_start(date(2026, 11, 11)) == date(2026, 11, 8)
    assert volunteer.week_start(date(2026, 11, 8)) == date(2026, 11, 8)
    assert volunteer.week_start(date(2026, 11, 14)) == date(2026, 11, 8)


def test_week_labels():
    assert volunteer.week_label(date(2026, 11, 8)) == "November 8–14, 2026"
    assert volunteer.week_label(date(2026, 11, 29)) == "Nov 29 – Dec 5, 2026"
    assert volunteer.week_label(date(2026, 12, 27)) == "Dec 27, 2026 – Jan 2, 2027"


def test_layout_places_blocks_by_time():
    blocks, columns = volunteer.layout_day(date(2026, 11, 17))  # Tuesday
    assert columns == "minmax(0, 1fr)"
    rows = {b["opp"].key: b["row"] for b in blocks}
    assert rows == {"compost": "9 / 13", "glean": "25 / 31", "garden": "34 / 43"}
    assert not any(b["stacked"] for b in blocks)


def test_layout_stacks_overlapping_blocks():
    blocks, columns = volunteer.layout_day(date(2026, 11, 13))  # Friday
    assert columns == "minmax(0, 1fr) minmax(0, 3fr)"
    placed = {b["opp"].key: (b["col"], b["stacked"]) for b in blocks}
    assert placed == {
        "harvest": ("1 / -1", False),
        "compost": ("2 / -1", True),   # drawn on top of the harvest block
        "farmstand": ("1 / -1", False),
    }


# ---- calendar page ----

def test_calendar_is_viewable_logged_out(client):
    resp = client.get("/calendar")
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "Compost Route" in page
    assert "asked to log in when you sign up" in page


def test_calendar_page(client):
    login(client)
    resp = client.get("/calendar")
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    for text in ["November 8–14, 2026", "Glean Team", "Garden Work", "Farmstand Harvest",
                 "Nourish Night Prep", "Compost Route", "no volunteers needed"]:
        assert text in page
    assert page.count('href="/calendar/compost/') == 4  # Wed 11 – Sat 14


def test_calendar_week_param(client):
    login(client)
    page = client.get("/calendar?week=2026-12-01").get_data(as_text=True)
    assert "Nov 29 – Dec 5, 2026" in page
    assert "Jump to this week" in page
    assert "week=2026-11-22" in page and "week=2026-12-06" in page


def test_calendar_bad_month_falls_back(client):
    login(client)
    assert "November 8–14, 2026" in client.get("/calendar?week=nope").get_data(as_text=True)


def test_links_to_calendar(client):
    assert b'href="/calendar"' in client.get("/").data
    login(client)
    assert b'href="/calendar"' in client.get("/dashboard").data


# ---- compost sign-up ----

def test_signup_requires_login(client):
    resp = client.get("/calendar/compost/2026-11-20")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def train(client, username, password, first="Test", last="Volunteer"):
    """Request training and have the garden manager (alice) confirm it."""
    from db import get_db
    client.post("/logout")
    login(client, username, password)
    client.post("/training", data={"first_name": first, "last_name": last,
                                   "email": f"{username}@example.com"})
    with client.application.app_context():
        tid = get_db().execute(
            "SELECT id FROM trainings WHERE username = %s AND status = 'requested'", (username,),
        ).fetchone()["id"]
    client.post("/logout")
    login(client)  # alice
    assert client.post(f"/manager/trainings/{tid}/trained").status_code == 302
    client.post("/logout")
    login(client, username, password)


def compost_rows(client):
    from db import get_db
    with client.application.app_context():
        return get_db().execute("SELECT route_date, username FROM compost_signups").fetchall()


def test_untrained_volunteer_cannot_sign_up(client):
    login(client, "bob", "builder456")
    page = client.get("/calendar/compost/2026-11-20").get_data(as_text=True)
    assert "Compost routes are for trained volunteers" in page
    assert 'href="/training"' in page
    assert "Sign up for this route" not in page
    resp = sign_up(client, "2026-11-20")
    assert resp.status_code == 302  # refused on the server, not just hidden
    assert compost_rows(client) == []


def test_trained_signup_and_calendar_status(client):
    train(client, "bob", "builder456")
    assert b"Sign up for this route" in client.get("/calendar/compost/2026-11-20").data
    assert sign_up(client, "2026-11-20").status_code == 302
    assert b"You're signed up" in client.get("/calendar?week=2026-11-20").data
    assert b"Friday, November 20, 2026" in client.get("/dashboard").data
    assert [dict(r) for r in compost_rows(client)] == [{"route_date": "2026-11-20", "username": "bob"}]


def test_trained_volunteer_can_take_todays_route(client):
    train(client, "bob", "builder456")
    assert sign_up(client, TODAY.isoformat()).status_code == 302
    assert len(compost_rows(client)) == 1


def test_one_volunteer_per_day(client):
    train(client, "bob", "builder456")
    sign_up(client, "2026-11-20")
    train(client, "carol", "garden789")
    assert b"Filled" in client.get("/calendar?week=2026-11-20").data
    assert b"already signed up" in client.get("/calendar/compost/2026-11-20").data
    sign_up(client, "2026-11-20")
    client.get("/dashboard")  # clear flash message
    assert b"No upcoming sign-ups" in client.get("/dashboard").data


def test_cannot_sign_up_for_past_day(client):
    login(client)
    assert b"already passed" in client.get("/calendar/compost/2026-11-10").data


def test_bad_date_is_404(client):
    login(client)
    assert client.get("/calendar/compost/not-a-date").status_code == 404


def test_cancel_signup(client):
    train(client, "bob", "builder456")
    sign_up(client, "2026-11-20")
    resp = client.post("/calendar/compost/2026-11-20/cancel")
    assert resp.status_code == 302
    dash = client.get("/dashboard").data
    assert b"Cancelled your compost route" in dash
    assert b"No upcoming sign-ups" in dash
    assert b'href="/calendar/compost/2026-11-20"' in client.get("/calendar?week=2026-11-20").data
    # Cancelling a route doesn't undo training.
    assert b"Sign up for this route" in client.get("/calendar/compost/2026-11-21").data


def test_today_is_pacific(monkeypatch):
    import time as clock
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app import create_app
    from db import current_date

    # Even on a server set to another time zone, "today" is the Pacific date.
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    clock.tzset()
    try:
        app = create_app({"TESTING": True})  # no TODAY pin
        with app.app_context():
            assert current_date() == datetime.now(ZoneInfo("America/Los_Angeles")).date()
    finally:
        monkeypatch.delenv("TZ")
        clock.tzset()


# ---- Who signed up: the garden manager only ----

ROUTE_DAY = "2026-11-20"
WEEK = f"/calendar?week={ROUTE_DAY}"


def bob_takes_the_route(client):
    train(client, "bob", "builder456", first="Roberta", last="Quillfeather")
    assert sign_up(client, ROUTE_DAY).status_code == 302
    client.post("/logout")


def assert_no_name(page, where):
    for secret in ["Roberta", "Quillfeather", "bob"]:
        assert secret not in page, (where, secret)


def test_manager_sees_who_signed_up(client):
    bob_takes_the_route(client)
    login(client)  # alice, the garden manager
    page = client.get(WEEK).get_data(as_text=True)
    assert "Filled: Roberta Quillfeather (bob)" in page
    page = client.get(f"/calendar/compost/{ROUTE_DAY}").get_data(as_text=True)
    assert "<strong>Signed up:</strong> Roberta Quillfeather (bob)" in page


@pytest.mark.parametrize("trained", [False, True])
def test_other_users_see_only_filled(client, trained):
    bob_takes_the_route(client)
    if trained:
        train(client, "carol", "garden789")
    else:
        login(client, "carol", "garden789")
    page = client.get(WEEK).get_data(as_text=True)
    assert '<span class="status filled">Filled</span>' in page
    assert_no_name(page, "calendar")
    page = client.get(f"/calendar/compost/{ROUTE_DAY}").get_data(as_text=True)
    assert "already signed up" in page and "Signed up:" not in page
    assert_no_name(page, "route page")


def test_logged_out_visitors_see_only_filled(client):
    bob_takes_the_route(client)
    page = client.get(WEEK).get_data(as_text=True)
    assert '<span class="status filled">Filled</span>' in page
    assert_no_name(page, "calendar")
    resp = client.get(f"/calendar/compost/{ROUTE_DAY}")
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert_no_name(resp.get_data(as_text=True), "route page")


def test_volunteer_still_sees_their_own_signup(client):
    bob_takes_the_route(client)
    login(client, "bob", "builder456")
    page = client.get(WEEK).get_data(as_text=True)
    assert "You're signed up" in page and "Quillfeather" not in page


def test_manager_sees_username_when_no_name_on_file(client):
    from db import get_db
    with client.application.app_context():
        db = get_db()  # a volunteer grandfathered in before training sign-offs
        db.execute("INSERT INTO trainings (username, first_name, last_name, status, decided_by)"
                   " VALUES ('carol', '', '', 'trained', 'grandfathered')")
        db.execute("INSERT INTO compost_signups (route_date, username) VALUES (%s, 'carol')", (ROUTE_DAY,))
        db.commit()
    login(client)
    assert "Filled: carol</a>" in client.get(WEEK).get_data(as_text=True)
