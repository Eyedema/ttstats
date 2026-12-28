"""All matches (KAN-179): one list of rows under month headings."""

import re
from datetime import datetime, timedelta, timezone

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from pingpong.models import Match

from .conftest import (
    ChampionshipFactory, GameFactory, MatchFactory, PlayerFactory, UserFactory,
    confirm_match, live_match,
)

LIST = reverse("pingpong:match_list")
LONG_NAME = "Maximiliana Wolfeschlegelsteinhausenbergerdorff-Featherstonehaugh"


def member(name, **user):
    """A player whose user is verified, so their confirmation is waited for."""
    account = UserFactory(**user)
    account.profile.email_verified = True
    account.profile.save()
    return PlayerFactory(name=name, user=account)


@pytest.fixture
def me():
    return member("Ada")


@pytest.fixture
def bob():
    return member("Bob")


@pytest.fixture
def client(me):
    client = Client()
    client.force_login(me.user)
    return client


def played(side1, side2, *, on=(2026, 3, 7), winner=1, confirmed=True, **fields):
    match = MatchFactory(
        team1_players=side1, team2_players=side2, is_double=len(side1) > 1,
        date_played=datetime(*on, *(() if len(on) > 3 else (19, 30)), tzinfo=timezone.utc),
        best_of=5, **fields,
    )
    for number in range(1, 4 if winner else 2):
        one, two = (11, 5) if winner != 2 else (5, 11)
        GameFactory(match=match, game_number=number, team1_score=one, team2_score=two)
    if winner and confirmed:
        confirm_match(match)
    return match


def main_of(response):
    assert response.status_code == 200
    return re.search(r"<main.*?</main>", response.content.decode(), re.S).group(0)


