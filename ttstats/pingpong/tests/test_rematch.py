"""Rematch: ``services.create_rematch`` and ``POST matches/<pk>/rematch/`` (KAN-127)."""
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from pingpong.models import LiveScorer, Match, Side
from pingpong.services import create_rematch
from ttstats.middleware import REQUEST_LOCAL_ATTRS, _thread_locals

from .conftest import (
    ChampionshipFactory,
    ClubFactory,
    ClubMembershipFactory,
    GameFactory,
    LocationFactory,
    MatchFactory,
    PlayerFactory,
    UserFactory,
    confirm_match,
)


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
def p1(db):
    return PlayerFactory(with_user=True, name="Ada")


@pytest.fixture
def p2(db):
    return PlayerFactory(with_user=True, name="Bob")


def finished_match(side1, side2, **kwargs):
    """A best-of-3 won 2-0 by side 1, confirmed by everybody."""
    match = MatchFactory(
        team1_players=side1, team2_players=side2, **{"best_of": 3, **kwargs}
    )
    GameFactory(match=match, game_number=1)
    GameFactory(match=match, game_number=2)
    confirm_match(match)
    match.refresh_from_db()
    assert match.winner_side == Side.ONE
    return match


@pytest.fixture
def source(p1, p2):
    return finished_match(
        [p1],
        [p2],
        location=LocationFactory(),
        match_type="practice",
        notes="close one",
        date_played=timezone.now() - timedelta(days=3),
    )


def rematches_of(match):
    # all_objects: the default manager hides live matches.
    return Match.all_objects.filter(rematch_of=match)


def age(match, **delta):
    Match.all_objects.filter(pk=match.pk).update(
        created_at=timezone.now() - timedelta(**delta)
    )


@pytest.mark.django_db
class TestCreateRematch:
    def test_copies_the_setup_and_starts_clean(self, source, p1, p2):
        new = create_rematch(source, by=p1, live=False)
        new.refresh_from_db()

        assert new.pk != source.pk
        assert new.rematch_of == source
        assert (new.is_double, new.match_type, new.best_of, new.location) == (
            False, "practice", 3, source.location,
        )
        assert new.sides() == ([p1], [p2])
        assert timezone.now() - new.date_played < timedelta(minutes=1)
        assert new.notes == ""
        assert new.winner_side is None
        assert not new.is_live

    def test_live_makes_the_requester_the_host_on_their_own_side(self, source, p1, p2):
        new = create_rematch(source, by=p2, live=True)
        new.refresh_from_db()

        assert new.is_live
        assert new.scorekeeper == p2
        assert new.sides() == ([p1], [p2])
        host = new.live_scorers.get()
        assert (host.player, host.side, host.role) == (
            p2, Side.TWO, LiveScorer.Role.HOST,
        )
        assert host.can_score_both

    def test_doubles_is_never_live(self, db):
        a, b, c, d = PlayerFactory.create_batch(4, with_user=True)
        source = finished_match([a, b], [c, d], is_double=True)

        new = create_rematch(source, by=a, live=True)

        assert new.is_double
        assert not new.is_live
        side1, side2 = new.sides()
        assert ({*side1}, {*side2}) == ({a, b}, {c, d})

    @pytest.mark.parametrize("live", [True, False])
    def test_a_second_tap_returns_the_first_rematch(self, source, p1, live):
        first = create_rematch(source, by=p1, live=live)
        assert create_rematch(source, by=p1, live=live) == first
        assert rematches_of(source).count() == 1

    def test_switching_to_the_recorder_leaves_an_ordinary_match(self, source, p1, p2):
        create_rematch(source, by=p1, live=True)
        new = create_rematch(source, by=p1, live=False)
        new.refresh_from_db()
        assert (new.is_live, new.live_state, new.scorekeeper) == (False, None, None)
        assert not new.live_scorers.exists()
        assert new.sides() == ([p1], [p2])

    def test_after_two_minutes_it_is_a_new_match(self, source, p1):
        first = create_rematch(source, by=p1, live=True)
        age(first, minutes=2, seconds=5)
        assert create_rematch(source, by=p1, live=True) != first

    def test_a_rematch_with_games_is_not_reused(self, source, p1):
        first = create_rematch(source, by=p1, live=False)
        GameFactory(match=first, game_number=1)
        assert create_rematch(source, by=p1, live=False) != first

    def test_the_opponents_live_rematch_is_not_reused(self, source, p1, p2):
        """Only its scorer can open a live match's scoreboard."""
        theirs = create_rematch(source, by=p2, live=True)
        assert create_rematch(source, by=p1, live=True) != theirs

    def test_the_opponents_non_live_rematch_is_shared(self, source, p1, p2):
        """Either player can record it, so two taps are still one match."""
        theirs = create_rematch(source, by=p2, live=False)
        assert create_rematch(source, by=p1, live=False) == theirs

    def test_deleting_the_source_keeps_the_rematch(self, source, p1):
        new = create_rematch(source, by=p1, live=False)
        source.delete()
        new.refresh_from_db()
        assert new.rematch_of is None


