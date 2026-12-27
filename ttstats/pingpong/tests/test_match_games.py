"""The between-games recorder: page, sync endpoint and ways in.

The phone's half (`match_games.js`) is tested in tests/js/match_games.test.mjs;
what only a browser can show, in tests/e2e/match-games*.spec.js.
"""

import datetime
import json
import re

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from pingpong import live_scoring as ls
from pingpong import offline, services
from pingpong.models import (
    ChampionshipEntry,
    Game,
    Match,
    MatchConfirmation,
    MatchPointSummary,
    PointEvent,
    RatingChange,
    Side,
)

from .conftest import (
    ChampionshipFactory,
    ClubFactory,
    ClubMembershipFactory,
    GameFactory,
    MatchFactory,
    PlayerFactory,
    UserFactory,
    live_match,
)

A = (11, 5)  # side 1 wins
B = (7, 11)  # side 2 wins


def _player(verified=True, **kwargs):
    player = PlayerFactory(with_user=True, **kwargs)
    player.user.profile.email_verified = verified
    player.user.profile.save()
    return player


def _client(player):
    client = Client()
    client.force_login(player.user)
    return client


def _games(*scores):
    """``_games(A, B)`` -> the wire shape, numbered from 1."""
    return [
        {"number": n, "side1": s1, "side2": s2}
        for n, (s1, s2) in enumerate(scores, start=1)
    ]


def _stored(match):
    return [
        (g.game_number, g.team1_score, g.team2_score, g.winner_side)
        for g in Game.all_objects.filter(match=match).order_by("game_number")
    ]


def _confirmed(match):
    return set(
        MatchConfirmation.objects.filter(match=match).values_list("player", flat=True)
    )


def _sync(client, match, games, *, base=(), rev=0, finish=False, override=None):
    body = {
        # The signed-in user's own pk, as the page sends it.
        "user_id": int(client.session.get("_auth_user_id", 0)),
        "base_rev": rev,
        "base_games": list(base),
        "games": list(games),
        "finish": finish,
    }
    body.update(override or {})
    return client.post(
        reverse("pingpong:match_games_sync", args=[match.pk]),
        data=json.dumps(body),
        content_type="application/json",
    )


def _state(client, match):
    return client.get(reverse("pingpong:match_games_sync", args=[match.pk])).json()


@pytest.fixture
def me():
    return _player(name="Ubaldo")


@pytest.fixture
def luca():
    return _player(name="Luca")


@pytest.fixture
def match(me, luca):
    return MatchFactory(player1=me, player2=luca, best_of=5)


