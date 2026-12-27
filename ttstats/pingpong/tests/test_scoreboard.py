"""Tests for the Live Scoreboard feature (KAN-4 epic)."""
import json
import re
from pathlib import Path

import pytest
from django.urls import reverse

from pingpong import live_scoring as ls
from pingpong.models import Game, Match, PointEvent, Side
from .conftest import (
    GameFactory,
    MatchFactory,
    PlayerFactory,
    confirm_match,
)


def _make_live_match(best_of=5):
    """Create a live match with a verified scorekeeper-player set as team1."""
    p1 = PlayerFactory(with_user=True)
    p2 = PlayerFactory(with_user=True)
    for p in (p1, p2):
        p.user.profile.email_verified = True
        p.user.profile.save()
    match = MatchFactory(
        player1=p1,
        player2=p2,
        best_of=best_of,
        is_live=True,
        scorekeeper=p1,
        live_state=ls.initial_state(best_of),
    )
    return match, p1, p2


STATIC_JS = Path(__file__).resolve().parents[1] / "static" / "pingpong" / "js"
# The scoreboard's client, in load order (KAN-95). Plain static files, so the
# page carries no inline logic and runs under a CSP without 'unsafe-eval'.
SCOREBOARD_SCRIPTS = ("live_rules.js", "live_outbox.js", "live_session.js", "scoreboard.js")


def _client_js(name="scoreboard.js"):
    return (STATIC_JS / name).read_text()


# ---------------------------------------------------------------------------
# KAN-6: is_live + live_state + scorekeeper, exclude from stats
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestLiveMatchExclusion:
    """Live matches must not bleed into leaderboards, Elo, stats."""

    def test_live_match_excluded_from_default_manager(self):
        finished = MatchFactory()
        live = MatchFactory(is_live=True)

        pks = set(Match.objects.values_list("pk", flat=True))

        assert finished.pk in pks
        assert live.pk not in pks

    def test_live_match_visible_via_all_objects(self):
        live = MatchFactory(is_live=True)
        assert Match.all_objects.filter(pk=live.pk).exists()

    def test_live_objects_returns_only_live_matches(self):
        live = MatchFactory(is_live=True)
        finished = MatchFactory()

        pks = set(Match.live_objects.values_list("pk", flat=True))

        assert live.pk in pks
        assert finished.pk not in pks

    def test_live_match_games_excluded_from_default_manager(self):
        live = MatchFactory(is_live=True)
        GameFactory(match=live, game_number=1, team1_score=11, team2_score=5)

        finished = MatchFactory()
        GameFactory(match=finished, game_number=1, team1_score=11, team2_score=5)

        match_pks = set(Game.objects.values_list("match_id", flat=True))

        assert finished.pk in match_pks
        assert live.pk not in match_pks

    def test_live_match_excluded_from_leaderboard_query(self):
        """The leaderboard view computes wins by querying Match.objects.

        A live match's "in-progress" winner (even if accidentally set) must
        never count toward a player's record.
        """
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        live = MatchFactory(player1=p1, player2=p2, is_live=True)
        live.winner_side = Side.ONE
        live.save()

        assert (
            Match.objects.filter(winner_side__isnull=False).count() == 0
        ), "live match must not count as a confirmed win"

    def test_live_match_excluded_from_head_to_head(self):
        """Head-to-head queries Match.objects between two players."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        live = MatchFactory(player1=p1, player2=p2, is_live=True)

        h2h_qs = Match.objects.filter(participants__player=p1).filter(
            participants__player=p2
        )

        assert live.pk not in set(h2h_qs.values_list("pk", flat=True))

    def test_live_state_persists_arbitrary_json(self):
        match = MatchFactory(
            is_live=True,
            live_state={
                "best_of": 5,
                "team1_points": 7,
                "team2_points": 4,
                "current_server": "team1",
            },
        )
        match.refresh_from_db()

        assert match.live_state["team1_points"] == 7
        assert match.live_state["current_server"] == "team1"

    def test_scorekeeper_assignment(self):
        p1 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p1, is_live=True, scorekeeper=p1)

        match.refresh_from_db()
        assert match.scorekeeper == p1
        # Reverse query via live_objects (default manager hides is_live=True)
        assert Match.live_objects.filter(scorekeeper=p1).count() == 1

    def test_completing_live_match_makes_it_visible_and_updates_elo(self):
        """When is_live flips to False and a winning Game lands, the match
        flows through the existing confirmation+Elo pipeline."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        for p in (p1, p2):
            p.user.profile.email_verified = True
            p.user.profile.save()

        match = MatchFactory(player1=p1, player2=p2, is_live=True, best_of=3)

        # Add 2 games during live mode. GameManager filters out is_live=True
        # matches' games, so match.games.count() inside Match.save() sees 0
        # and the winner stays None until is_live flips back to False.
        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=match, game_number=2, team1_score=11, team2_score=7)

        match.refresh_from_db()
        assert match.winner_side is None
        assert Match.objects.filter(pk=match.pk).count() == 0  # hidden while live

        # Mimic the match-end handoff: flip is_live first, then save again so
        # Match.save()'s winner-detection sees the games.
        match.is_live = False
        match.live_state = None
        match.save()
        match.refresh_from_db()

        assert match.winner_side == 1
        assert Match.objects.filter(pk=match.pk).count() == 1

        confirm_match(match)
        match.refresh_from_db()
        assert match.is_confirmed is True


# ---------------------------------------------------------------------------
# KAN-8: Scoring rules (pure functions)
# ---------------------------------------------------------------------------


def _play(state, sides):
    """Apply a list of side strings, collecting completed games."""
    completed = []
    for s in sides:
        state, g = ls.apply_point(state, s)
        if g is not None:
            completed.append(g)
    return state, completed


def _started(best_of=5, initial_server="team1"):
    return ls.set_initial_server(ls.initial_state(best_of), initial_server)


class TestScoringRules:
    def test_games_to_win(self):
        assert ls.games_to_win(3) == 2
        assert ls.games_to_win(5) == 3
        assert ls.games_to_win(7) == 4

    def test_straight_11_0_wins_game(self):
        state, completed = _play(_started(), ["team1"] * 11)
        assert len(completed) == 1
        assert completed[0] == {
            "game_number": 1,
            "team1_score": 11,
            "team2_score": 0,
            "winner": "team1",
        }
        assert state["team1_games"] == 1
        assert state["team1_points"] == 0
        assert state["current_game_number"] == 2

    def test_game_must_be_won_by_two(self):
        # 11-10 is not a win
        sides = (["team1"] * 10) + (["team2"] * 10) + ["team1"]
        state, completed = _play(_started(), sides)
        assert completed == []
        assert state["team1_points"] == 11
        assert state["team2_points"] == 10

    def test_deuce_12_10(self):
        # 10-10 then team1 wins next two
        sides = (["team1"] * 10) + (["team2"] * 10) + ["team1", "team1"]
        state, completed = _play(_started(), sides)
        assert len(completed) == 1
        assert completed[0]["team1_score"] == 12
        assert completed[0]["team2_score"] == 10
        assert completed[0]["winner"] == "team1"

    def test_deuce_14_12(self):
        # 10-10, then alternate twice, then team2 wins two
        sides = (["team1"] * 10) + (["team2"] * 10)
        # 10-10 reached. Now alternate: T1 T2 T1 T2 → 12-12. Then T2 T2 → 12-14.
        sides += ["team1", "team2", "team1", "team2", "team2", "team2"]
        state, completed = _play(_started(), sides)
        assert len(completed) == 1
        assert completed[0]["team1_score"] == 12
        assert completed[0]["team2_score"] == 14
        assert completed[0]["winner"] == "team2"

    def test_match_complete_at_best_of_3_wins(self):
        state = _started(best_of=3)
        # team1 wins game 1 11-0
        state, _ = _play(state, ["team1"] * 11)
        assert not ls.is_match_complete(state)
        # team1 wins game 2 11-0 → match complete
        state, _ = _play(state, ["team1"] * 11)
        assert ls.is_match_complete(state)
        assert ls.match_winner(state) == "team1"
        # team1_games == 2 = games_to_win(3)
        assert state["team1_games"] == 2

    def test_cannot_score_after_match_complete(self):
        state = _started(best_of=3)
        state, _ = _play(state, ["team1"] * 11)
        state, _ = _play(state, ["team1"] * 11)
        with pytest.raises(ValueError):
            ls.apply_point(state, "team1")

    def test_cannot_score_before_initial_server_set(self):
        with pytest.raises(ValueError):
            ls.apply_point(ls.initial_state(5), "team1")

    def test_cannot_score_when_started_without_an_initial_server(self):
        """started=True alone is not enough: no server means no attribution."""
        state = {**ls.initial_state(5), "started": True, "initial_server": None}
        with pytest.raises(ValueError):
            ls.apply_point(state, "team1")

    def test_invalid_side_rejected(self):
        with pytest.raises(ValueError):
            ls.apply_point(_started(), "team3")  # type: ignore[arg-type]