def post(client, match, live=None, **data):
    if live is not None:
        data["live"] = live
    return client.post(reverse("pingpong:match_rematch", args=[match.pk]), data)


@pytest.mark.django_db
class TestMatchRematchView:
    def test_live_lands_on_a_working_scoreboard(self, source, p1, auth_client):
        client = auth_client(p1.user)
        response = post(client, source, live="1")

        new = rematches_of(source).get()
        assert new.is_live
        assert response.status_code == 302
        assert response.url == reverse("pingpong:live_scoreboard", args=[new.pk])
        assert client.get(response.url).status_code == 200

    @pytest.mark.parametrize("live", [None, "0", ""])
    def test_without_live_lands_on_the_match(self, source, p1, auth_client, live):
        client = auth_client(p1.user)
        response = post(client, source, live=live)

        new = rematches_of(source).get()
        assert not new.is_live
        assert response.url == reverse("pingpong:match_detail", args=[new.pk])
        assert client.get(response.url).status_code == 200

    def test_games_lands_on_the_recorder_and_can_be_played_there(
        self, source, p1, p2, auth_client
    ):
        """The between-games recorder: only the loser's points are tapped in."""
        client = auth_client(p1.user)
        response = post(client, source, games="1")

        new = rematches_of(source).get()
        assert not new.is_live
        assert response.url == reverse("pingpong:match_games", args=[new.pk])
        page = client.get(response.url)
        assert page.status_code == 200

        games = [
            {"number": 1, "side1": 7, "side2": 11},
            {"number": 2, "side1": 10, "side2": 12},
        ]
        answer = client.post(
            reverse("pingpong:match_games_sync", args=[new.pk]),
            {
                "user_id": p1.user.pk,
                "base_rev": page.context["bootstrap"]["rev"],
                "base_games": [],
                "games": games,
                "finish": True,
            },
            content_type="application/json",
        )
        assert answer.status_code == 200
        assert answer.json()["finished"]
        new.refresh_from_db()
        assert new.winner_side == Side.TWO
        assert new.is_rematchable

    def test_doubles_can_go_to_the_recorder(self, auth_client):
        a, b, c, d = PlayerFactory.create_batch(4, with_user=True)
        source = finished_match([a, b], [c, d], is_double=True)
        client = auth_client(a.user)
        response = post(client, source, games="1")
        new = rematches_of(source).get()
        assert response.url == reverse("pingpong:match_games", args=[new.pk])
        assert client.get(response.url).status_code == 200

    def test_the_other_button_switches_an_unstarted_rematch(
        self, source, p1, auth_client
    ):
        """The buttons sit side by side: a wrong tap, then the right one."""
        client = auth_client(p1.user)
        for data, page in (
            ({"live": "1"}, "live_scoreboard"),
            ({"games": "1"}, "match_games"),
            ({"live": "1"}, "live_scoreboard"),
        ):
            response = client.post(
                reverse("pingpong:match_rematch", args=[source.pk]), data
            )
            new = rematches_of(source).get()
            assert response.url == reverse(f"pingpong:{page}", args=[new.pk])
            assert client.get(response.url).status_code == 200

    def test_a_started_live_rematch_is_reopened_not_switched(
        self, source, p1, auth_client
    ):
        client = auth_client(p1.user)
        live = post(client, source, "1")
        new = rematches_of(source).get()
        client.post(
            reverse("pingpong:live_start", args=[new.pk]),
            {"initial_server": "team1"},
            content_type="application/json",
        )
        new.refresh_from_db()
        assert new.live_state["started"]
        assert post(client, source, games="1").url == live.url
        assert rematches_of(source).get().is_live

    def test_double_post_makes_one_match(self, source, p1, auth_client):
        client = auth_client(p1.user)
        assert post(client, source, "1").url == post(client, source, "1").url
        assert rematches_of(source).count() == 1

    def test_doubles_with_live_lands_on_the_match(self, auth_client):
        a, b, c, d = PlayerFactory.create_batch(4, with_user=True)
        source = finished_match([a, b], [c, d], is_double=True)
        response = post(auth_client(c.user), source, live="1")
        new = rematches_of(source).get()
        assert not new.is_live
        assert response.url == reverse("pingpong:match_detail", args=[new.pk])

    def test_get_is_refused(self, source, p1, auth_client):
        url = reverse("pingpong:match_rematch", args=[source.pk])
        assert auth_client(p1.user).get(url).status_code == 405
        assert not rematches_of(source).exists()

    def test_anonymous_goes_to_login(self, source, client):
        response = post(client, source, live="1")
        assert response.status_code == 302
        assert reverse("login") in response.url
        assert not rematches_of(source).exists()

    def test_outsider_gets_404(self, source, auth_client):
        outsider = PlayerFactory(with_user=True)
        assert post(auth_client(outsider.user), source).status_code == 404
        assert not rematches_of(source).exists()

    @pytest.mark.parametrize("with_player", [True, False])
    def test_staff_who_did_not_play_gets_403(self, source, auth_client, with_player):
        staff = UserFactory(is_staff=True)
        if with_player:
            PlayerFactory(user=staff)
        assert post(auth_client(staff), source).status_code == 403
        assert not rematches_of(source).exists()

    def test_staff_who_played_may(self, p2, auth_client):
        staff = PlayerFactory(user=UserFactory(is_staff=True))
        source = finished_match([staff], [p2])
        assert post(auth_client(staff.user), source, "1").status_code == 302
        assert rematches_of(source).count() == 1

    def test_match_without_a_winner_gets_404(self, p1, p2, auth_client):
        source = MatchFactory(player1=p1, player2=p2)
        assert post(auth_client(p1.user), source).status_code == 404
        assert not rematches_of(source).exists()

    def test_championship_match_gets_404(self, p1, p2, auth_client):
        championship = ChampionshipFactory(with_entries=[[p1], [p2]])
        source = finished_match([p1], [p2], championship=championship)
        assert post(auth_client(p1.user), source).status_code == 404
        assert not rematches_of(source).exists()

    def test_match_with_a_deleted_opponent_gets_404(self, source, p1, p2, auth_client):
        """Deleting a player drops their participant row: nobody to play."""
        p2.delete()
        assert post(auth_client(p1.user), source).status_code == 404
        assert not rematches_of(source).exists()