@pytest.fixture
def client(me):
    return _client(me)


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRecorderPage:
    def _get(self, client, match):
        return client.get(reverse("pingpong:match_games", args=[match.pk]))

    def test_a_participant_gets_it_with_the_identity_the_worker_files_it_under(
        self, client, match
    ):
        resp = self._get(client, match)
        assert resp.status_code == 200
        identity = re.search(
            r'name="ttstats-identity" content="([^"]+)"', resp.content.decode()
        ).group(1)
        assert resp[offline.IDENTITY_HEADER] == identity
        assert offline.SNAPSHOT_HEADER not in resp

    def test_the_title_names_the_match(self, client, match):
        # The offline page lists it by title.
        assert (
            "<title>Ubaldo vs Luca - TTStats</title>"
            in self._get(client, match).content.decode()
        )

    def test_both_players_and_club_staff_may_open_it(self, match, luca):
        assert self._get(_client(luca), match).status_code == 200
        staff = PlayerFactory(user=UserFactory(is_staff=True))
        assert self._get(_client(staff), match).status_code == 200

    def test_an_outsider_gets_404(self, match):
        assert self._get(_client(_player()), match).status_code == 404

    def test_a_championship_entrant_who_does_not_play_gets_403(self, me, luca):
        entrant = _player()
        cup = ChampionshipFactory(with_entries=[[me], [luca], [entrant]])
        match = MatchFactory(player1=me, player2=luca, championship=cup)
        # They can see the match, which is why visibility alone is not enough.
        detail = _client(entrant).get(reverse("pingpong:match_detail", args=[match.pk]))
        assert detail.status_code == 200
        assert self._get(_client(entrant), match).status_code == 403
        assert _sync(_client(entrant), match, _games(A)).status_code == 403
        assert _stored(match) == []

    def test_anonymous_goes_to_login(self, match):
        resp = self._get(Client(), match)
        assert resp.status_code == 302 and "/accounts/login/" in resp.url

    def test_a_live_match_is_404(self, me, luca):
        live = live_match(me, luca)
        assert self._get(_client(me), live).status_code == 404
        assert _sync(_client(me), live, _games(A)).status_code == 404

    def test_a_finished_match_still_answers_but_is_not_kept_offline(
        self, client, match
    ):
        # A redirect would strand a phone holding a Finish whose answer was
        # lost, or scores that differ.
        for n in (1, 2, 3):
            GameFactory(match=match, game_number=n)
        resp = self._get(client, match)
        assert resp.status_code == 200
        assert resp.context["bootstrap"]["finished"] is True
        assert offline.IDENTITY_HEADER not in resp

    def test_doubles_joins_the_names(self, me):
        others = [_player(name=n) for n in ("Ann", "Bob", "Cat")]
        match = MatchFactory(
            team1_players=[me, others[0]], team2_players=others[1:], is_double=True
        )
        resp = self._get(_client(others[2]), match)
        assert resp.context["config"]["labels"] == ["Ubaldo & Ann", "Bob & Cat"]

    def test_the_keys_carry_scores_the_rules_accept(self, client, match):
        body = self._get(client, match).content.decode()
        keys = re.findall(r'data-loser="(\d+)" data-winner="(\d+)"', body)
        pairs = [(int(loser), int(winner)) for loser, winner in keys]
        assert [loser for loser, _ in pairs] == list(range(31))
        assert all(ls.is_valid_final_score(winner, loser) for loser, winner in pairs)

    def test_the_markup_states_no_score(self, client, match):
        """A stored copy is safe only because the page rebuilds from the
        phone's record: the server's games may appear in the JSON, nowhere else."""
        GameFactory(match=match, game_number=1, team1_score=23, team2_score=25)
        body = self._get(client, match).content.decode()
        markup = re.sub(r"<script.*?</script>", "", body, flags=re.DOTALL)
        assert "25" in body
        assert not re.search(r"23\s*[–-]\s*25", markup)

    def test_everything_the_script_reveals_starts_hidden(self, client, match):
        body = self._get(client, match).content.decode()
        assert re.search(r"<div data-mg-app hidden", body)
        assert reverse("pingpong:game_add", args=[match.pk]) in body
        assert "data-no-pull-refresh" in body

    def test_play_is_the_active_tab(self, client, match):
        assert self._get(client, match).context["nav_tab"] == "play"


