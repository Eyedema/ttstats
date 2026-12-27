"""The new-match and schedule forms open on the last match's settings (KAN-129)."""
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from pingpong.models import Match
from ttstats.middleware import REQUEST_LOCAL_ATTRS, _thread_locals

from .conftest import (
    ClubFactory,
    ClubMembershipFactory,
    LocationFactory,
    MatchFactory,
    PlayerFactory,
    UserFactory,
)

ADD = "pingpong:match_add"
SCHEDULE = "pingpong:match_schedule"


@pytest.fixture(autouse=True)
def _clean_context():
    def clear():
        for attr in REQUEST_LOCAL_ATTRS:
            if hasattr(_thread_locals, attr):
                delattr(_thread_locals, attr)

    clear()
    yield
    clear()


@pytest.fixture
def me(db):
    return PlayerFactory(with_user=True, name="Me")


@pytest.fixture
def rival(db):
    return PlayerFactory(with_user=True, name="Rival")


def open_form(client, name=ADD, query=""):
    response = client.get(reverse(name) + query)
    assert response.status_code == 200
    return response


def selected(response, name):
    """The option a browser shows as chosen; "" is the empty one."""
    chosen = [
        str(option["value"])
        for _, group, _ in response.context["form"][name].field.widget.optgroups(
            name, response.context["form"][name].field.widget.format_value(
                response.context["form"][name].value()
            )
        )
        for option in group
        if option["selected"]
    ]
    return chosen[0] if chosen else ""


def shown(response, *names):
    return tuple(selected(response, name) for name in names)


@pytest.mark.django_db
class TestNewMatchForm:
    def test_opens_on_the_last_match(self, me, rival, auth_client):
        old, hall = LocationFactory(), LocationFactory()
        now = timezone.now()
        MatchFactory(player1=me, player2=rival, best_of=7, match_type="practice",
                     location=hall, date_played=now, notes="close one")
        MatchFactory(player1=me, best_of=3, location=old, date_played=now - timedelta(days=9))

        page = open_form(auth_client(me.user))

        assert shown(page, "is_double", "player2", "best_of", "match_type", "location") == (
            "False", str(rival.pk), "7", "practice", str(hall.pk),
        )
        assert shown(page, "player1", "player3", "player4") == (str(me.pk), "", "")
        form = page.context["form"]
        # Never the old match's: blank, or now with ?mode=games.
        assert not form["notes"].value() and not form["date_played"].value()

    def test_the_opponent_is_found_from_side_two(self, me, rival, auth_client):
        MatchFactory(player1=rival, player2=me)
        page = open_form(auth_client(me.user))
        assert shown(page, "player1", "player2") == (str(me.pk), str(rival.pk))

    @pytest.mark.parametrize("on_side_one", [True, False])
    def test_doubles_keeps_the_partner_on_my_side(self, me, rival, auth_client, on_side_one):
        partner, other = PlayerFactory(name="Partner"), PlayerFactory(name="Zed")
        ours, theirs = [me, partner], [rival, other]
        sides = (ours, theirs) if on_side_one else (theirs, ours)
        MatchFactory(is_double=True, team1_players=sides[0], team2_players=sides[1])

        page = open_form(auth_client(me.user))

        assert shown(page, "is_double", "player1", "player2") == (
            "True", str(me.pk), str(partner.pk),
        )
        assert set(shown(page, "player3", "player4")) == {str(rival.pk), str(other.pk)}

    def test_the_live_link_never_opens_on_doubles(self, me, rival, auth_client):
        """Live scoring is singles only: its button is hidden for doubles."""
        MatchFactory(is_double=True, best_of=3, team1_players=[me, PlayerFactory()],
                     team2_players=[rival, PlayerFactory()])
        page = open_form(auth_client(me.user), query="?live=1")
        assert shown(page, "is_double", "player2", "player3", "player4") == (
            "False", "", "", "",
        )
        assert selected(page, "best_of") == "3"

    def test_a_first_match_opens_on_the_ordinary_defaults(self, me, auth_client):
        page = open_form(auth_client(me.user))
        assert shown(page, "is_double", "player2", "best_of", "location") == (
            "False", "", "5", "",
        )

    def test_staff_get_their_own_last_match(self, rival, auth_client):
        staff = PlayerFactory(user=UserFactory(is_staff=True), name="Boss")
        now = timezone.now()
        MatchFactory(player1=staff, player2=rival, date_played=now - timedelta(days=1))
        MatchFactory(date_played=now)  # somebody else's, and newer
        page = open_form(auth_client(staff.user))
        assert shown(page, "player1", "player2") == (str(staff.pk), str(rival.pk))

    def test_staff_without_a_player_open_an_empty_form(self, rival, admin_client):
        MatchFactory(player1=rival)
        response = admin_client.get(reverse(ADD))
        assert "player2" not in response.context["form"].initial

    def test_a_deleted_opponent_leaves_the_field_empty(self, me, rival, auth_client):
        MatchFactory(player1=me, player2=rival, best_of=3)
        rival.delete()
        page = open_form(auth_client(me.user))
        assert shown(page, "player2", "best_of") == ("", "3")

    def test_a_match_length_no_longer_offered_is_ignored(self, me, rival, auth_client):
        MatchFactory(player1=me, player2=rival, best_of=11)
        assert selected(open_form(auth_client(me.user)), "best_of") == "5"

    def test_the_query_string_wins(self, me, rival, auth_client):
        other = LocationFactory()
        MatchFactory(player1=me, player2=rival, best_of=3, location=LocationFactory())
        client = auth_client(me.user)
        page = open_form(client, query=f"?best_of=7&location={other.pk}")
        assert shown(page, "player2", "best_of", "location") == (
            str(rival.pk), "7", str(other.pk),
        )
        # "No location", as the lobby says it, is a choice too.
        assert selected(open_form(client, query="?location="), "location") == ""

    def test_a_rejected_form_keeps_what_was_typed(self, me, rival, auth_client):
        MatchFactory(player1=me, player2=rival, best_of=7, location=LocationFactory())
        response = auth_client(me.user).post(reverse(ADD), {
            "is_double": "False", "player2": "", "date_played": "2026-01-02T10:00",
            "match_type": "casual", "best_of": "3", "location": "", "notes": "",
        })
        assert response.status_code == 200
        assert shown(response, "player2", "best_of", "location") == ("", "3", "")
        assert Match.objects.count() == 1