BUTTON = 'data-testid="rematch"'


@pytest.mark.django_db
class TestRematchOnTheMatchPage:
    def _page(self, client, match):
        response = client.get(reverse("pingpong:match_detail", args=[match.pk]))
        assert response.status_code == 200
        return response.content.decode()

    def test_singles_offers_the_recorder_and_live(self, source, p1, auth_client):
        body = self._page(auth_client(p1.user), source)
        assert BUTTON in body
        assert f'action="{reverse("pingpong:match_rematch", args=[source.pk])}"' in body
        assert 'name="games"' in body and 'name="live"' in body

    def test_doubles_offers_no_live_scoring(self, auth_client):
        a, b, c, d = PlayerFactory.create_batch(4, with_user=True)
        source = finished_match([a, b], [c, d], is_double=True)
        body = self._page(auth_client(d.user), source)
        assert BUTTON in body
        assert 'name="live"' not in body

    def test_offered_before_the_result_is_confirmed(self, p1, p2, auth_client):
        """The next game does not wait for the other phone to agree."""
        for player in (p1, p2):
            player.user.profile.email_verified = True
            player.user.profile.save()
        match = MatchFactory(player1=p1, player2=p2, best_of=1)
        GameFactory(match=match, game_number=1)
        match.refresh_from_db()
        assert match.winner_side and not match.is_confirmed
        assert BUTTON in self._page(auth_client(p2.user), match)

    def test_not_offered_while_the_match_is_going(self, p1, p2, auth_client):
        match = MatchFactory(player1=p1, player2=p2)
        assert BUTTON not in self._page(auth_client(p1.user), match)

    def test_not_offered_for_a_championship_match(self, p1, p2, auth_client):
        championship = ChampionshipFactory(with_entries=[[p1], [p2]])
        match = finished_match([p1], [p2], championship=championship)
        assert BUTTON not in self._page(auth_client(p1.user), match)

    def test_not_offered_to_staff_who_did_not_play(self, source, auth_client):
        staff = PlayerFactory(user=UserFactory(is_staff=True))
        assert BUTTON not in self._page(auth_client(staff.user), source)