def text_of(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def headings(html):
    return [text_of(h) for h in re.findall(r"<h2.*?</h2>", html, re.S)]


def rows(html):
    return re.findall(r"<a [^>]*data-match-row.*?</a>", html, re.S)


def only_row(client):
    found = rows(main_of(client.get(LIST)))
    assert len(found) == 1
    return found[0]


@pytest.mark.django_db
class TestMonths:
    def test_newest_first_under_month_headings(self, client, me, bob):
        for on in ((2026, 2, 14), (2026, 3, 7), (2026, 3, 21)):
            played([me], [bob], on=on)
        html = main_of(client.get(LIST))
        assert headings(html) == ["March 2026", "February 2026"]
        march, february = html.index("March 2026"), html.index("February 2026")
        days = [html.index(day) for day in ("Sat 21", "Sat 07", "Sat 14")]
        assert march < days[0] < days[1] < february < days[2]

    def test_the_same_month_of_two_years_is_two_months(self, client, me, bob):
        played([me], [bob], on=(2025, 12, 20))
        played([me], [bob], on=(2024, 12, 20))
        assert headings(main_of(client.get(LIST))) == ["December 2025", "December 2024"]

    def test_a_month_that_continues_repeats_its_heading(self, client, me, bob):
        for day in range(1, 13):
            played([me], [bob], on=(2026, 3, day))
        played([me], [bob], on=(2026, 2, 1))
        first = main_of(client.get(LIST))
        second = main_of(client.get(LIST, {"page": 2}))
        assert headings(first) == ["March 2026"] and len(rows(first)) == 10
        assert headings(second) == ["March 2026", "February 2026"] and len(rows(second)) == 3

    def test_the_month_is_the_one_on_the_row(self, client, me, bob, settings):
        """23:30 UTC on 28 February is already March in Rome."""
        settings.TIME_ZONE = "Europe/Rome"
        played([me], [bob], on=(2026, 2, 28, 23, 30))
        html = main_of(client.get(LIST))
        assert headings(html) == ["March 2026"]
        assert "Sun 01" in text_of(rows(html)[0])


@pytest.mark.django_db
class TestRows:
    def test_singles_says_who_won_in_words_and_by_weight(self, client, me, bob):
        played([me], [bob])
        row = only_row(client)
        assert text_of(row) == "Sat 07 Ada beat Bob 3–0"
        assert re.search(r'font-extrabold[^>]*>\s*Ada', row)
        assert not re.search(r'font-extrabold[^>]*>\s*Bob', row)

    def test_a_win_for_side_two_reads_the_other_way_round(self, client, me, bob):
        played([me], [bob], winner=2)
        row = only_row(client)
        assert text_of(row) == "Sat 07 Ada lost to Bob 0–3"
        assert re.search(r'font-extrabold[^>]*>\s*Bob', row)

    def test_doubles(self, client, me, bob):
        played([me, PlayerFactory(name="Cat")], [bob, PlayerFactory(name="Dan")])
        assert text_of(only_row(client)) == "Sat 07 Ada and Cat beat Bob and Dan 3–0"

    def test_unfinished(self, client, me, bob):
        played([me], [bob], winner=None)
        row = only_row(client)
        assert text_of(row) == "Sat 07 Ada vs Bob Unfinished 1–0"
        assert "font-extrabold" not in row

    def test_waiting_for_confirmation(self, client, me, bob):
        match = played([me], [bob], confirmed=False)
        confirm_match(match, players=[me])
        assert text_of(only_row(client)) == "Sat 07 Ada beat Bob Waiting for confirmation 3–0"

    def test_a_cup_match_waiting_for_confirmation(self, client, me, bob):
        cup = ChampionshipFactory(name="Winter Cup")
        played([me], [bob], confirmed=False, championship=cup, match_type="tournament")
        assert text_of(only_row(client)) == (
            "Sat 07 Ada beat Bob Waiting for confirmation · Winter Cup 3–0"
        )

    @pytest.mark.parametrize("match_type,word", [
        ("casual", None), ("practice", "Practice"), ("tournament", "Tournament"),
    ])
    def test_the_type_only_when_it_is_not_casual(self, client, me, bob, match_type, word):
        played([me], [bob], match_type=match_type)
        text = text_of(only_row(client))
        assert "casual" not in text.lower()
        assert text == f"Sat 07 Ada beat Bob {word + ' ' if word else ''}3–0"

    def test_a_deleted_player_leaves_a_row_that_opens(self, client, me):
        gone = PlayerFactory(name="Gone")
        match = played([me], [gone])
        gone.delete()
        row = only_row(client)
        assert text_of(row) == "Sat 07 Ada beat a deleted player 3–0"
        assert reverse("pingpong:match_detail", args=[match.pk]) in row

    def test_a_very_long_name_is_printed_whole_and_may_break(self, client, me):
        played([PlayerFactory(name=LONG_NAME)], [me])
        row = only_row(client)
        assert text_of(row) == f"Sat 07 {LONG_NAME} beat Ada 3–0"
        assert "break-words" in row and "truncate" not in row

    def test_the_row_is_the_only_link_and_edit_is_gone(self, client, me, bob):
        match = played([me], [bob])
        html = main_of(client.get(LIST))
        assert re.findall(r'<a [^>]*href="([^"]*)"', html) == [
            reverse("pingpong:match_detail", args=[match.pk])
        ]

    def test_no_amber_red_or_green(self, client, me, bob):
        """None of these is live, and nothing on the page is an action."""
        cup = ChampionshipFactory()
        played([me], [bob], winner=None)
        played([me], [bob], confirmed=False)
        played([me], [bob], match_type="practice")
        played([me], [bob], match_type="tournament")
        played([me], [bob], championship=cup)
        html = main_of(client.get(LIST))
        assert len(rows(html)) == 5
        assert not re.search(r"\b(?:text|bg|border)-(?:ball|warning|paddle|primary|destructive|success|confirmed)|live", html)


@pytest.mark.django_db
class TestStoredConfirmation:
    def test_verifying_an_address_later_does_not_reopen_an_agreed_match(self):
        """The page used to work the state out again from who is verified today.

        Between two unverified players a result counts at once, ratings and
        all, with no confirmation rows. When one of them verifies an address
        months later, the old sum called that match unconfirmed.
        """
        late = PlayerFactory(name="Late", with_user=True)
        match = played([late], [PlayerFactory(name="Guest")], confirmed=False)
        assert Match.all_objects.get(pk=match.pk).is_confirmed is True
        late.user.profile.email_verified = True
        late.user.profile.save()

        stored = Match.all_objects.get(pk=match.pk)
        assert (stored.is_confirmed, stored.match_confirmed) == (True, False)
        staff = Client()
        staff.force_login(member("Sam", is_staff=True).user)
        assert text_of(only_row(staff)) == "Sat 07 Late beat Guest 3–0"


@pytest.mark.django_db
class TestVisibility:
    def test_a_member_sees_only_their_own_matches(self, client, me, bob):
        mine = played([me], [bob])
        played([bob], [PlayerFactory(name="Zoe")])
        response = client.get(LIST)
        assert [m.pk for m in response.context["matches"]] == [mine.pk]
        assert "Zoe" not in main_of(response)

    def test_staff_see_every_match(self, me, bob):
        played([bob], [PlayerFactory(name="Zoe")])
        staff = Client()
        staff.force_login(member("Sam", is_staff=True).user)
        assert "Bob beat Zoe" in text_of(main_of(staff.get(LIST)))

    def test_a_live_match_is_not_history_yet(self, client, me, bob):
        live_match(me, bob)
        html = main_of(client.get(LIST))
        assert rows(html) == [] and "No matches yet" in html


@pytest.mark.django_db
class TestPage:
    def test_no_matches(self, client):
        html = main_of(client.get(LIST))
        assert "No matches yet" in html
        assert html.count("<a ") == 1
        assert f'href="{reverse("pingpong:play")}"' in html
        assert headings(html) == [] and 'aria-label="Match pages"' not in html

    def test_the_old_cards_and_dropdown_are_gone(self, client, me, bob):
        played([me], [bob])
        response = client.get(LIST)
        html = main_of(response)
        for gone in ("Total Matches", "Latest Match", "Match Types", "All recorded matches",
                     "Create Match", "x-data", "x-cloak", "<table", "<style"):
            assert gone not in html
        assert "total_matches" not in response.context

    def test_first_middle_and_last_page(self, client, me, bob):
        for day in range(1, 25):
            played([me], [bob], on=(2026, 3, day))

        def pager(page):
            html = main_of(client.get(LIST, {"page": page}))
            nav = re.search(r'<nav[^>]*aria-label="Match pages".*?</nav>', html, re.S).group(0)
            return text_of(nav), re.findall(r'<a href="([^"]*)"', nav)

        assert pager(1) == ("Page 1 of 3 Older", ["?page=2"])
        assert pager(2) == ("Newer Page 2 of 3 Older", ["?page=1", "?page=3"])
        assert pager(3) == ("Newer Page 3 of 3", ["?page=2"])

    def test_one_page_has_no_pager(self, client, me, bob):
        played([me], [bob])
        assert 'aria-label="Match pages"' not in main_of(client.get(LIST))

    def test_matches_at_the_same_moment_are_on_one_page_each(self, client, me, bob):
        made = {played([me], [bob]).pk for _ in range(14)}
        seen = [
            match.pk
            for page in (1, 2)
            for match in client.get(LIST, {"page": page}).context["matches"]
        ]
        assert len(seen) == 14 and set(seen) == made

    def test_a_longer_list_costs_no_more_queries(self, client, me, bob):
        def count():
            with CaptureQueriesContext(connection) as queries:
                main_of(client.get(LIST))
            return len(queries)

        cup = ChampionshipFactory()
        played([me], [bob], championship=cup)
        count()  # warm the navigation's own caches
        one = count()
        for day in range(1, 10):
            played([me, PlayerFactory()], [bob, PlayerFactory()], on=(2026, 1, day),
                   championship=ChampionshipFactory())
        count()
        assert count() == one