# ---------------------------------------------------------------------------
# Sync: applying a list
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSync:
    def test_get_is_the_current_state(self, client, match):
        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)
        state = _state(client, match)
        assert state.pop("csrf_token")
        assert state == {
            "user_id": match.side1_players[0].user.pk,
            "rev": 0,
            "games": _games(A),
            "best_of": 5,
            "games_to_win": 3,
            "finished": False,
            "redirect_url": None,
        }

    def test_add_correct_and_undo(self, client, match):
        resp = _sync(client, match, _games(A))
        assert resp.status_code == 200
        assert resp.json()["rev"] == 1
        assert resp.json()["games"] == _games(A)
        assert _stored(match) == [(1, 11, 5, Side.ONE)]

        resp = _sync(client, match, _games(B), base=_games(A), rev=1)
        assert resp.json()["rev"] == 2
        assert _stored(match) == [(1, 7, 11, Side.TWO)]

        resp = _sync(client, match, [], base=_games(B), rev=2)
        assert resp.json()["rev"] == 3
        assert _stored(match) == []
        match.refresh_from_db()
        assert (match.team1_score_cache, match.team2_score_cache) == (0, 0)

    def test_the_games_need_not_arrive_in_order(self, client, match):
        assert _sync(client, match, list(reversed(_games(A, B)))).status_code == 200
        assert [row[0] for row in _stored(match)] == [1, 2]

    def test_a_correction_keeps_the_row_and_its_duration(self, client, match):
        game = GameFactory(match=match, game_number=1, duration_minutes=9)
        _sync(client, match, _games(B), base=_games(A))
        changed = Game.all_objects.get(match=match)
        assert changed.pk == game.pk and changed.duration_minutes == 9
        assert changed.winner_side == Side.TWO

    def test_the_same_request_twice_writes_once(self, client, match):
        _sync(client, match, _games(A))
        pk = Game.all_objects.get(match=match).pk
        again = _sync(client, match, _games(A))
        assert again.status_code == 200
        assert again.json()["rev"] == 1
        assert Game.all_objects.get(match=match).pk == pk

    def test_a_stale_revision_is_a_conflict_with_the_current_state(self, client, match):
        _sync(client, match, _games(A))
        resp = _sync(client, match, _games(B), base=_games(A), rev=0)
        assert resp.status_code == 409
        assert resp.json()["error"] == "conflict"
        assert resp.json()["games"] == _games(A) and resp.json()["rev"] == 1
        assert _stored(match) == [(1, 11, 5, Side.ONE)]

    def test_a_delayed_request_does_not_bring_back_an_undone_game(self, client, match):
        _sync(client, match, _games(A))
        _sync(client, match, _games(A, B), base=_games(A), rev=1)
        _sync(client, match, _games(A), base=_games(A, B), rev=2)
        late = _sync(client, match, _games(A, B), base=_games(A), rev=1)
        assert late.status_code == 409
        assert len(_stored(match)) == 1

    def test_a_game_from_the_old_form_is_a_conflict_not_an_overwrite(
        self, client, match
    ):
        # The form does not bump the revision; the contents catch it.
        client.post(
            reverse("pingpong:game_add", args=[match.pk]),
            {"game_number": 1, "team1_score": 11, "team2_score": 9},
        )
        resp = _sync(client, match, _games(A))
        assert resp.status_code == 409
        assert resp.json()["games"] == _games((11, 9))

    def test_a_score_that_cannot_happen_is_refused(self, client, match):
        for score in ((11, 10), (13, 5), (5, 3), (11, 11)):
            assert _sync(client, match, _games(score)).status_code == 400
        assert _stored(match) == []

    def test_an_old_score_the_rule_refuses_does_not_block_the_others(
        self, client, match
    ):
        GameFactory(match=match, game_number=1, team1_score=13, team2_score=5)
        odd = _games((13, 5))
        assert _sync(client, match, _games((13, 5), A), base=odd).status_code == 200
        assert len(_stored(match)) == 2

    @pytest.mark.parametrize("finish", [False, True])
    def test_a_game_after_the_match_was_won_is_refused(self, client, match, finish):
        """With the state: the phone may not know that "best of" was shortened."""
        _sync(client, match, _games(A, B, A))
        Match.all_objects.filter(pk=match.pk).update(best_of=3)
        resp = _sync(
            client,
            match,
            _games(A, B, A, A),
            base=_games(A, B, A),
            rev=1,
            finish=finish,
        )
        assert resp.status_code == 409
        assert resp.json()["error"] == "conflict"
        assert resp.json()["games_to_win"] == 2
        assert resp.json()["games"] == _games(A, B, A)
        assert len(_stored(match)) == 3
        match.refresh_from_db()
        assert match.winner_side is None

    def test_a_decided_list_must_say_finish_and_an_undecided_one_must_not(
        self, client, match
    ):
        for games, finish in ((_games(A, A, A), False), (_games(A, A), True)):
            resp = _sync(client, match, games, finish=finish)
            assert resp.status_code == 409 and resp.json()["error"] == "conflict"
        assert _stored(match) == []
        match.refresh_from_db()
        assert match.winner_side is None

    def test_finish_is_refused_once_the_match_was_made_longer(self, client, match):
        _sync(client, match, _games(A, A))
        Match.all_objects.filter(pk=match.pk).update(best_of=7)
        resp = _sync(
            client, match, _games(A, A, A), base=_games(A, A), rev=1, finish=True
        )
        assert resp.status_code == 409
        assert resp.json()["games_to_win"] == 4

    @pytest.mark.parametrize(
        "override",
        [
            {"user_id": None},
            {"user_id": "1"},
            {"user_id": True},
            {"base_rev": True},
            {"base_rev": "0"},
            {"base_rev": -1},
            {"base_rev": None},
            {"finish": 1},
            {"finish": None},
            {"games": None},
            {"games": {}},
            {"games": ["11-5"]},
            {"base_games": None},
            {"games": [{"number": 1, "side1": 11}]},
            {"games": [{"number": 1, "side1": True, "side2": 11}]},
            {"games": [{"number": 1, "side1": 11.0, "side2": 5}]},
            {"games": [{"number": 1, "side1": 11, "side2": -1}]},
            {"games": [{"number": 1, "side1": 10**30, "side2": 5}]},
            {"games": [{"number": 0, "side1": 11, "side2": 5}]},
            {"games": [{"number": 10**12, "side1": 11, "side2": 5}]},
            {"games": _games(A) + _games(B)},
        ],
    )
    def test_a_malformed_body_is_400_and_writes_nothing(self, client, match, override):
        resp = _sync(client, match, _games(A), override=override)
        assert resp.status_code == 400
        assert _stored(match) == []

    @pytest.mark.parametrize(
        "raw",
        ["", "nope", "[]", "\xff", "[" * 100_000, "1" * 5000],
        ids=["empty", "text", "list", "latin-1", "deep", "huge-int"],
    )
    def test_a_body_that_is_not_an_object_is_400(self, client, match, raw):
        resp = client.post(
            reverse("pingpong:match_games_sync", args=[match.pk]),
            data=raw.encode("latin-1"),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_an_expired_session_writes_nothing(self, match):
        resp = _sync(Client(), match, _games(A))
        assert resp.status_code == 302 and "/accounts/login/" in resp.url
        assert _stored(match) == []

    def test_csrf_is_enforced(self, me, match):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(me.user)
        assert _sync(strict, match, _games(A)).status_code == 403
        token = _state(strict, match)["csrf_token"]
        resp = strict.post(
            reverse("pingpong:match_games_sync", args=[match.pk]),
            data=json.dumps(
                {
                    "user_id": me.user.pk,
                    "base_rev": 0,
                    "base_games": [],
                    "games": _games(A),
                    "finish": False,
                }
            ),
            content_type="application/json",
            headers={"X-CSRFToken": token},
        )
        assert resp.status_code == 200

    def test_another_account_cannot_send_or_confirm_my_scores(self, match, me, luca):
        """My recorder is open in one tab; Luca signs in from another. The page
        fetches a fresh CSRF token and repeats my request, now as Luca."""
        for games, finish in ((_games(A), False), (_games(A, A, A), True)):
            resp = _sync(
                _client(luca),
                match,
                games,
                finish=finish,
                override={"user_id": me.user.pk},
            )
            assert resp.status_code == 401
            assert "redirect_url" not in resp.json()
        assert _stored(match) == []
        assert not MatchConfirmation.objects.filter(match=match).exists()
        # Signed in again, mine still go in.
        assert _sync(_client(me), match, _games(A)).status_code == 200

    def test_the_other_player_can_carry_on(self, client, match, luca):
        _sync(client, match, _games(A))
        resp = _sync(_client(luca), match, _games(A, B), base=_games(A), rev=1)
        assert resp.status_code == 200
        assert len(_stored(match)) == 2


# ---------------------------------------------------------------------------
# Finishing: the ordinary pipeline, once
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestFinish:
    def test_it_asks_everyone_once_and_rates_once_when_confirmed(
        self, client, match, me, luca, mailoutbox
    ):
        _sync(client, match, _games(A, B, A))
        assert mailoutbox == []
        games = _games(A, B, A, A)
        resp = _sync(client, match, games, base=_games(A, B, A), rev=1, finish=True)
        assert resp.status_code == 200
        assert resp.json()["finished"] is True
        assert resp.json()["redirect_url"] == reverse(
            "pingpong:match_detail", args=[match.pk]
        )
        # Whoever finishes agrees to the score, inside this (CSRF-checked) POST.
        assert _confirmed(match) == {me.pk}
        match.refresh_from_db()
        assert match.winner_side == Side.ONE
        assert (match.team1_score_cache, match.team2_score_cache) == (3, 1)
        assert (
            not match.is_confirmed
            and not RatingChange.objects.filter(match=match).exists()
        )
        assert sorted(m.to[0] for m in mailoutbox) == sorted(
            [me.user.email, luca.user.email]
        )

        # The answer was lost and the phone repeats it: nothing happens twice.
        again = _sync(client, match, games, base=_games(A, B, A), rev=1, finish=True)
        assert again.status_code == 200
        assert again.json()["redirect_url"] == resp.json()["redirect_url"]
        assert len(mailoutbox) == 2
        assert _confirmed(match) == {me.pk}

        _client(luca).post(reverse("pingpong:match_confirm", args=[match.pk]))
        match.refresh_from_db()
        assert match.is_confirmed
        changes = RatingChange.objects.filter(match=match, rating__season=None)
        assert sorted(changes.values_list("player_id", flat=True)) == sorted(
            [me.pk, luca.pk]
        )

        # Still nothing twice, once rated.
        assert (
            _sync(
                client, match, games, base=_games(A, B, A), rev=1, finish=True
            ).status_code
            == 200
        )
        assert changes.count() == 2

    def test_the_same_finish_from_the_other_player_confirms_them_too(
        self, client, match, luca
    ):
        # Both phones held the same list and both people tapped Finish.
        _sync(client, match, _games(A, A, A), finish=True)
        resp = _sync(_client(luca), match, _games(A, A, A), finish=True)
        assert resp.status_code == 200
        match.refresh_from_db()
        assert match.is_confirmed

    def test_a_failing_confirmation_never_loses_the_result(
        self, client, match, monkeypatch
    ):
        def broken(*args, **kwargs):
            raise RuntimeError("confirmation write failed")

        monkeypatch.setattr(services, "confirm_as_participant", broken)
        resp = _sync(client, match, _games(A, A, A), finish=True)
        assert resp.status_code == 200
        match.refresh_from_db()
        assert match.winner_side == Side.ONE
        assert _confirmed(match) == set()

    def test_an_unverified_opponent_auto_confirms_and_rates_once(self, me):
        match = MatchFactory(player1=me, player2=_player(verified=False), best_of=3)
        resp = _sync(_client(me), match, _games(A, A), finish=True)
        assert resp.status_code == 200
        match.refresh_from_db()
        assert match.is_confirmed
        assert MatchConfirmation.objects.filter(match=match).count() == 2
        assert (
            RatingChange.objects.filter(match=match, rating__season=None).count() == 2
        )

    def test_best_of_one(self, me, luca):
        match = MatchFactory(player1=me, player2=luca, best_of=1)
        assert (
            _sync(_client(me), match, _games(B), finish=True).json()["finished"] is True
        )
        match.refresh_from_db()
        assert match.winner_side == Side.TWO

    def test_doubles(self, me, mailoutbox):
        others = [_player() for _ in range(3)]
        match = MatchFactory(
            team1_players=[me, others[0]],
            team2_players=others[1:],
            is_double=True,
            best_of=3,
        )
        assert (
            _sync(_client(others[2]), match, _games(A, A), finish=True).status_code
            == 200
        )
        assert len(mailoutbox) == 4

    def test_a_championship_match(self, me, luca):
        cup = ChampionshipFactory(with_entries=[[me], [luca]])
        match = MatchFactory(player1=me, player2=luca, best_of=3, championship=cup)
        assert _sync(_client(me), match, _games(A, A), finish=True).status_code == 200
        match.refresh_from_db()
        assert match.winner_side == Side.ONE
        assert (
            ChampionshipEntry.objects.get(pk=match.side1_entry_id).championship_id
            == cup.pk
        )

    def test_staff_who_do_not_play_confirm_nothing(self, match):
        staff = PlayerFactory(user=UserFactory(is_staff=True))
        resp = _sync(_client(staff), match, _games(A, A, A), finish=True)
        assert resp.json()["redirect_url"] == reverse(
            "pingpong:match_detail", args=[match.pk]
        )
        assert _confirmed(match) == set()

    def test_a_different_list_on_a_finished_match_is_told_so(self, client, match, luca):
        _sync(client, match, _games(A, A, A), finish=True)
        for games, finish in (
            (_games(A), False),
            (_games(B, B, B), True),
            (_games(A, A, A), False),
        ):
            resp = _sync(_client(luca), match, games, finish=finish)
            assert resp.status_code == 409
            assert resp.json()["error"] == "finished"
            assert resp.json()["games"] == _games(A, A, A)
            assert resp.json()["redirect_url"] == reverse(
                "pingpong:match_detail", args=[match.pk]
            )
        assert not MatchConfirmation.objects.filter(match=match, player=luca).exists()

    def test_it_leaves_no_point_level_trace(self, client, match):
        _sync(client, match, _games(A, A, A), finish=True)
        assert not PointEvent.objects.filter(match=match).exists()
        assert not MatchPointSummary.objects.filter(match=match).exists()
        resp = client.get(reverse("pingpong:match_detail", args=[match.pk]))
        assert resp.context["has_point_data"] is False
        assert "Momentum" not in resp.content.decode()


# ---------------------------------------------------------------------------
# The old game form beside it
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestOldGameForm:
    def _post(self, client, match, number=1):
        return client.post(
            reverse("pingpong:game_add", args=[match.pk]),
            {"game_number": number, "team1_score": 11, "team2_score": 5},
        )

    def test_a_taken_number_is_a_form_error(self, client, match):
        GameFactory(match=match, game_number=1, team1_score=7, team2_score=11)
        resp = self._post(client, match)
        assert resp.status_code == 200
        assert "game_number" in resp.context["form"].errors
        assert _stored(match) == [(1, 7, 11, Side.TWO)]

    def test_a_match_completed_a_moment_earlier_is_not_completed_twice(
        self, client, match, mailoutbox, monkeypatch
    ):
        """The other phone finishes between this form's first look at the
        match and its save."""
        from pingpong.forms import GameForm

        clean = GameForm.clean

        def finish_meanwhile(form):
            if not Game.all_objects.filter(match=match).exists():
                services.replace_games(
                    Match.all_objects.get(pk=match.pk), _games(A, A, A)
                )
            return clean(form)

        monkeypatch.setattr(GameForm, "clean", finish_meanwhile)
        resp = self._post(client, match, number=4)
        assert resp.status_code == 302
        assert resp.url == reverse("pingpong:match_detail", args=[match.pk])
        assert len(_stored(match)) == 3
        assert len(mailoutbox) == 2


# ---------------------------------------------------------------------------
# Tenancy
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAnotherClubsMatch:
    @pytest.fixture(autouse=True)
    def _clubs_on(self, settings):
        settings.FEATURE_FLAGS = {**settings.FEATURE_FLAGS, "clubs": True}

    @pytest.mark.parametrize("is_staff", [False, True])
    def test_is_404_for_get_and_post_staff_included(self, match, is_staff):
        home, away = ClubFactory(), ClubFactory()
        Match.all_objects.filter(pk=match.pk).update(club=away)
        user = UserFactory(is_staff=is_staff)
        PlayerFactory(user=user, club=home)
        ClubMembershipFactory(club=home, user=user)
        client = Client()
        client.force_login(user)
        for name in ("match_games", "match_games_sync"):
            assert (
                client.get(reverse(f"pingpong:{name}", args=[match.pk])).status_code
                == 404
            )
        assert _sync(client, match, _games(A)).status_code == 404
        assert _stored(match) == []


# ---------------------------------------------------------------------------
# Ways in
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestWaysIn:
    def test_play_leads_with_it_and_keeps_live_scoring(self, client):
        body = client.get(reverse("pingpong:play")).content.decode()
        add = reverse("pingpong:match_add")
        assert f'href="{add}?mode=games"' in body
        assert f'href="{add}?live=1"' in body
        assert body.index("Record a match") < body.index("Score a game live")

    def test_the_form_needs_only_an_opponent(self, client, luca):
        """Posts back exactly what the browser would after choosing one."""
        url = reverse("pingpong:match_add") + "?mode=games"
        form = client.get(url).context["form"]
        data = {
            name: ""
            if form[name].value() is None
            else form[name].subwidgets[0].data["value"]
            if name == "date_played"
            else form[name].value()
            for name in form.fields
            if name != "player1"
        }
        assert data["date_played"], "the date must be filled in"
        resp = client.post(url, {**data, "player2": luca.pk, "start_games": "1"})
        assert resp.status_code == 302, resp.context and resp.context["form"].errors
        match = Match.all_objects.latest("pk")
        assert resp.url == reverse("pingpong:match_games", args=[match.pk])
        assert match.is_live is False and match.scorekeeper is None
        assert abs(timezone.now() - match.date_played) < datetime.timedelta(minutes=2)

    def test_no_flash_is_left_for_a_later_page(self, client, luca):
        # The recorder is full-bleed and renders no messages.
        client.post(
            reverse("pingpong:match_add"),
            {
                "player2": luca.pk,
                "is_double": "False",
                "date_played": "2026-05-17T12:00",
                "match_type": "casual",
                "best_of": 5,
                "start_games": "1",
            },
        )
        assert list(client.get(reverse("pingpong:dashboard")).context["messages"]) == []

    def test_only_mode_games_prefills_the_date(self, client):
        form = client.get(reverse("pingpong:match_add")).context["form"]
        assert "date_played" not in form.initial

    def test_the_button_is_always_there_on_create_and_never_on_edit(
        self, client, match
    ):
        for query in ("", "?mode=games", "?live=1"):
            body = client.get(reverse("pingpong:match_add") + query).content.decode()
            assert 'name="start_games"' in body and 'name="start_live"' in body
        edit = client.get(
            reverse("pingpong:match_edit", args=[match.pk])
        ).content.decode()
        assert 'name="start_games"' not in edit

    @pytest.mark.parametrize(
        # The way chosen on Play is both the first and the red one (KAN-178).
        "query, first",
        [("?mode=games", "games"), ("?live=1", "live"), ("", "create")],
    )
    def test_every_way_to_save_is_explained(self, client, query, first):
        """Layout and visibility: tests/e2e/match-form-actions*.spec.js."""
        body = client.get(reverse("pingpong:match_add") + query).content.decode()
        keys = re.findall(r'aria-describedby="action-help-(\w+)"', body)
        # The first submit button is the one Enter in a field presses.
        assert keys[0] == first
        assert {"create", "games", "live"} <= set(keys)
        for key in keys:
            assert re.search(rf'<p id="action-help-{key}"[^>]*>\w', body)
        buttons = re.findall(
            r'<button type="submit" aria-describedby="action-help-(\w+)".*?</button>',
            body,
            re.S,
        )
        assert buttons == keys
        red = [
            key
            for key in keys
            if "btn-paddle"
            in body.split(f'aria-describedby="action-help-{key}"')[1].split(">")[0]
        ]
        assert red == [first]
        # Icon names reach {% icon %} through a variable, so TestIconSprite
        # cannot see them; a missing symbol renders an empty box.
        for icon in re.findall(r'<use href="#(i-[\w-]+)"', body):
            assert f'id="{icon}"' in body

    def test_match_detail_leads_with_it_until_the_match_is_over(self, client, match):
        detail = reverse("pingpong:match_detail", args=[match.pk])
        recorder = reverse("pingpong:match_games", args=[match.pk])
        by_hand = reverse("pingpong:game_add", args=[match.pk])
        for number in (1, 2):  # without games, then with one
            body = client.get(detail).content.decode()
            assert recorder in body and by_hand in body
            GameFactory(match=match, game_number=number)
        GameFactory(match=match, game_number=3)
        body = client.get(detail).content.decode()
        assert recorder not in body and by_hand not in body


@pytest.mark.django_db
class TestTodayCard:
    def _cards(self, player):
        resp = _client(player).get(reverse("pingpong:dashboard"))
        return resp.context["matches_in_progress"]

    def test_both_players_see_it_from_their_own_side(self, match, me, luca):
        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)
        for player, opponent, score in ((me, "Luca", (1, 0)), (luca, "Ubaldo", (0, 1))):
            (card,) = self._cards(player)
            assert card["opponent"] == opponent
            assert (card["my_games"], card["their_games"]) == score
            assert card["url"] == reverse("pingpong:match_games", args=[match.pk])

    def test_it_is_not_amber(self, client, match):
        body = client.get(reverse("pingpong:dashboard")).content.decode()
        card = body[body.index('data-testid="match-in-progress"') :]
        card = card[: card.index("</section>")]
        assert not re.search(r"label-live|live-dot|text-ball|bg-ball|warning", card)

    def test_absent_for_anyone_else_and_for_staff_who_do_not_play(self, match):
        assert self._cards(_player()) == []
        staff = PlayerFactory(user=UserFactory(is_staff=True))
        assert self._cards(staff) == []

    def test_absent_when_live_or_finished(self, me, luca):
        live_match(me, luca)
        assert self._cards(me) == []
        done = MatchFactory(player1=me, player2=luca, best_of=1)
        GameFactory(match=done, game_number=1)
        assert self._cards(me) == []

    @pytest.mark.parametrize("days,shown", [(-8, False), (-6, True), (1, False)])
    def test_only_recent_matches(self, match, me, days, shown):
        when = timezone.now() + datetime.timedelta(days=days)
        Match.all_objects.filter(pk=match.pk).update(date_played=when)
        assert bool(self._cards(me)) is shown

    @pytest.mark.parametrize("hours,shown", [(2, True), (13, True), (72, False)])
    def test_a_start_time_corrected_to_the_wall_clock_is_not_the_future(
        self, client, me, luca, hours, shown
    ):
        """The form shows UTC. Someone east of it corrects the hour, which
        stores a time ahead of now while they are already playing."""
        when = timezone.now() + datetime.timedelta(hours=hours)
        client.post(
            reverse("pingpong:match_add") + "?mode=games",
            {
                "player2": luca.pk,
                "is_double": "False",
                "date_played": when.strftime("%Y-%m-%dT%H:%M"),
                "match_type": "casual",
                "best_of": 3,
                "start_games": "1",
            },
        )
        assert Match.all_objects.count() == 1
        assert bool(self._cards(me)) is shown
        assert bool(self._cards(luca)) is shown

    def test_the_newest_two(self, me, luca):
        now = timezone.now()
        pks = [
            MatchFactory(
                player1=me, player2=luca, date_played=now - datetime.timedelta(hours=h)
            ).pk
            for h in (3, 1, 2)
        ]
        assert [c["pk"] for c in self._cards(me)] == [pks[1], pks[2]]


@pytest.mark.django_db
class TestUnsentNotice:
    """Rendered hidden: only match_games_notice.js knows what a phone holds."""

    @pytest.mark.parametrize("page", ["dashboard", "play"])
    def test_on_today_and_play_hidden_and_for_this_user(self, client, me, page):
        body = client.get(reverse(f"pingpong:{page}")).content.decode()
        tag = re.search(r"<section[^>]*data-games-unsent[^>]*>", body).group(0)
        assert " hidden" in tag
        assert f'data-user-id="{me.user.pk}"' in tag
        assert f'data-url="{reverse("pingpong:match_games", args=[0])}"' in tag
        assert "match_games_notice" in body

    def test_not_loaded_elsewhere(self, client):
        assert (
            "match_games_notice"
            not in client.get(reverse("pingpong:match_list")).content.decode()
        )