@pytest.mark.django_db
class TestPlayAgainOnToday:
    def _today(self, client):
        response = client.get(reverse("pingpong:dashboard"))
        assert response.status_code == 200
        return response

    def test_offers_the_newest_finished_match(self, source, p1, auth_client):
        cy = PlayerFactory(with_user=True, name="Cy")
        newest = finished_match([cy], [p1])
        response = self._today(auth_client(p1.user))

        card = response.context["play_again"]
        assert card["match"] == newest
        assert (card["opponent_label"], card["my_score"], card["their_score"]) == (
            "Cy", 0, 2,
        )
        body = response.content.decode()
        assert body.count(BUTTON) == 1
        assert "Play again vs Cy" in body

    def test_skips_unfinished_and_championship_matches(
        self, source, p1, p2, auth_client
    ):
        championship = ChampionshipFactory(with_entries=[[p1], [p2]])
        finished_match([p1], [p2], championship=championship)
        MatchFactory(player1=p1, player2=p2)
        response = self._today(auth_client(p1.user))
        assert response.context["play_again"]["match"] == source

    def test_absent_without_a_match_to_repeat(self, p1, auth_client):
        response = self._today(auth_client(p1.user))
        assert response.context["play_again"] is None
        assert BUTTON not in response.content.decode()

    def test_staff_get_their_own_match_not_somebody_elses(self, source, auth_client):
        staff = PlayerFactory(user=UserFactory(is_staff=True))
        assert self._today(auth_client(staff.user)).context["play_again"] is None


@pytest.mark.django_db
class TestRematchTenancy:
    @pytest.fixture(autouse=True)
    def clubs_on(self, settings):
        settings.FEATURE_FLAGS = {"clubs": True, "tenancy_canary": False}

    def _member(self, club, **user_kwargs):
        user = UserFactory(**user_kwargs)
        ClubMembershipFactory(club=club, user=user)
        return PlayerFactory(user=user, club=club)

    @pytest.mark.parametrize("live", ["0", "1"])
    def test_the_rematch_is_in_the_club_and_opens(self, auth_client, live):
        club = ClubFactory()
        me, them = self._member(club), self._member(club)
        source = finished_match([me], [them], club=club)
        client = auth_client(me.user)

        response = post(client, source, live)

        assert rematches_of(source).get().club == club
        assert client.get(response.url).status_code == 200

    @pytest.mark.parametrize("is_staff", [False, True])
    def test_another_clubs_match_gets_404(self, auth_client, is_staff):
        """Even for somebody who played in it, and even for staff."""
        ours, other = ClubFactory(), ClubFactory()
        me, them = self._member(ours, is_staff=is_staff), self._member(other)
        source = finished_match([me], [them], club=other)

        assert post(auth_client(me.user), source, "1").status_code == 404
        assert not rematches_of(source).exists()