@pytest.mark.django_db
class TestScheduleForm:
    def _body(self, response, name):
        """The schedule template writes its own <option>s: read the HTML."""
        html = response.content.decode()
        select = html[html.index(f'id="id_{name}"'):].split("</select>")[0]
        return [
            part.split('"')[1] for part in select.split("<option ")[1:]
            if "selected" in part.split(">")[0]
        ]

    def test_opens_on_the_last_opponent_and_location(self, me, rival, auth_client):
        hall = LocationFactory()
        MatchFactory(player1=rival, player2=me, location=hall)
        page = open_form(auth_client(me.user), SCHEDULE)
        assert self._body(page, "player2") == [str(rival.pk)]
        assert self._body(page, "location") == [str(hall.pk)]
        assert self._body(page, "player1") == [str(me.pk)]

    def test_after_doubles_only_the_location(self, me, rival, auth_client):
        """Scheduling is singles; which of three people is a guess."""
        hall = LocationFactory()
        MatchFactory(is_double=True, location=hall, team1_players=[me, PlayerFactory()],
                     team2_players=[rival, PlayerFactory()])
        page = open_form(auth_client(me.user), SCHEDULE)
        assert self._body(page, "player2") == []
        assert self._body(page, "location") == [str(hall.pk)]


@pytest.mark.django_db
class TestTenancy:
    @pytest.fixture(autouse=True)
    def clubs_on(self, settings):
        settings.FEATURE_FLAGS = {"clubs": True, "tenancy_canary": False}

    def test_nothing_from_outside_the_club_is_preselected(self, me, rival, auth_client):
        ours, other = ClubFactory(), ClubFactory()
        ClubMembershipFactory(club=ours, user=me.user)
        for row, club in ((me, ours), (rival, other)):
            row.club = club
            row.save()
        elsewhere = LocationFactory(club=other)
        now = timezone.now()
        # In our club, against somebody who has since left it, at a place that
        # moved to another club; and a newer match of the other club.
        MatchFactory(player1=me, player2=rival, club=ours, best_of=3,
                     location=elsewhere, date_played=now - timedelta(days=1))
        MatchFactory(player1=me, player2=rival, club=other, best_of=7, date_played=now)

        client = auth_client(me.user)
        page = open_form(client)
        assert shown(page, "player2", "location", "best_of") == ("", "", "3")
        for name in (ADD, SCHEDULE):
            html = open_form(client, name).content.decode()
            assert "Rival" not in html and elsewhere.name not in html
