"""The calendar page (KAN-177): dates, what is listed, and what it costs."""
import re
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .conftest import (
    GameFactory, LocationFactory, MatchFactory, PlayerFactory, ScheduledMatchFactory,
    UserFactory, confirm_match,
)

URL = "/pingpong/calendar/"


def _player(name, verified=False):
    player = PlayerFactory(name=name, with_user=True)
    if verified:
        player.user.profile.email_verified = True
        player.user.profile.save()
    return player


@pytest.fixture
def me(client):
    player = _player("Ada", verified=True)
    client.force_login(player.user)
    return player


def _get(client, when=None, **params):
    if when:
        params = {"month": when.month, "year": when.year}
    response = client.get(URL, params)
    assert response.status_code == 200
    return response


def _layout(response, name):
    """The HTML of one layout: "list" (phone) or "grid" (desktop)."""
    html = response.content.decode()
    start = html.index(f'data-calendar="{name}"')
    return html[start:html.index("</table>" if name == "grid" else "</ol>", start)]


def _text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _played(when, side1, side2, *, confirmed=True, won=True, **kwargs):
    match = MatchFactory(
        team1_players=side1, team2_players=side2, best_of=3, is_double=len(side1) > 1,
        date_played=datetime.combine(when, time(12), tzinfo=dt_timezone.utc), **kwargs,
    )
    for n in (1, 2):
        GameFactory(
            match=match, game_number=n,
            team1_score=11 if won else 4, team2_score=4 if won else 11,
        )
    if confirmed:
        confirm_match(match)
    return match


@pytest.mark.django_db
class TestBadDates:
    @pytest.mark.parametrize("params", [
        {"month": value, "year": "2025"} for value in ("0", "13", "-1", "abc", "", "1.5")
    ] + [
        {"month": "6", "year": value} for value in ("0", "99999", "-5", "abc", "", "9" * 5000)
    ] + [{"month": "6"}, {"year": "2025"}])
    def test_falls_back_to_the_current_month(self, client, me, params):
        response = _get(client, **params)
        assert response.context["current_date"] == timezone.localdate().replace(day=1)

    @pytest.mark.parametrize("year", [1, 2, 9998, 9999])
    @pytest.mark.parametrize("month", [1, 12])
    def test_the_first_and_last_years_never_fail(self, client, me, year, month):
        _get(client, month=month, year=year)

    def test_the_ends_of_the_calendar_offer_no_way_out(self, client, me):
        first = _get(client, month=1, year=2)
        assert first.context["prev_month"] is None
        assert "Previous month" not in first.content.decode()
        last = _get(client, month=12, year=9998)
        assert last.context["next_month"] is None
        assert "Next month" not in last.content.decode()

    def test_december_and_january_lead_to_each_other(self, client, me):
        december = _get(client, month=12, year=2025).content.decode()
        assert "?month=1&amp;year=2026" in december
        january = _get(client, month=1, year=2026).content.decode()
        assert "?month=12&amp;year=2025" in january


@pytest.mark.django_db
class TestDays:
    def test_the_week_starts_on_monday(self, client, me):
        response = _get(client, month=6, year=2025)
        assert all(week[0]["date"].weekday() == 0 for week in response.context["calendar_weeks"])
        assert _text(_layout(response, "grid")).index("Monday") < _text(
            _layout(response, "grid")
        ).index("Sunday")

    def test_today_is_the_local_day_just_after_midnight(self, client, me, settings):
        """00:30 on 1 August in Rome is still 31 July in UTC."""
        settings.TIME_ZONE = "Europe/Rome"
        now = datetime(2026, 7, 31, 22, 30, tzinfo=dt_timezone.utc)
        with patch("django.utils.timezone.now", return_value=now):
            client.force_login(me.user)
            response = _get(client)
        assert response.context["current_date"] == date(2026, 8, 1)
        marked = [
            day["date"] for week in response.context["calendar_weeks"]
            for day in week if day["is_today"]
        ]
        assert marked == [date(2026, 8, 1)]

    def test_a_match_played_after_midnight_is_on_its_local_day(self, client, me, settings):
        settings.TIME_ZONE = "Europe/Rome"
        match = _played(date(2025, 6, 10), [me], [_player("Bob")])
        type(match).all_objects.filter(pk=match.pk).update(
            date_played=datetime(2025, 5, 31, 22, 30, tzinfo=dt_timezone.utc)
        )
        response = _get(client, month=6, year=2025)
        assert [day["date"] for day in response.context["month_days"]] == [date(2025, 6, 1)]

    def test_the_list_shows_only_days_with_matches(self, client, me):
        bob = _player("Bob")
        ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=date(2030, 6, 5))
        ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=date(2030, 6, 20))
        response = _get(client, month=6, year=2030)
        assert [day["date"].day for day in response.context["month_days"]] == [5, 20]


