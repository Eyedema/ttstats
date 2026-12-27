"""Form choices stop at the club boundary (KAN-169).

Two layers: every form in `forms.py` is checked for foreign choices, so a new
one cannot repeat the leak, and the edit/convert screens are driven end to end
(GET and POST) as a member of one club while another club exists.
"""
import inspect

import pytest
from django import forms as django_forms
from django.urls import reverse
from django.utils import timezone

from pingpong import forms
from pingpong.models import Championship, Location, Match, Player, ScheduledMatch
from ttstats.middleware import REQUEST_LOCAL_ATTRS, _thread_locals

from .conftest import (
    ChampionshipFactory,
    ClubFactory,
    ClubMembershipFactory,
    GameFactory,
    LocationFactory,
    MatchFactory,
    PlayerFactory,
    ScheduledMatchFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

ALL_FORMS = [
    form
    for _, form in inspect.getmembers(forms, inspect.isclass)
    if issubclass(form, django_forms.BaseForm) and form.__module__ == forms.__name__
]


@pytest.fixture(autouse=True)
def _clean_thread_locals():
    def clear():
        for attr in REQUEST_LOCAL_ATTRS:
            if hasattr(_thread_locals, attr):
                delattr(_thread_locals, attr)

    clear()
    yield
    clear()


@pytest.fixture
def clubs_on(settings):
    settings.FEATURE_FLAGS = {"clubs": True}


@pytest.fixture
def clubs_off(settings):
    settings.FEATURE_FLAGS = {"clubs": False}


class World:
    """Our club with a finished and a scheduled match, plus a foreign club."""

    def __init__(self):
        self.club = ClubFactory()
        self.user = UserFactory()
        ClubMembershipFactory(club=self.club, user=self.user)
        self.me = PlayerFactory(user=self.user, club=self.club)
        self.rival = PlayerFactory(club=self.club)
        self.home = LocationFactory(club=self.club)
        self.annex = LocationFactory(club=self.club)

        other = ClubFactory()
        self.foreign_player = PlayerFactory(club=other)
        self.foreign_location = LocationFactory(club=other)

        self.match = MatchFactory(
            player1=self.me, player2=self.rival, club=self.club, location=self.home
        )
        for number in (1, 2, 3):
            GameFactory(
                match=self.match, game_number=number, team1_score=11, team2_score=5
            )
        self.scheduled = ScheduledMatchFactory(
            player1=self.me, player2=self.rival, club=self.club, location=self.home
        )
        self.championship = ChampionshipFactory(
            created_by=self.me, club=self.club, location=self.home
        )

    def make_staff(self):
        self.user.is_staff = True
        self.user.save()

    def convert_data(self, **overrides):
        return {
            "is_double": "False",
            "date_played": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "location": self.home.pk,
            "match_type": "casual",
            "best_of": 5,
            "notes": "",
            "player1": self.me.pk,
            "player2": self.rival.pk,
        } | overrides


@pytest.fixture
def world():
    return World()


@pytest.fixture
def member(client, world):
    client.force_login(world.user)
    return client


def _edit_url(world, name):
    pk = {
        "match_edit": world.match.pk,
        "scheduled_match_edit": world.scheduled.pk,
        "scheduled_match_convert": world.scheduled.pk,
        "championship_edit": world.championship.pk,
    }[name]
    return reverse(f"pingpong:{name}", args=[pk])


EDIT_SCREENS = (
    "match_edit",
    "scheduled_match_edit",
    "scheduled_match_convert",
    "championship_edit",
)


class TestEveryFormIsScoped:
    @pytest.mark.parametrize("form_class", ALL_FORMS, ids=lambda f: f.__name__)
    def test_no_foreign_player_or_location_is_offered(self, form_class, world, clubs_on):
        """If this fails for a new form, add `ScopedChoicesMixin` and name the
        field in `scoped_choice_fields`."""
        _thread_locals.user = world.user
        _thread_locals.club = world.club

        for name, field in form_class().fields.items():
            queryset = getattr(field, "queryset", None)
            if queryset is None or queryset.model not in (Player, Location):
                continue
            assert not queryset.exclude(club=world.club).exists(), name


class TestEditScreensOffer:
    @pytest.mark.parametrize("name", EDIT_SCREENS)
    def test_only_our_locations_with_the_current_one_selected(
        self, name, world, member, clubs_on
    ):
        form = member.get(_edit_url(world, name)).context["form"]

        assert set(form.fields["location"].queryset) == {world.home, world.annex}
        assert f'<option value="{world.home.pk}" selected>' in str(form["location"])

    @pytest.mark.parametrize("staff", [False, True])
    def test_convert_offers_only_our_players_with_the_sides_selected(
        self, staff, world, member, clubs_on
    ):
        if staff:
            world.make_staff()
        form = member.get(_edit_url(world, "scheduled_match_convert")).context["form"]

        for number in (1, 2, 3, 4):
            assert set(form.fields[f"player{number}"].queryset) == {
                world.me, world.rival,
            }
        assert f'<option value="{world.me.pk}" selected>' in str(form["player1"])
        assert f'<option value="{world.rival.pk}" selected>' in str(form["player2"])

    @pytest.mark.parametrize("name", EDIT_SCREENS)
    def test_with_clubs_off_everything_is_still_offered(
        self, name, world, member, clubs_off
    ):
        form = member.get(_edit_url(world, name)).context["form"]

        assert world.foreign_location in form.fields["location"].queryset
        if "player1" in form.fields:
            assert world.foreign_player in form.fields["player1"].queryset


class TestPostingAForeignId:
    def test_match_edit_refuses_a_foreign_location(self, world, member, clubs_on):
        response = member.post(
            _edit_url(world, "match_edit"),
            {"location": world.foreign_location.pk, "notes": "changed"},
        )

        assert response.status_code == 200
        assert "location" in response.context["form"].errors
        saved = Match.all_objects.get(pk=world.match.pk)
        assert saved.location == world.home
        assert saved.notes != "changed"

    def test_scheduled_match_edit_refuses_a_foreign_location(
        self, world, member, clubs_on
    ):
        response = member.post(
            _edit_url(world, "scheduled_match_edit"),
            {
                "scheduled_date": world.scheduled.scheduled_date.isoformat(),
                "scheduled_time": "09:30",
                "location": world.foreign_location.pk,
            },
        )

        assert response.status_code == 200
        assert "location" in response.context["form"].errors
        saved = ScheduledMatch.all_objects.get(pk=world.scheduled.pk)
        assert saved.location == world.home
        assert saved.scheduled_time == world.scheduled.scheduled_time

    def test_championship_edit_refuses_a_foreign_location(
        self, world, member, clubs_on
    ):
        response = member.post(
            _edit_url(world, "championship_edit"),
            {
                "name": "Renamed",
                "description": "",
                "location": world.foreign_location.pk,
                "status": world.championship.status,
            },
        )

        assert response.status_code == 200
        assert "location" in response.context["form"].errors
        saved = Championship.all_objects.get(pk=world.championship.pk)
        assert saved.location == world.home
        assert saved.name != "Renamed"

    @pytest.mark.parametrize("field", ["location", "player2"])
    def test_convert_refuses_a_foreign_row(self, field, world, member, clubs_on):
        # Staff, because the player fields are locked for everyone else.
        world.make_staff()
        foreign = {
            "location": world.foreign_location, "player2": world.foreign_player,
        }[field]
        before = Match.all_objects.count()

        response = member.post(
            _edit_url(world, "scheduled_match_convert"),
            world.convert_data(**{field: foreign.pk}),
        )

        assert response.status_code == 200
        assert field in response.context["form"].errors
        assert Match.all_objects.count() == before
        assert ScheduledMatch.all_objects.get(pk=world.scheduled.pk).match is None

    def test_a_member_cannot_swap_in_a_foreign_player(self, world, member, clubs_on):
        """Their player fields are locked: the posted id is ignored."""
        member.post(
            _edit_url(world, "scheduled_match_convert"),
            world.convert_data(player2=world.foreign_player.pk),
        )

        converted = ScheduledMatch.all_objects.get(pk=world.scheduled.pk).match
        assert set(converted.participants.values_list("player_id", flat=True)) == {
            world.me.pk, world.rival.pk,
        }


class TestTheHappyPathStillSaves:
    def test_editing_then_converting_within_the_club(self, world, member, clubs_on):
        member.post(
            _edit_url(world, "match_edit"),
            {"location": world.annex.pk, "notes": "moved"},
        )
        member.post(
            _edit_url(world, "scheduled_match_edit"),
            {
                "scheduled_date": world.scheduled.scheduled_date.isoformat(),
                "scheduled_time": "09:30",
                "location": world.annex.pk,
            },
        )
        member.post(
            _edit_url(world, "scheduled_match_convert"),
            world.convert_data(location=world.annex.pk),
        )

        edited = Match.all_objects.get(pk=world.match.pk)
        assert (edited.location, edited.notes) == (world.annex, "moved")
        scheduled = ScheduledMatch.all_objects.get(pk=world.scheduled.pk)
        assert scheduled.location == world.annex
        assert scheduled.match.location == world.annex