class TestServerRotation:
    def test_initial_server_serves_first_two(self):
        state = _started(initial_server="team1")
        assert ls.current_server(state) == "team1"
        state, _ = _play(state, ["team1"])  # 1-0
        assert ls.current_server(state) == "team1"
        state, _ = _play(state, ["team2"])  # 1-1
        # 2 points played, rotation → team2 serves
        assert ls.current_server(state) == "team2"
        state, _ = _play(state, ["team1"])  # 2-1
        assert ls.current_server(state) == "team2"
        state, _ = _play(state, ["team2"])  # 2-2
        assert ls.current_server(state) == "team1"

    def test_server_alternates_between_games(self):
        # Game 1 initial server team1 → game 2 initial server team2
        state = _started(initial_server="team1")
        state, _ = _play(state, ["team1"] * 11)
        assert state["current_game_number"] == 2
        assert ls.current_server(state) == "team2"

    def test_server_rotates_every_point_at_deuce(self):
        state = _started(initial_server="team1")
        # 10-10 reached after 20 points → rotations=10, even → team1 serves
        state, _ = _play(state, (["team1"] * 10) + (["team2"] * 10))
        assert state["team1_points"] == 10 and state["team2_points"] == 10
        assert ls.current_server(state) == "team1"
        state, _ = _play(state, ["team1"])  # 11-10
        assert ls.current_server(state) == "team2"
        state, _ = _play(state, ["team2"])  # 11-11
        assert ls.current_server(state) == "team1"


class TestSideSwitchPrompt:
    def test_no_prompt_before_deciding_game(self):
        state = _started(best_of=5)
        state, _ = _play(state, ["team1"] * 5)
        assert not ls.should_prompt_side_switch(state)

    def test_prompt_once_in_deciding_game_at_5(self):
        # best_of=3, deciding game is #3 (we need 1-1 then game 3)
        state = _started(best_of=3)
        state, _ = _play(state, ["team1"] * 11)  # game 1
        state, _ = _play(state, ["team2"] * 11)  # game 2 → 1-1, game 3 starts
        assert state["current_game_number"] == 3
        assert not ls.should_prompt_side_switch(state)
        # Score up to 4-4 — still no prompt
        for _ in range(4):
            state, _ = _play(state, ["team1"])
            state, _ = _play(state, ["team2"])
        assert state["team1_points"] == 4 and state["team2_points"] == 4
        assert not ls.should_prompt_side_switch(state)
        # Hit 5 → prompt fires
        state, _ = _play(state, ["team1"])
        assert ls.should_prompt_side_switch(state)
        # After confirm, prompt stops
        state = ls.confirm_side_switch(state)
        assert not ls.should_prompt_side_switch(state)

    def test_prompt_does_not_fire_on_non_deciding_game(self):
        state = _started(best_of=5)
        # Score 5-0 in game 1 — not deciding
        state, _ = _play(state, ["team1"] * 5)
        assert not ls.should_prompt_side_switch(state)


class TestRandomFullMatch:
    def test_random_best_of_5_terminates_correctly(self):
        """Sanity: a randomised best-of-5 hits the match-end exactly when one
        side reaches 3 game wins."""
        import random
        rng = random.Random(42)
        state = _started(best_of=5)
        safety = 0
        while not ls.is_match_complete(state):
            side = rng.choice(["team1", "team2"])
            try:
                state, _ = ls.apply_point(state, side)
            except ValueError:
                break
            safety += 1
            assert safety < 1000, "match should complete in well under 1000 points"
        assert ls.is_match_complete(state)
        assert state["team1_games"] + state["team2_games"] <= 5
        assert max(state["team1_games"], state["team2_games"]) == 3


# ---------------------------------------------------------------------------
# KAN-8: HTTP endpoints (point / start / state)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestLivePointEndpoint:
    def _post(self, client, url, body=None):
        return client.post(
            url,
            data=json.dumps(body or {}),
            content_type="application/json",
        )

    def test_non_scorekeeper_gets_403(self, auth_client):
        match, p1, p2 = _make_live_match()
        # Start the match first
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)

        other_client = auth_client(p2.user)
        resp = self._post(other_client, reverse("pingpong:live_point", args=[match.pk]),
                          {"side": "team1"})
        assert resp.status_code == 403

    def test_invalid_side_rejected(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)

        client = auth_client(p1.user)
        resp = self._post(client, reverse("pingpong:live_point", args=[match.pk]),
                          {"side": "team3"})
        assert resp.status_code == 400

    def test_point_increments_state(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)

        client = auth_client(p1.user)
        resp = self._post(client, reverse("pingpong:live_point", args=[match.pk]),
                          {"side": "team1"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["state"]["team1_points"] == 1
        assert data["state"]["team2_points"] == 0
        assert data["current_server"] == "team1"  # second of two serves
        assert data["is_match_complete"] is False
        assert data["redirect_url"] is None

    def test_game_end_creates_game_row_and_advances_state(self, auth_client):
        match, p1, _ = _make_live_match(best_of=5)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)

        client = auth_client(p1.user)
        url = reverse("pingpong:live_point", args=[match.pk])
        for _ in range(11):
            resp = self._post(client, url, {"side": "team1"})
            assert resp.status_code == 200

        data = resp.json()
        assert data["state"]["team1_games"] == 1
        assert data["state"]["team1_points"] == 0
        assert data["state"]["current_game_number"] == 2
        assert data["is_match_complete"] is False
        # A Game row should now exist
        assert Game.all_objects.filter(match=match, game_number=1).count() == 1
        game = Game.all_objects.get(match=match, game_number=1)
        assert game.team1_score == 11
        assert game.team2_score == 0

    def test_match_end_flips_is_live_and_redirects(self, auth_client):
        match, p1, p2 = _make_live_match(best_of=3)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)

        client = auth_client(p1.user)
        url = reverse("pingpong:live_point", args=[match.pk])
        # team1 wins games 1 and 2 → match end
        for _ in range(22):
            resp = self._post(client, url, {"side": "team1"})
            assert resp.status_code == 200

        data = resp.json()
        assert data["is_match_complete"] is True
        # KAN-12: redirect to match_confirm handoff
        assert data["redirect_url"] == reverse(
            "pingpong:match_confirm", args=[match.pk]
        )

        match.refresh_from_db()
        assert match.is_live is False
        assert match.live_state is None
        # Winner was set via Game.save() → Match.save() pipeline
        assert match.winner_side == Side.ONE
        # 2 Game rows persisted
        assert Game.all_objects.filter(match=match).count() == 2

    def test_cannot_score_before_start(self, auth_client):
        match, p1, _ = _make_live_match()
        # live_state.started is False — no initial server picked yet
        client = auth_client(p1.user)
        resp = self._post(client, reverse("pingpong:live_point", args=[match.pk]),
                          {"side": "team1"})
        assert resp.status_code == 409

    def test_match_not_live_returns_409(self, auth_client):
        match, p1, _ = _make_live_match()
        Match.all_objects.filter(pk=match.pk).update(is_live=False)
        client = auth_client(p1.user)
        resp = self._post(client, reverse("pingpong:live_point", args=[match.pk]),
                          {"side": "team1"})
        assert resp.status_code == 409