@pytest.mark.django_db
class TestWhatIsListed:
    def test_scheduled_and_played_are_told_apart_in_words(self, client, me):
        bob = _player("Bob", verified=True)
        when = date(2025, 6, 10)
        ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=when, scheduled_time=time(20, 30))
        _played(when, [me], [bob])
        _played(when, [me], [bob], won=False)
        for name, words in (
            ("list", ("Scheduled · 20:30", "Played", "2–0 Won", "0–2 Lost")),
            ("grid", ("At 20:30", "Won 2–0", "Lost 0–2")),
        ):
            text = _text(_layout(_get(client, when), name))
            for word in words:
                assert word in text, (name, word, text)

    def test_the_viewer_reads_the_score_from_their_side(self, client, me):
        when = date(2025, 6, 10)
        _played(when, [_player("Bob")], [me])
        assert "vs Bob" in _text(_layout(_get(client, when), "list"))
        assert "0–2 Lost" in _text(_layout(_get(client, when), "list"))

    def test_a_match_i_am_not_in_names_both_sides(self, client):
        staff = _player("Boss", verified=True)
        staff.user.is_staff = True
        staff.user.save()
        client.force_login(staff.user)
        when = date(2025, 6, 10)
        _played(when, [_player("Bob")], [_player("Carol")])
        text = _text(_layout(_get(client, when), "list"))
        assert "Bob vs Carol" in text and "Won" not in text

    @pytest.mark.parametrize("layout", ["list", "grid"])
    def test_doubles_show_names(self, client, me, layout):
        bob, carol, dan = _player("Bob"), _player("Carol"), _player("Dan")
        when = date(2025, 6, 10)
        ScheduledMatchFactory(team1_players=[me, bob], team2_players=[carol, dan], scheduled_date=when)
        _played(when, [me, bob], [carol, dan])
        response = _get(client, when)
        assert _text(_layout(response, layout)).count("vs Carol and Dan") == 2
        assert "T1" not in response.content.decode()
        assert _text(_layout(response, "list")).count("with Bob") == 2

    def test_a_confirmed_scheduled_match_appears_once_as_played(self, client, me):
        when = timezone.localdate()
        bob = _player("Bob", verified=True)
        scheduled = ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=when)
        scheduled.match = _played(when, [me], [bob])
        scheduled.save()
        response = _get(client)
        for name in ("list", "grid"):
            text = _text(_layout(response, name))
            assert text.count("vs Bob") == 1
            assert "Won" in text
        assert list(response.context["upcoming_matches"]) == []

    def test_a_played_but_unconfirmed_one_appears_once_and_says_so(self, client, me):
        when = timezone.localdate()
        bob = _player("Bob", verified=True)
        scheduled = ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=when)
        scheduled.match = _played(when, [me], [bob], confirmed=False)
        scheduled.save()
        response = _get(client)
        for name in ("list", "grid"):
            text = _text(_layout(response, name))
            assert text.count("vs Bob") == 1
            assert "Not confirmed" in text

    def test_a_busy_day_shows_a_count(self, client, me):
        when = date(2030, 6, 5)
        bob = _player("Bob")
        for hour in (18, 19, 20, 21):
            ScheduledMatchFactory(
                player1=me, player2=bob, scheduled_date=when, scheduled_time=time(hour)
            )
        response = _get(client, when)
        assert "2 more" in _text(_layout(response, "grid"))
        assert "more" not in _text(_layout(response, "list"))

    def test_a_deleted_player_does_not_break_the_page(self, client, me):
        when = date(2030, 6, 5)
        gone = _player("Bob")
        ScheduledMatchFactory(player1=me, player2=gone, scheduled_date=when)
        gone.delete()
        assert "vs Side 2" in _text(_layout(_get(client, when), "list"))


