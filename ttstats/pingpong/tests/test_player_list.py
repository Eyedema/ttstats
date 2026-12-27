"""Everyone, the player list (KAN-175): who is on it, in what order, and how each row reads."""

import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from pingpong import glicko_adapter
from pingpong.models import Player

from .conftest import (
    ClubFactory, ClubMembershipFactory, MatchFactory, PlayerFactory, PlayerRatingFactory,
    SeasonFactory,
)

LONG_NAME = "Maximiliana Wolfeschlegelsteinhausenbergerdorff-Featherstonehaugh"


def member(**kwargs):
    player = PlayerFactory(with_user=True, **kwargs)
    player.user.profile.email_verified = True
    player.user.profile.save()
    if player.club:
        ClubMembershipFactory(club=player.club, user=player.user)
    return player


def rated(player, rating, *, rd=60.0, **kwargs):
    """Last rated today, so the RD shown is the one stored."""
    return PlayerRatingFactory(
        player=player, club=player.club, glicko_rating=rating, rd=rd, volatility=0.06,
        last_rated_on=timezone.now().date(), matches=kwargs.pop("matches", 30), **kwargs,
    )


def current_season(club):
    today = timezone.now().date()
    return SeasonFactory(
        club=club, name="Now",
        starts_on=today - timedelta(days=10), ends_on=today + timedelta(days=80),
    )