@pytest.mark.django_db
class TestLiveStartEndpoint:
    def test_start_sets_initial_server(self, auth_client):
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        resp = client.post(
            reverse("pingpong:live_start", args=[match.pk]),
            data=json.dumps({"initial_server": "team2"}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["state"]["initial_server"] == "team2"
        assert data["state"]["started"] is True

    def test_start_rejects_invalid_server(self, auth_client):
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        resp = client.post(
            reverse("pingpong:live_start", args=[match.pk]),
            data=json.dumps({"initial_server": "neither"}),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_start_is_idempotent_with_same_server(self, auth_client):
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        url = reverse("pingpong:live_start", args=[match.pk])
        body = json.dumps({"initial_server": "team1"})
        r1 = client.post(url, data=body, content_type="application/json")
        r2 = client.post(url, data=body, content_type="application/json")
        assert r1.status_code == 200 and r2.status_code == 200

    def test_start_rejects_change_after_started(self, auth_client):
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        url = reverse("pingpong:live_start", args=[match.pk])
        r1 = client.post(url, data=json.dumps({"initial_server": "team1"}),
                         content_type="application/json")
        r2 = client.post(url, data=json.dumps({"initial_server": "team2"}),
                         content_type="application/json")
        assert r1.status_code == 200
        assert r2.status_code == 409


@pytest.mark.django_db
class TestLiveStateEndpoint:
    """Resync endpoint, called on visibilitychange by scoreboard.html.

    It was fully wired -- view, URL, context var, data-state-url attribute
    and these tests -- but had no caller until B.5e.
    """

    def test_page_exposes_the_url_to_the_client(self, auth_client):
        match, p1, _ = _make_live_match()
        resp = auth_client(p1.user).get(
            reverse("pingpong:live_scoreboard", args=[match.pk])
        )
        body = resp.content.decode()
        assert reverse("pingpong:live_state", args=[match.pk]) in body
        # The handler that consumes it must exist, or the attribute is inert
        # again -- which is exactly the state this endpoint was in.
        assert "data-state-url" in _client_js()
        assert "refresh" in _client_js("live_session.js")

    def test_returns_canonical_state(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:live_state", args=[match.pk]))
        assert resp.status_code == 200
        data = resp.json()
        assert data["state"]["initial_server"] == "team1"
        assert data["current_server"] == "team1"

    def test_completed_match_returns_redirect_url(self, auth_client):
        match, p1, _ = _make_live_match()
        Match.all_objects.filter(pk=match.pk).update(
            is_live=False, live_state=None
        )
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:live_state", args=[match.pk]))
        assert resp.status_code == 200
        assert resp.json()["redirect_url"] is not None

    def test_non_scorekeeper_rejected(self, auth_client):
        match, _, p2 = _make_live_match()
        client = auth_client(p2.user)
        resp = client.get(reverse("pingpong:live_state", args=[match.pk]))
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# KAN-7: "Score live" button on match-create form
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestScoreLiveLaunch:
    def _base_form_data(self, p1, p2, best_of=5):
        return {
            "player1": p1.pk,
            "player2": p2.pk,
            "player3": "",
            "player4": "",
            "is_double": "False",
            "date_played": "2026-05-17T12:00",
            "location": "",
            "match_type": "casual",
            "best_of": best_of,
            "notes": "",
        }

    def test_score_live_creates_live_match_and_redirects_to_scoreboard(self, auth_client):
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        client = auth_client(p1.user)

        data = self._base_form_data(p1, p2, best_of=5)
        data["start_live"] = "1"
        resp = client.post(reverse("pingpong:match_add"), data=data)

        assert resp.status_code == 302
        match = Match.all_objects.latest("pk")
        assert match.is_live is True
        assert match.scorekeeper == p1
        assert match.best_of == 5
        assert match.live_state == ls.initial_state(5)
        assert resp.url == reverse("pingpong:live_scoreboard", args=[match.pk])

    def test_regular_submit_creates_normal_match(self, auth_client):
        """No start_live flag → existing behavior preserved (backwards-compat)."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        client = auth_client(p1.user)

        data = self._base_form_data(p1, p2)
        resp = client.post(reverse("pingpong:match_add"), data=data)

        assert resp.status_code == 302
        match = Match.all_objects.latest("pk")
        assert match.is_live is False
        assert match.scorekeeper is None
        assert match.live_state is None
        assert resp.url == reverse("pingpong:match_detail", args=[match.pk])

    def test_score_live_button_visible_on_form(self, auth_client):
        p1 = PlayerFactory(with_user=True)
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:match_add"))
        assert resp.status_code == 200
        assert b'name="start_live"' in resp.content
        assert b"Score live" in resp.content

    def test_score_live_button_hidden_on_edit(self, auth_client):
        """No "Score live" on the match edit form — feature is creation-only."""
        from pingpong.tests.conftest import MatchFactory
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p1, player2=p2)
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:match_edit", args=[match.pk]))
        if resp.status_code == 200:
            assert b'name="start_live"' not in resp.content

    def test_score_live_falls_back_to_normal_for_doubles(self, auth_client):
        """Doubles is KAN-13 (future). Submitting start_live for a doubles
        match still creates the match (non-live) so the user isn't blocked."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        p3 = PlayerFactory(with_user=True)
        p4 = PlayerFactory(with_user=True)
        client = auth_client(p1.user)

        data = self._base_form_data(p1, p2)
        data["player3"] = p3.pk
        data["player4"] = p4.pk
        data["is_double"] = "True"
        data["start_live"] = "1"
        resp = client.post(reverse("pingpong:match_add"), data=data)

        assert resp.status_code == 302
        match = Match.all_objects.latest("pk")
        assert match.is_double is True
        assert match.is_live is False
        assert resp.url == reverse("pingpong:match_detail", args=[match.pk])


# ---------------------------------------------------------------------------
# KAN-27: Scoreboard page render
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestScoreboardPage:
    def test_scorekeeper_sees_scoreboard(self, auth_client):
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:live_scoreboard", args=[match.pk]))
        assert resp.status_code == 200
        assert b'id="scoreboard"' in resp.content
        assert b'id="scoreboard-bootstrap"' in resp.content
        # The heading uses a typographic apostrophe, so match the stable half.
        assert b"s serving?" in resp.content
        # tap zones present, wired by the static client
        assert resp.content.count(b'class="tap-zone') == 2
        assert "addPoint(" in _client_js()
        # wake lock acquisition in client JS
        assert "wakeLock" in _client_js()

    def test_scoreboard_opts_out_of_pull_to_refresh(self, auth_client):
        """KAN-126: a pull on the scoreboard must never reload it mid-rally.

        pull_to_refresh.js stands down for the whole page when any element
        carries data-no-pull-refresh; the scoreboard root is that element.
        """
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        body = client.get(reverse("pingpong:live_scoreboard", args=[match.pk])).content.decode()
        root = re.search(r'<div\s+id="scoreboard"[^>]*>', body)
        assert root and "data-no-pull-refresh" in root.group(0)

    def test_non_scorekeeper_gets_403(self, auth_client):
        match, _, p2 = _make_live_match()
        client = auth_client(p2.user)
        resp = client.get(reverse("pingpong:live_scoreboard", args=[match.pk]))
        assert resp.status_code == 403

    def test_completed_match_redirects_to_detail(self, auth_client):
        match, p1, _ = _make_live_match()
        Match.all_objects.filter(pk=match.pk).update(is_live=False)
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:live_scoreboard", args=[match.pk]))
        assert resp.status_code == 302
        assert resp.url == reverse("pingpong:match_detail", args=[match.pk])

    def test_bootstrap_payload_includes_state_and_urls(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:live_scoreboard", args=[match.pk]))
        assert resp.status_code == 200
        # endpoint urls passed through data-* attributes
        assert reverse("pingpong:live_point", args=[match.pk]).encode() in resp.content
        assert reverse("pingpong:live_state", args=[match.pk]).encode() in resp.content
        assert reverse("pingpong:live_undo", args=[match.pk]).encode() in resp.content

    def test_opts_out_of_page_transitions(self, auth_client):
        """KAN-125: nothing may sit between a tap and a point. The browser
        behaviour itself is asserted in tests/e2e/view-transitions.spec.js."""
        match, p1, _ = _make_live_match()
        resp = auth_client(p1.user).get(reverse("pingpong:live_scoreboard", args=[match.pk]))
        head = resp.content.decode().split("</head>")[0]
        assert "@view-transition { navigation: none; }" in head
        assert "view-transition-name: none !important" in head
        # The opt-out must come after app.css, or app.css's `auto` wins.
        assert head.index("css/app.") < head.index("@view-transition")


# ---------------------------------------------------------------------------
# KAN-9: Side-switch prompt at midpoint of deciding game
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSideSwitchEndpoint:
    def _drive_to_deciding_game_at_5(self, client, match):
        """Play out a best-of-3 to 1-1 then score to 5-0 in game 3."""
        url = reverse("pingpong:live_point", args=[match.pk])
        body_t1 = json.dumps({"side": "team1"})
        body_t2 = json.dumps({"side": "team2"})
        for _ in range(11):
            client.post(url, data=body_t1, content_type="application/json")
        for _ in range(11):
            client.post(url, data=body_t2, content_type="application/json")
        for _ in range(5):
            r = client.post(url, data=body_t1, content_type="application/json")
        return r

    def test_prompt_fires_in_deciding_game_at_5(self, auth_client):
        match, p1, _ = _make_live_match(best_of=3)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)

        last = self._drive_to_deciding_game_at_5(client, match)
        data = last.json()
        assert data["state"]["current_game_number"] == 3
        assert data["state"]["team1_points"] == 5
        assert data["should_prompt_side_switch"] is True

    def test_side_switch_endpoint_marks_confirmed(self, auth_client):
        match, p1, _ = _make_live_match(best_of=3)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        self._drive_to_deciding_game_at_5(client, match)

        resp = client.post(reverse("pingpong:live_side_switch", args=[match.pk]),
                           data="{}", content_type="application/json")
        assert resp.status_code == 200
        data = resp.json()
        assert data["state"]["side_switched"] is True
        assert data["should_prompt_side_switch"] is False

    def test_side_switch_does_not_fire_again_same_match(self, auth_client):
        match, p1, _ = _make_live_match(best_of=3)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        self._drive_to_deciding_game_at_5(client, match)

        # confirm
        client.post(reverse("pingpong:live_side_switch", args=[match.pk]),
                    data="{}", content_type="application/json")
        # score more points — prompt stays off
        url = reverse("pingpong:live_point", args=[match.pk])
        r = client.post(url, data=json.dumps({"side": "team1"}),
                        content_type="application/json")
        assert r.json()["should_prompt_side_switch"] is False
        assert r.json()["state"]["team1_points"] == 6

    def test_no_prompt_in_non_deciding_game(self, auth_client):
        match, p1, _ = _make_live_match(best_of=5)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        # 5-0 in game 1 (not the deciding game of best-of-5)
        url = reverse("pingpong:live_point", args=[match.pk])
        body = json.dumps({"side": "team1"})
        for _ in range(5):
            r = client.post(url, data=body, content_type="application/json")
        assert r.json()["should_prompt_side_switch"] is False

    def test_side_switch_persists_through_reload(self, auth_client):
        match, p1, _ = _make_live_match(best_of=3)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        self._drive_to_deciding_game_at_5(client, match)
        client.post(reverse("pingpong:live_side_switch", args=[match.pk]),
                    data="{}", content_type="application/json")
        # GET state — flag persists
        resp = client.get(reverse("pingpong:live_state", args=[match.pk]))
        assert resp.json()["state"]["side_switched"] is True


# ---------------------------------------------------------------------------
# KAN-10: Undo last point
# ---------------------------------------------------------------------------


class TestUndoPure:
    def test_undo_regular_point(self):
        state = _started(best_of=5)
        state, _ = ls.apply_point(state, "team1")
        state, _ = ls.apply_point(state, "team1")
        assert state["team1_points"] == 2

        undone, ended = ls.undo_last_point(state)
        assert ended is None
        assert undone["team1_points"] == 1
        assert undone["team2_points"] == 0
        assert len(undone["events"]) == 1

    def test_undo_at_0_0_is_noop(self):
        state = _started()
        undone, ended = ls.undo_last_point(state)
        assert ended is None
        assert undone == state

    def test_undo_point_that_ended_a_game(self):
        state = _started(best_of=5)
        # team1 wins game 1: 11-0
        state, _ = _play(state, ["team1"] * 11)
        assert state["team1_games"] == 1
        assert state["current_game_number"] == 2
        assert state["team1_points"] == 0

        undone, ended = ls.undo_last_point(state)
        assert ended is not None
        assert ended["game_number"] == 1
        assert ended["winner"] == "team1"
        # State rolled back into the in-progress game
        assert undone["team1_games"] == 0
        assert undone["team1_points"] == 10
        assert undone["team2_points"] == 0
        assert undone["current_game_number"] == 1

    def test_multiple_undos_unwind_game_boundary(self):
        state = _started(best_of=5)
        state, _ = _play(state, ["team1"] * 11)
        # Score 2 more (start of game 2)
        state, _ = ls.apply_point(state, "team2")
        state, _ = ls.apply_point(state, "team2")
        assert state["team2_points"] == 2
        assert state["current_game_number"] == 2

        # Undo 4 times — back to 9-0 in game 1
        for _ in range(4):
            state, _ = ls.undo_last_point(state)
        assert state["current_game_number"] == 1
        assert state["team1_points"] == 9
        assert state["team2_points"] == 0
        assert state["team1_games"] == 0


@pytest.mark.django_db
class TestUndoEndpoint:
    def test_undo_endpoint_reverts_last_point(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)

        client.post(reverse("pingpong:live_point", args=[match.pk]),
                    data=json.dumps({"side": "team1"}),
                    content_type="application/json")
        client.post(reverse("pingpong:live_point", args=[match.pk]),
                    data=json.dumps({"side": "team1"}),
                    content_type="application/json")

        resp = client.post(reverse("pingpong:live_undo", args=[match.pk]),
                           data="{}", content_type="application/json")
        assert resp.status_code == 200
        assert resp.json()["state"]["team1_points"] == 1

    def test_undo_at_game_boundary_deletes_game_row(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)

        point_url = reverse("pingpong:live_point", args=[match.pk])
        for _ in range(11):
            client.post(point_url, data=json.dumps({"side": "team1"}),
                        content_type="application/json")
        assert Game.all_objects.filter(match=match, game_number=1).exists()

        resp = client.post(reverse("pingpong:live_undo", args=[match.pk]),
                           data="{}", content_type="application/json")
        assert resp.status_code == 200
        # Game row deleted, in-progress restored
        assert not Game.all_objects.filter(match=match, game_number=1).exists()
        data = resp.json()
        assert data["state"]["team1_games"] == 0
        assert data["state"]["team1_points"] == 10
        assert data["state"]["current_game_number"] == 1

    def test_undo_at_match_start_is_noop(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)

        resp = client.post(reverse("pingpong:live_undo", args=[match.pk]),
                           data="{}", content_type="application/json")
        assert resp.status_code == 200
        assert resp.json()["state"]["team1_points"] == 0
        assert resp.json()["state"]["team2_points"] == 0

    def test_undo_after_match_complete_returns_409(self, auth_client):
        match, p1, _ = _make_live_match(best_of=3)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        # Drive to match end
        for _ in range(22):
            client.post(reverse("pingpong:live_point", args=[match.pk]),
                        data=json.dumps({"side": "team1"}),
                        content_type="application/json")

        resp = client.post(reverse("pingpong:live_undo", args=[match.pk]),
                           data="{}", content_type="application/json")
        assert resp.status_code == 409

    def test_undo_non_scorekeeper_rejected(self, auth_client):
        match, _, p2 = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p2.user)
        resp = client.post(reverse("pingpong:live_undo", args=[match.pk]),
                           data="{}", content_type="application/json")
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# KAN-11: Dashboard resume banner
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestDashboardResumeBanner:
    def test_banner_shows_when_user_has_live_match(self, auth_client):
        match, p1, _ = _make_live_match()
        state = ls.set_initial_server(match.live_state, "team1")
        # Play one point so live_state has a current score
        state, _ = ls.apply_point(state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)

        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:dashboard"))
        assert resp.status_code == 200
        assert b"live-resume-banner" in resp.content
        assert "You’re scoring this match".encode() in resp.content
        # opponent name appears
        opp_name = match.side2_players.first().name.encode()
        assert opp_name in resp.content

    def test_no_banner_when_no_live_matches(self, auth_client):
        p1 = PlayerFactory(with_user=True)
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:dashboard"))
        assert resp.status_code == 200
        assert b"live-resume-banner" not in resp.content

    def test_other_users_dont_see_my_live_match(self, auth_client):
        match, p1, p2 = _make_live_match()
        # p2 is NOT the scorekeeper
        client = auth_client(p2.user)
        resp = client.get(reverse("pingpong:dashboard"))
        assert resp.status_code == 200
        assert b"live-resume-banner" not in resp.content

    def test_resume_link_targets_scoreboard(self, auth_client):
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        resp = client.get(reverse("pingpong:dashboard"))
        scoreboard_url = reverse(
            "pingpong:live_scoreboard", args=[match.pk]
        ).encode()
        assert scoreboard_url in resp.content


# ---------------------------------------------------------------------------
# KAN-12: Hand-off to match_confirm with DB-shape parity
# ---------------------------------------------------------------------------


def _score_via_scoreboard(client, match, scripted_winners):
    """Drive a live match to completion by POSTing each individual point.

    scripted_winners: list of "team1"/"team2" — one per game — sets up
    11-0 wins for that side in each game.
    """
    point_url = reverse("pingpong:live_point", args=[match.pk])
    for winner_side in scripted_winners:
        for _ in range(11):
            r = client.post(point_url, data=json.dumps({"side": winner_side}),
                            content_type="application/json")
            assert r.status_code == 200
    return r


@pytest.mark.django_db
class TestMatchConfirmHandoff:
    def test_redirect_to_match_confirm_at_match_end(self, auth_client):
        match, p1, _ = _make_live_match(best_of=3)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)
        last = _score_via_scoreboard(client, match, ["team1", "team1"])
        assert last.json()["redirect_url"] == reverse(
            "pingpong:match_confirm", args=[match.pk]
        )

    def test_signals_fire_and_email_sent_on_completion(self, auth_client, mailoutbox):
        match, p1, p2 = _make_live_match(best_of=3)
        # Both players verified so the email path is taken (not auto-confirm)
        state = ls.set_initial_server(match.live_state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        client = auth_client(p1.user)

        _score_via_scoreboard(client, match, ["team1", "team1"])

        match.refresh_from_db()
        assert match.winner_side == Side.ONE
        # One confirmation email goes to the other verified player (p2)
        recipients = [addr for m in mailoutbox for addr in m.to]
        assert p2.user.email in recipients

    def test_db_shape_parity_with_manual_path(self, auth_client):
        """A live-scored match should land in the same DB state as a match
        created via MatchCreateView + GameCreateView (modulo timestamps,
        live_state, and the scorekeeper field which is intrinsic to live)."""
        # Build the live match with UNVERIFIED players so the comparison to
        # the manual MatchFactory path (also unverified) is apples-to-apples.
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        match_live = MatchFactory(
            player1=p1, player2=p2, best_of=5,
            is_live=True, scorekeeper=p1,
            live_state=ls.initial_state(5),
        )
        state = ls.set_initial_server(match_live.live_state, "team1")
        Match.all_objects.filter(pk=match_live.pk).update(live_state=state)
        client = auth_client(p1.user)
        point_url = reverse("pingpong:live_point", args=[match_live.pk])

        # game 1: 11-5
        for _ in range(5):
            client.post(point_url, data=json.dumps({"side": "team2"}),
                        content_type="application/json")
        for _ in range(11):
            client.post(point_url, data=json.dumps({"side": "team1"}),
                        content_type="application/json")
        # game 2: 11-7
        for _ in range(7):
            client.post(point_url, data=json.dumps({"side": "team2"}),
                        content_type="application/json")
        for _ in range(11):
            client.post(point_url, data=json.dumps({"side": "team1"}),
                        content_type="application/json")
        # game 3: 11-9 (match-ending)
        for _ in range(9):
            client.post(point_url, data=json.dumps({"side": "team2"}),
                        content_type="application/json")
        for _ in range(11):
            r = client.post(point_url, data=json.dumps({"side": "team1"}),
                            content_type="application/json")
        assert r.json()["is_match_complete"]

        match_live.refresh_from_db()

        # Manually-created match with identical structure
        p3 = PlayerFactory(with_user=True)
        p4 = PlayerFactory(with_user=True)
        match_manual = MatchFactory(player1=p3, player2=p4, best_of=5)
        GameFactory(match=match_manual, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=match_manual, game_number=2, team1_score=11, team2_score=7)
        GameFactory(match=match_manual, game_number=3, team1_score=11, team2_score=9)
        match_manual.refresh_from_db()

        # Parity on match-level fields (excluding ts, live_state, FKs, scorekeeper)
        assert match_live.is_live is False
        assert match_live.live_state is None
        assert match_live.is_confirmed == match_manual.is_confirmed
        assert match_live.team1_score_cache == match_manual.team1_score_cache  # 3
        assert match_live.team2_score_cache == match_manual.team2_score_cache  # 0
        assert match_live.winner_side == Side.ONE
        assert match_manual.winner_side == Side.ONE
        assert match_live.best_of == match_manual.best_of

        # Parity on game-level fields
        live_games = list(
            Game.all_objects.filter(match=match_live)
            .order_by("game_number")
            .values("game_number", "team1_score", "team2_score")
        )
        manual_games = list(
            Game.all_objects.filter(match=match_manual)
            .order_by("game_number")
            .values("game_number", "team1_score", "team2_score")
        )
        assert live_games == manual_games

    def test_full_flow_from_score_live_button_to_confirm(self, auth_client, mailoutbox):
        """Integration test: form → live match → score → match_confirm
        redirect → confirmations created → email sent.
        """
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        for p in (p1, p2):
            p.user.profile.email_verified = True
            p.user.profile.save()
        client = auth_client(p1.user)

        # 1. Submit match form with "Score live"
        resp = client.post(reverse("pingpong:match_add"), data={
            "player1": p1.pk,
            "player2": p2.pk,
            "player3": "",
            "player4": "",
            "is_double": "False",
            "date_played": "2026-05-17T12:00",
            "location": "",
            "match_type": "casual",
            "best_of": 3,
            "notes": "",
            "start_live": "1",
        })
        assert resp.status_code == 302
        match = Match.all_objects.latest("pk")
        assert resp.url == reverse("pingpong:live_scoreboard", args=[match.pk])

        # 2. Page renders
        assert client.get(resp.url).status_code == 200

        # 3. Start the match
        r = client.post(reverse("pingpong:live_start", args=[match.pk]),
                        data=json.dumps({"initial_server": "team1"}),
                        content_type="application/json")
        assert r.status_code == 200

        # 4. Score to match-end (best_of=3 → team1 wins 2 games)
        _score_via_scoreboard(client, match, ["team1", "team1"])

        # 5. Follow the redirect_url
        confirm_resp = client.get(
            reverse("pingpong:match_confirm", args=[match.pk]),
            follow=True
        )
        assert confirm_resp.status_code == 200

        # 6. Scorekeeper is now confirmed, the other got an email
        match.refresh_from_db()
        from pingpong.models import MatchConfirmation
        assert MatchConfirmation.objects.filter(match=match, player=p1).exists()
        recipients = [addr for em in mailoutbox for addr in em.to]
        assert p2.user.email in recipients


class TestFinalScoreRules:
    """is_valid_final_score / common_final_scores -- no DB, no Django."""

    @pytest.mark.parametrize(
        "t1,t2",
        [
            (11, 0),   # shutout
            (11, 9),   # closest win without deuce
            (0, 11),
            (9, 11),
            (12, 10),  # one exchange past deuce
            (10, 12),
            (15, 13),  # long deuce
        ],
    )
    def test_accepts_scores_a_real_game_could_end_on(self, t1, t2):
        assert ls.is_valid_final_score(t1, t2) is True

    @pytest.mark.parametrize(
        "t1,t2,why",
        [
            (11, 11, "a tie"),
            (5, 3, "nobody reached 11"),
            (10, 8, "nobody reached 11"),
            (11, 10, "11-10 is not a win, play continues"),
            (13, 5, "play would have stopped at 11-5"),
            (20, 2, "same, further out"),
            (-1, 11, "negative"),
        ],
    )
    def test_rejects_scores_that_cannot_happen(self, t1, t2, why):
        assert ls.is_valid_final_score(t1, t2) is False, why

    @pytest.mark.parametrize(
        "loser,winner", [(0, 11), (7, 11), (9, 11), (10, 12), (12, 14), (30, 32)]
    )
    def test_the_winners_points_follow_from_the_losers(self, loser, winner):
        assert ls.winner_points_for(loser) == winner

    def test_every_derived_score_is_a_valid_final_score(self):
        for loser in range(60):
            assert ls.is_valid_final_score(ls.winner_points_for(loser), loser)

    def test_presets_are_the_four_shortcut_scorelines(self):
        assert ls.common_final_scores() == [(11, 0), (11, 9), (0, 11), (9, 11)]

    def test_every_preset_is_itself_a_valid_final_score(self):
        """The presets are derived from the rules, so they must satisfy them."""
        for t1, t2 in ls.common_final_scores():
            assert ls.is_valid_final_score(t1, t2)

    def test_presets_track_the_rule_constants(self):
        """Derived, not typed out: the shutout and the closest win both
        follow from WIN_POINTS and MIN_LEAD."""
        presets = ls.common_final_scores()
        assert presets[0] == (ls.WIN_POINTS, 0)
        assert presets[1] == (ls.WIN_POINTS, ls.WIN_POINTS - ls.MIN_LEAD)


@pytest.mark.django_db
class TestGameFormUsesTheSharedRule:
    """GameForm held a partial third copy of the scoring rules."""

    def _form(self, t1, t2):
        from pingpong.forms import GameForm

        return GameForm({
            "game_number": 1, "team1_score": t1, "team2_score": t2,
        })

    def test_accepts_a_legal_finish(self):
        assert self._form(11, 5).is_valid()

    def test_rejects_a_tie(self):
        form = self._form(11, 11)
        assert not form.is_valid()
        assert "tie" in str(form.errors)

    def test_rejects_a_score_where_nobody_reached_eleven(self):
        """Previously accepted: the old check only looked at ties and 10-10."""
        form = self._form(5, 3)
        assert not form.is_valid()
        assert "11 points" in str(form.errors)

    def test_rejects_an_impossible_blowout(self):
        """13-5 cannot occur -- play stops the moment the lead is enough.
        Previously accepted."""
        form = self._form(13, 5)
        assert not form.is_valid()

    def test_rejects_a_one_point_lead_past_deuce(self):
        form = self._form(11, 10)
        assert not form.is_valid()
        assert "win by 2" in str(form.errors)

    def test_accepts_a_deuce_finish(self):
        assert self._form(12, 10).is_valid()


# ---------------------------------------------------------------------------
# Scoreboard responsiveness (apple-design §1 "Response", §13 haptics)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestScoreboardResponsiveness:
    """Markup/handler contracts that would fail silently if broken.

    None of this is testable through the Python layer -- the behaviour lives
    in the static client (tests/js for its logic, tests/e2e for the page) --
    but each assertion pins a coupling that has a
    real failure mode, so a refactor that drops one gets caught here rather
    than on a phone at the table.
    """

    def _page(self, auth_client):
        match, p1, _ = _make_live_match()
        resp = auth_client(p1.user).get(
            reverse("pingpong:live_scoreboard", args=[match.pk])
        )
        assert resp.status_code == 200
        return resp.content.decode()

    def test_client_scripts_load_in_order_after_their_data(self, auth_client):
        """Rules mirror, outbox, session, page -- each needs the one before."""
        body = self._page(auth_client)
        positions = [body.index(f"pingpong/js/{name.split('.')[0]}") for name in SCOREBOARD_SCRIPTS]
        assert positions == sorted(positions)
        for data_id in ("scoreboard-bootstrap", "scoreboard-config", "live-rules-config"):
            assert body.index(f'id="{data_id}"') < positions[0]

    def test_no_inline_logic_and_no_alpine(self, auth_client):
        """Alpine needs 'unsafe-eval'; the e2e PROD_CSP withholds it, so an
        Alpine scoreboard could never be verified the way it ships."""
        body = self._page(auth_client)
        board = body[body.index('id="scoreboard"'):]
        assert "x-data" not in board
        assert "@click" not in board
        assert "function scoreboardApp" not in body

    def test_the_old_optimistic_model_is_gone(self, auth_client):
        """Two state models on one screen is how bugs hide (KAN-80)."""
        body = self._page(auth_client) + _client_js()
        for name in ("optimistic", "enqueue(", "postJSON", "pending -= 1"):
            assert name not in body

    def test_tap_zones_are_never_disabled(self, auth_client):
        """A disabled tap zone drops points; sync state must never do that."""
        body = self._page(auth_client)
        zones = body.count('class="tap-zone')
        assert zones == 2, f"expected two tap zones, found {zones}"
        for fragment in body.split("<button")[1:]:
            tag = fragment.split(">")[0]
            if "tap-zone" in tag:
                assert "disabled" not in tag
        assert ".disabled" not in _client_js()

    def test_press_and_haptic_feedback_are_wired(self, auth_client):
        self._page(auth_client)
        js = _client_js()
        assert "bumpScore" in js       # visual confirmation of the tap
        assert "navigator.vibrate" in js

    def test_errors_do_not_use_a_blocking_dialog(self, auth_client):
        """alert() freezes the page mid-match and reads as a browser failure."""
        body = self._page(auth_client)
        for source in [body] + [_client_js(name) for name in SCOREBOARD_SCRIPTS]:
            assert "alert(" not in source
            assert "confirm(" not in source
        assert "showError" in _client_js()

    def test_ops_go_through_the_outbox(self, auth_client):
        """Every tap is an op in the outbox, flushed to live_sync in order."""
        self._page(auth_client)
        js = _client_js()
        assert "session.dispatch(" in js
        assert "fetch(" not in js.replace("window.fetch.bind", "")

    def test_every_overlay_starts_hidden(self, auth_client):
        """Fail closed: with scripting off nothing may render open."""
        body = self._page(auth_client)
        for marker in (
            "data-sb-picker", "data-sb-board", "data-sb-chrome", "data-sb-toast",
            "data-sb-switch", "data-sb-finish", "data-sb-follow", "data-sb-reauth",
            "data-sync-indicator", "data-sync-sheet", "data-leave-sheet",
        ):
            tag = re.search(rf"<[a-z]+[^>]*\s{marker}[\s>][^>]*>", body)
            assert tag, marker
            assert " hidden" in tag.group(0), marker
        assert "#scoreboard [hidden] { display: none !important; }" in body

    def test_config_scopes_the_outbox_by_user(self, auth_client):
        match, p1, _ = _make_live_match()
        body = auth_client(p1.user).get(
            reverse("pingpong:live_scoreboard", args=[match.pk])
        ).content.decode()
        raw = re.search(r'<script id="scoreboard-config" type="application/json">(.*?)</script>', body)
        config = json.loads(raw.group(1))
        assert config["match_pk"] == match.pk
        assert config["user_id"] == p1.user.pk
        assert config["best_of"] == match.best_of
        assert config["login_url"].startswith("/accounts/login/?next=")
        assert str(match.pk) in config["login_url"]


# ---------------------------------------------------------------------------
# KAN-27 (S2.1): persisted point events
# ---------------------------------------------------------------------------


def _point(client, match, side):
    """Score one point through the real endpoint."""
    return client.post(
        reverse("pingpong:live_point", args=[match.pk]),
        data=json.dumps({"side": side}),
        content_type="application/json",
    )


def _undo(client, match):
    return client.post(
        reverse("pingpong:live_undo", args=[match.pk]),
        data="{}",
        content_type="application/json",
    )


def _started_live_match(auth_client, best_of=5, initial_server="team1"):
    """A live match already started, plus a client logged in as its scorekeeper."""
    match, p1, p2 = _make_live_match(best_of=best_of)
    state = ls.set_initial_server(match.live_state, initial_server)
    Match.all_objects.filter(pk=match.pk).update(live_state=state)
    return match, auth_client(p1.user), p1, p2


@pytest.mark.django_db
class TestPointEventWritePath:
    """One row per point, with the server as live_scoring saw it."""

    def test_one_row_per_point_with_scoring_side_and_score(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)

        _point(client, match, "team1")
        _point(client, match, "team2")

        events = list(PointEvent.objects.filter(match=match))
        assert len(events) == 2

        first, second = events
        assert first.sequence == 1
        assert first.scoring_side == Side.ONE
        assert (first.team1_score, first.team2_score) == (1, 0)
        assert first.game_number == 1

        assert second.sequence == 2
        assert second.scoring_side == Side.TWO
        assert (second.team1_score, second.team2_score) == (1, 1)

    def test_serving_side_is_who_served_the_point_not_who_serves_next(self, auth_client):
        """The single easiest bug here: reading current_server() after the point."""
        match, client, _, _ = _started_live_match(auth_client, initial_server="team1")

        # team1 serves points 1 and 2; team2 serves points 3 and 4.
        for _ in range(4):
            _point(client, match, "team1")

        serving = list(
            PointEvent.objects.filter(match=match).values_list("serving_side", flat=True)
        )
        assert serving == [Side.ONE, Side.ONE, Side.TWO, Side.TWO]

    def test_side_two_starting_is_recorded_as_serving_first(self, auth_client):
        """initial_server is honoured, not assumed to be side 1 (KAN-36)."""
        match, client, _, _ = _started_live_match(auth_client, initial_server="team2")

        for _ in range(4):
            _point(client, match, "team1")

        serving = list(
            PointEvent.objects.filter(match=match).values_list("serving_side", flat=True)
        )
        assert serving == [Side.TWO, Side.TWO, Side.ONE, Side.ONE]

    @pytest.mark.parametrize("initial_server", ["team1", "team2"])
    def test_server_attribution_matches_live_scoring_across_the_20_point_rotation(
        self, auth_client, initial_server
    ):
        """Two serves each until 20 points total, then one per point."""
        match, client, _, _ = _started_live_match(
            auth_client, initial_server=initial_server
        )

        # Drive a long deuce game: alternate to 10-10, then push past it.
        script = ["team1", "team2"] * 12  # reaches 12-12 without ending the game
        oracle = ls.set_initial_server(ls.initial_state(5), initial_server)
        expected = []
        for side in script:
            expected.append(ls.current_server(oracle))
            oracle, _ = ls.apply_point(oracle, side)
            _point(client, match, side)

        stored = [
            Side.to_live(e.serving_side)
            for e in PointEvent.objects.filter(match=match)
        ]
        assert stored == expected
        # The rotation boundary really was crossed: every point landed, and
        # the game is at 12-12, past the 10-10 change of regime.
        last = PointEvent.objects.filter(match=match).last()
        assert (last.team1_score, last.team2_score) == (12, 12)

    def test_sequence_is_contiguous_with_no_gaps_or_duplicates(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)

        for side in ["team1", "team2", "team1", "team1", "team2"]:
            _point(client, match, side)

        sequences = list(
            PointEvent.objects.filter(match=match).values_list("sequence", flat=True)
        )
        assert sequences == [1, 2, 3, 4, 5]

    def test_cap_on_live_state_events_does_not_apply_to_persisted_rows(self, auth_client):
        """live_state["events"] is capped; the persisted log is the real history."""
        match, client, _, _ = _started_live_match(auth_client, best_of=5)

        played = 0
        # Two long deuce games, 32 points each. Well past MAX_EVENTS (50),
        # and the match is still live at 2-0 in a best-of-5.
        one_deuce_game = (["team1", "team2"] * 15) + ["team1"] * 2  # 17-15
        script = one_deuce_game * 2
        for side in script:
            resp = _point(client, match, side)
            assert resp.status_code == 200
            played += 1

        assert played > ls.MAX_EVENTS
        assert PointEvent.objects.filter(match=match).count() == played

    def test_point_on_a_match_with_no_initial_server_is_rejected_unrecorded(
        self, auth_client
    ):
        """No server chosen means no point and no row -- never a null server.

        Recording it with ``serving_side=None`` would put a row in the log that
        every serve statistic has to special-case, for a point the scoreboard
        itself refuses to count (KAN-36).
        """
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        state_before = Match.all_objects.get(pk=match.pk).live_state

        resp = _point(client, match, "team1")

        assert resp.status_code == 409
        assert "not started" in resp.json()["error"]
        assert PointEvent.objects.filter(match=match).count() == 0
        assert Match.all_objects.get(pk=match.pk).live_state == state_before

    def test_point_on_a_started_match_with_no_initial_server_is_rejected_unrecorded(
        self, auth_client
    ):
        """A state claiming to be started but naming no server (KAN-36).

        set_initial_server() always sets both, so only a hand-edited or
        corrupted live_state gets here -- which is exactly the state that would
        otherwise write a row with a null server.
        """
        match, p1, _ = _make_live_match()
        client = auth_client(p1.user)
        corrupted = {**ls.initial_state(5), "started": True, "initial_server": None}
        Match.all_objects.filter(pk=match.pk).update(live_state=corrupted)

        resp = _point(client, match, "team1")

        assert resp.status_code == 409
        assert "initial_server" in resp.json()["error"]
        assert PointEvent.objects.filter(match=match).count() == 0
        assert Match.all_objects.get(pk=match.pk).live_state == corrupted

    def test_match_not_scored_live_has_no_point_events(self, auth_client):
        match = MatchFactory()
        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)

        assert PointEvent.objects.filter(match=match).count() == 0

    def test_point_still_counts_when_the_event_write_fails(self, auth_client, monkeypatch):
        """Recording history must never block scoring a match."""
        match, client, _, _ = _started_live_match(auth_client)

        def boom(*args, **kwargs):
            raise RuntimeError("no room at the inn")

        monkeypatch.setattr(PointEvent.objects, "create", boom)

        resp = _point(client, match, "team1")

        assert resp.status_code == 200
        assert resp.json()["state"]["team1_points"] == 1
        match.refresh_from_db()
        assert match.live_state["team1_points"] == 1
        assert PointEvent.objects.filter(match=match).count() == 0

    def test_game_ending_point_records_the_final_score_not_the_reset(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)

        for _ in range(11):
            _point(client, match, "team1")

        last = PointEvent.objects.filter(match=match).last()
        assert last.game_number == 1
        assert (last.team1_score, last.team2_score) == (11, 0)
        # And the next game's points carry the new game number.
        _point(client, match, "team2")
        nxt = PointEvent.objects.filter(match=match).last()
        assert nxt.game_number == 2
        assert (nxt.team1_score, nxt.team2_score) == (0, 1)

    def test_events_replay_to_the_final_games_and_match_winner(self, auth_client):
        """The core guarantee: the log reproduces the match it recorded."""
        match, client, _, _ = _started_live_match(auth_client, best_of=3)

        script = (["team1"] * 11) + (["team2"] * 11) + (["team1"] * 11)
        for side in script:
            _point(client, match, side)

        match.refresh_from_db()
        assert match.is_live is False
        assert match.winner_side == Side.ONE

        # Replay: the last event of each game carries that game's final score.
        events = list(PointEvent.objects.filter(match=match))
        finals = {}
        for e in events:
            finals[e.game_number] = (e.team1_score, e.team2_score)

        games = {
            g.game_number: (g.team1_score, g.team2_score)
            for g in Game.all_objects.filter(match=match)
        }
        assert finals == games

        replayed_games_won = sum(
            1 for t1, t2 in finals.values() if t1 > t2
        )
        assert replayed_games_won == 2


# ---------------------------------------------------------------------------
# KAN-28 (S2.2): the point log unwinds with undo
# ---------------------------------------------------------------------------


def _log(match):
    """The persisted point log as comparable tuples."""
    return [
        (e.sequence, e.game_number, e.scoring_side, e.serving_side,
         e.team1_score, e.team2_score)
        for e in PointEvent.objects.filter(match=match)
    ]


@pytest.mark.django_db
class TestPointLogSurvivesUndo:
    def test_score_then_undo_is_identical_to_never_scored(self, auth_client):
        match_a, client_a, _, _ = _started_live_match(auth_client)
        for side in ["team1", "team2", "team1"]:
            _point(client_a, match_a, side)
        # One extra point, then take it back.
        _point(client_a, match_a, "team2")
        _undo(client_a, match_a)

        match_b, client_b, _, _ = _started_live_match(auth_client)
        for side in ["team1", "team2", "team1"]:
            _point(client_b, match_b, side)

        assert _log(match_a) == _log(match_b)

    def test_undo_at_game_boundary_removes_both_rows(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)

        for _ in range(11):
            _point(client, match, "team1")
        assert Game.all_objects.filter(match=match, game_number=1).exists()
        assert PointEvent.objects.filter(match=match).count() == 11

        _undo(client, match)

        assert not Game.all_objects.filter(match=match, game_number=1).exists()
        sequences = list(
            PointEvent.objects.filter(match=match).values_list("sequence", flat=True)
        )
        assert sequences == list(range(1, 11))  # gapless

    def test_repeated_undos_unwind_one_point_at_a_time_in_reverse(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)
        for side in ["team1", "team2", "team1", "team2"]:
            _point(client, match, side)

        for expected_remaining in (3, 2, 1, 0):
            _undo(client, match)
            events = list(PointEvent.objects.filter(match=match))
            assert len(events) == expected_remaining
            assert [e.sequence for e in events] == list(
                range(1, expected_remaining + 1)
            )

    def test_undo_with_an_empty_log_is_a_noop(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)

        resp = _undo(client, match)

        assert resp.status_code == 200
        assert PointEvent.objects.filter(match=match).count() == 0

    def test_undo_beyond_the_live_state_cap_does_not_eat_earlier_rows(self, auth_client):
        """live_state's event list is capped; the persisted log is not.

        Once the capped list is exhausted, undo_last_point() is a no-op and
        must not delete a row it did not undo.
        """
        match, client, _, _ = _started_live_match(auth_client, best_of=5)
        script = (["team1", "team2"] * 15) + ["team1"] * 2  # 32-point deuce game
        for side in script:
            _point(client, match, side)

        before = PointEvent.objects.filter(match=match).count()
        assert before == len(script)

        # Exhaust the capped in-memory log, then undo once more.
        match.refresh_from_db()
        capped = len(match.live_state["events"])
        assert capped <= ls.MAX_EVENTS
        for _ in range(capped):
            _undo(client, match)
        after_draining = PointEvent.objects.filter(match=match).count()
        assert after_draining == before - capped

        _undo(client, match)
        assert PointEvent.objects.filter(match=match).count() == after_draining

    def test_undo_then_a_different_point_reuses_the_sequence_number(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)
        _point(client, match, "team1")
        _point(client, match, "team2")
        _undo(client, match)
        _point(client, match, "team1")

        events = list(PointEvent.objects.filter(match=match))
        assert [e.sequence for e in events] == [1, 2]
        assert [e.scoring_side for e in events] == [Side.ONE, Side.ONE]

    def test_undo_of_the_very_first_point_of_the_match(self, auth_client):
        match, client, _, _ = _started_live_match(auth_client)
        _point(client, match, "team2")
        _undo(client, match)

        assert PointEvent.objects.filter(match=match).count() == 0
        match.refresh_from_db()
        assert match.live_state["team2_points"] == 0