@pytest.mark.django_db
class TestComingUp:
    def test_opponent_date_place_and_chance_from_my_side(self, client, me):
        bob = _player("Bob")
        when = timezone.localdate() + timedelta(days=3)
        ScheduledMatchFactory(
            player1=bob, player2=me, scheduled_date=when, scheduled_time=time(20, 30),
            location=LocationFactory(name="Garage"),
        )
        with patch("pingpong.ratings.win_probability", return_value=(70, 30)):
            html = _get(client).content.decode()
        block = html[html.index('data-testid="coming-up"'):html.index('data-testid="month"')]
        text = _text(block)
        assert "vs Bob" in text and "20:30" in text and "Garage" in text
        assert f"{when:%a} {when.day} {when:%b}" in text
        assert text.index("30%") < text.index("70%")
        assert "data-win-chance" in block and "data-rating-system" in block
        # Each half of the bar is that person's hue.
        assert block.index(f"{me.hue_class} hue-bar") < block.rindex(f"{bob.hue_class} hue-fill")

    def test_only_what_is_still_to_play_soonest_first(self, client, me):
        bob = _player("Bob")
        today = timezone.localdate()
        ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=today - timedelta(days=1))
        made = [
            ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=today + timedelta(days=d))
            for d in (9, 1, 5, 3)
        ]
        upcoming = _get(client).context["upcoming_matches"]
        assert [sm.pk for sm in upcoming] == [made[1].pk, made[3].pk, made[2].pk]

    @pytest.mark.parametrize("planned", [True, False])
    def test_one_way_to_schedule_and_no_filler(self, client, me, planned):
        if planned:
            ScheduledMatchFactory(
                player1=me, player2=_player("Bob"), scheduled_date=timezone.localdate()
            )
        html = _get(client, month=6, year=2031).content.decode()
        main = html[html.index("<main"):html.index("</main>")]
        assert main.count(f'href="{reverse("pingpong:match_schedule")}"') == 1
        assert reverse("pingpong:match_add") not in main
        assert "Calendar Tips" not in main
        assert "No matches in June 2031" in main


@pytest.mark.django_db
class TestCost:
    def test_queries_do_not_grow_with_the_matches_in_the_month(self, client, me):
        when = timezone.localdate() + timedelta(days=40)
        bob, carol, dan = (_player(n, verified=True) for n in ("Bob", "Carol", "Dan"))
        place = LocationFactory()

        def add():
            ScheduledMatchFactory(player1=me, player2=bob, scheduled_date=when, location=place)
            ScheduledMatchFactory(
                team1_players=[me, bob], team2_players=[carol, dan],
                scheduled_date=when, location=place,
            )
            unconfirmed = ScheduledMatchFactory(player1=me, player2=carol, scheduled_date=when)
            unconfirmed.match = _played(when, [me], [carol], confirmed=False)
            unconfirmed.save()
            _played(when, [me], [bob], location=place)
            _played(when, [me, bob], [carol, dan], location=place)

        def count():
            _get(client, when)  # warm the caches
            with CaptureQueriesContext(connection) as queries:
                _get(client, when)
            return len(queries)

        add()
        add()  # "Coming up" is full: its three rows are the constant part
        before = count()
        for _ in range(3):
            add()
        assert count() == before


@pytest.mark.django_db
def test_a_new_member_with_no_matches_sees_an_empty_month(client):
    user = UserFactory()
    PlayerFactory(user=user)
    client.force_login(user)
    assert "No matches in" in _get(client).content.decode()