def text_of(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


class Page:
    def __init__(self, client, viewer, query=""):
        client.force_login(viewer.user)
        response = client.get(reverse("pingpong:player_list") + query)
        assert response.status_code == 200
        body = response.content.decode()
        self.context = response.context
        self.html = body[body.index("<main"):body.index("</main>")]
        self.text = text_of(self.html)
        self.rows = re.findall(r"<a [^>]*data-player-row.*?</a>", self.html, flags=re.S)
        self.names = [p.name for p in response.context["players"]]

    def row(self, player):
        href = reverse("pingpong:player_detail", args=[player.pk])
        found = [row for row in self.rows if f'href="{href}"' in row]
        assert len(found) == 1
        return found[0]


@pytest.mark.django_db
class TestOrder:
    def test_by_name_whatever_the_capitals(self, client):
        me = member(name="carla")
        for name in ("bruno", "Dario", "Ada"):
            PlayerFactory(name=name)
        assert Page(client, me).names == ["Ada", "bruno", "carla", "Dario"]

    def test_the_order_is_total_so_pages_neither_repeat_nor_skip(self, client):
        """Namesakes: the name alone leaves their order to the database."""
        me = member(name="Same Name")
        for _ in range(24):
            PlayerFactory(name="Same Name")

        seen = [
            player.pk
            for number in (1, 2, 3)
            for player in Page(client, me, f"?page={number}").context["players"]
        ]

        assert seen == sorted(Player.objects.values_list("pk", flat=True))

    def test_the_pages_are_linked(self, client):
        me = member()
        for _ in range(24):
            PlayerFactory()
        middle = Page(client, me, "?page=2")
        assert "Page 2 of 3" in middle.text
        assert 'href="?page=1"' in middle.html and 'href="?page=3"' in middle.html
        first, last = Page(client, me), Page(client, me, "?page=3")
        assert "Previous" not in first.text and "Next" in first.text
        assert "Previous" in last.text and "Next" not in last.text


@pytest.mark.django_db
class TestRow:
    def test_is_one_link_to_the_profile_in_the_players_hue(self, client):
        me, other = member(), PlayerFactory(name="Ada")
        page = Page(client, me)
        assert len(page.rows) == 2
        row = page.row(other)
        assert row.count("<a ") == 1
        assert f"{other.hue_class} hue-fill" in row
        assert "Ada" in text_of(row)

    def test_the_hue_is_the_one_on_the_table_and_on_match_detail(self, client):
        me, other = member(), member()
        for player in (me, other):
            rated(player, 1500)
        match = MatchFactory(player1=me, player2=other)
        row = Page(client, me).row(other)
        table = client.get(reverse("pingpong:leaderboard")).content.decode()
        detail = client.get(reverse("pingpong:match_detail", args=[match.pk])).content.decode()
        assert f"{other.hue_class} hue-fill" in row
        assert f"{other.hue_class} hue-bar" in table
        assert re.search(rf"{other.hue_class} hue-(bar|fill|text)", detail)

    def test_you_are_marked_and_nobody_else_is(self, client):
        me, other = member(name="Zoe"), PlayerFactory(name="Ada")
        page = Page(client, me)
        assert "data-you" in page.row(me)
        assert "You" in text_of(page.row(me)).split()
        assert page.html.count("data-you") == 1
        assert "data-you" not in page.row(other)

    def test_a_nickname_shows_only_when_it_differs(self, client):
        me = member(name="Me")
        wall = PlayerFactory(name="Ada", nickname="The Wall")
        same = PlayerFactory(name="Bruno", nickname="Bruno")
        page = Page(client, me)
        assert "Ada" in text_of(page.row(wall)) and "“The Wall”" in text_of(page.row(wall))
        assert text_of(page.row(same)).count("Bruno") == 1

    def test_a_long_name_and_nobody_behind_it(self, client):
        me = member()
        guest = PlayerFactory(name=LONG_NAME, nickname="N" * 50, user=None)
        assert LONG_NAME in text_of(Page(client, me).row(guest))

    def test_the_old_filler_is_gone(self, client):
        me = member()
        PlayerFactory(notes="Weak backhand")
        text = Page(client, me).text
        for filler in (
            "Total Players", "Manage all", "Linked", "Normal", "View Profile", "Edit",
            "Weak backhand",
        ):
            assert filler not in text


@pytest.mark.django_db
class TestRating:
    def test_the_number_with_its_uncertainty(self, client):
        me = member()
        rated(me, 1612.4, rd=48.2)
        row = text_of(Page(client, me).row(me))
        assert "1612" in row and "±48" in row and "give or take 48" in row
        assert "Provisional" not in row and "Unrated" not in row

    def test_unrated_is_a_word_not_1500(self, client):
        me = member()
        blank = PlayerFactory()
        PlayerRatingFactory(player=blank)  # a row with no Glicko state
        page = Page(client, me)
        for player in (me, blank):
            assert "Unrated" in text_of(page.row(player))
            assert "1500" not in text_of(page.row(player))
        assert "data-rating-scope" not in page.html

    def test_provisional_is_marked(self, client):
        me = member()
        rated(me, 1500, rd=glicko_adapter.PROVISIONAL_RD + 1, matches=1)
        assert "Provisional" in text_of(Page(client, me).row(me))

    def test_doubles_only_is_unrated_as_on_the_table(self, client):
        me = member()
        rated(me, 1700, format="doubles")
        assert "Unrated" in text_of(Page(client, me).row(me))

    def test_no_ranks_and_no_movement(self, client):
        me = member()
        rated(me, 1600)
        page = Page(client, me)
        assert "▲" not in page.html and "&#9650;" not in page.html
        assert "Rank" not in page.text


@pytest.mark.django_db
class TestSameFiguresAsTheTable:
    """The list and the Table's default view must never disagree about a player."""

    def _both(self, client, me):
        page = Page(client, me)
        table = client.get(reverse("pingpong:leaderboard")).context
        on_table = {
            row["player"].pk: (row["rating"], row["rd"], str(row["status"]))
            for row in table["player_stats"]
        }
        on_list = {
            p.pk: (p.shown_rating["rating"], p.shown_rating["rd"], str(p.shown_rating["status"]))
            for p in page.context["players"] if p.shown_rating["rating"] is not None
        }
        assert on_list == on_table
        assert table["scope_label"] in page.text
        return page, on_list

    def test_this_season(self, client):
        club = ClubFactory()
        season = current_season(club)
        me, other, absent = member(club=club), PlayerFactory(club=club), PlayerFactory(club=club)
        for player, rating in ((me, 1580), (other, 1420)):
            rated(player, rating, season=season)
            rated(player, rating + 100)
        rated(absent, 1666)  # all-time only

        page, figures = self._both(client, me)

        assert figures[me.pk][0] == 1580
        assert "Unrated" in text_of(page.row(absent))
        assert "1666" not in page.text

    def test_all_time_while_the_season_is_too_young_for_a_table(self, client):
        club = ClubFactory()
        season = current_season(club)
        me, other = member(club=club), PlayerFactory(club=club)
        rated(me, 1580, season=season)
        rated(me, 1680)
        rated(other, 1320)

        _, figures = self._both(client, me)

        assert figures[me.pk][0] == 1680 and figures[other.pk][0] == 1320

    def test_without_a_season(self, client):
        me = member(club=ClubFactory())
        rated(me, 1580)
        self._both(client, me)


@pytest.mark.django_db
class TestAddPlayer:
    URL = "pingpong:player_add"

    def test_staff_only(self, client):
        me, staff = member(), member()
        staff.user.is_staff = True
        staff.user.save()
        assert reverse(self.URL) not in Page(client, me).html
        assert reverse(self.URL) in Page(client, staff).html


@pytest.mark.django_db
class TestEmptyClub:
    @pytest.fixture(autouse=True)
    def _clubs_on(self, settings):
        settings.FEATURE_FLAGS = {"clubs": True}

    def _outsider(self, staff):
        """In a club that has no players: their own player is in another one."""
        me = PlayerFactory(with_user=True, club=ClubFactory())
        me.user.is_staff = staff
        me.user.save()
        ClubMembershipFactory(club=ClubFactory(), user=me.user)
        return me

    def test_says_so_and_offers_nothing_you_cannot_do(self, client):
        page = Page(client, self._outsider(staff=False))
        assert not page.rows
        assert "Nobody here yet" in page.text
        assert reverse("pingpong:player_add") not in page.html

    def test_staff_can_start_it(self, client):
        page = Page(client, self._outsider(staff=True))
        assert not page.rows
        assert page.html.count(reverse("pingpong:player_add")) == 1


@pytest.mark.django_db
def test_the_queries_do_not_grow_with_the_players(client):
    club = ClubFactory()
    season = current_season(club)
    me = member(club=club)

    def add(count):
        for _ in range(count):
            player = member(club=club)
            rated(player, 1500, season=season)
            rated(player, 1500)

    def queries():
        client.force_login(me.user)  # its own queries are not the page's
        cache.clear()
        with CaptureQueriesContext(connection) as captured:
            body = client.get(reverse("pingpong:player_list")).content.decode()
        return len(captured), body.count("data-player-row")

    add(2)
    few, rows = queries()
    assert rows == 3
    add(7)
    many, rows = queries()
    assert rows == 10
    assert many == few
