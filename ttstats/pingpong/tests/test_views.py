import re

import pytest
from datetime import date, datetime, timedelta, time
from django.core import mail
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from pingpong import ratings
from pingpong.models import (
    Achievement,
    Game,
    Match,
    MatchParticipant,
    Player,
    PlayerAchievement,
    PlayerRating,
    RatingChange,
    ScheduledMatch,
)
from .conftest import (
    GameFactory,
    LocationFactory,
    MatchFactory,
    PlayerFactory,
    ScheduledMatchFactory,
    UserFactory,
    confirm_match,
    confirm_match_silent,
    confirm_side,
    get_match_players,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _verified_user_with_player():
    """Create a verified user with a linked player profile."""
    u = UserFactory()
    u.profile.email_verified = True
    u.profile.save()
    p = PlayerFactory(user=u)
    return u, p


def _staff_with_player():
    """Create a verified staff user with a player profile (needed for template rendering)."""
    u = UserFactory(is_staff=True)
    u.profile.email_verified = True
    u.profile.save()
    p = PlayerFactory(user=u)
    return u, p


def _login_client(user):
    c = Client()
    c.force_login(user)
    return c


# ===========================================================================
# DashboardView
# ===========================================================================

@pytest.mark.django_db
class TestDashboardView:
    def test_authenticated_access(self):
        """Today carries the blocks that can need you, not club-wide totals.

        `total_players` and `total_matches` are deliberately gone: neither is
        actionable and neither changes between two visits a minute apart, so
        the overhaul spends that space on confirmations and rivalries instead.
        """
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:dashboard"))
        assert resp.status_code == 200
        for key in ("live_matches", "pending_confirmations", "rivalries", "fixtures", "recent_matches"):
            assert key in resp.context
        assert "total_players" not in resp.context
        assert "total_matches" not in resp.context

    def test_unauthenticated_redirect(self):
        c = Client()
        resp = c.get(reverse("pingpong:dashboard"))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_template(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:dashboard"))
        assert "pingpong/dashboard.html" in [t.name for t in resp.templates]


# ===========================================================================
# PlayerListView
# ===========================================================================

@pytest.mark.django_db
class TestPlayerListView:
    def test_authenticated_access(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_list"))
        assert resp.status_code == 200

    def test_unauthenticated_redirect(self):
        resp = Client().get(reverse("pingpong:player_list"))
        assert resp.status_code == 302

    def test_pagination(self):
        u, _ = _verified_user_with_player()
        # Create 15 players total (1 from the verified user + 14 more)
        for i in range(14):
            PlayerFactory(name=f"Extra {i:02d}")
        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_list"))
        assert resp.context["is_paginated"] is True


# ===========================================================================
# PlayerDetailView
# ===========================================================================

@pytest.mark.django_db
class TestPlayerDetailView:
    def test_access(self):
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_detail", args=[p.pk]))
        assert resp.status_code == 200
        assert "total_matches" in resp.context

    def test_no_matches_case(self):
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_detail", args=[p.pk]))
        assert resp.context["total_matches"] == 0
        assert resp.context["wins"] == 0
        assert resp.context["losses"] == 0

    def test_recent_matches_are_from_the_viewed_players_perspective(self):
        """Opponent name and score order must follow the player being viewed.

        The template used to branch on `match.player1 == player`, an attribute
        the participant-based model dropped. It read as empty for every row, so
        the "vs" link named the viewed player themselves and the score printed
        backwards whenever they were on side one.
        """
        u, p = _verified_user_with_player()
        p.name = "Viewed Vic"
        p.save()
        other = PlayerFactory(with_user=True, name="Rival Rita")

        # p is on side ONE and wins 3-0.
        m = MatchFactory(player1=p, player2=other)
        for i, (a, b) in enumerate([(11, 5), (11, 9), (11, 7)], start=1):
            GameFactory(match=m, game_number=i, team1_score=a, team2_score=b)
        m.refresh_from_db()
        confirm_match(m)

        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_detail", args=[p.pk]))
        row = resp.context["matches"][0]

        assert row.opponent_player == other
        assert row.opponent_label == "Rival Rita"
        assert (row.p1_score, row.p2_score) == (3, 0)
        assert row.player_won is True

        # And from the opponent's page the same match mirrors.
        resp = c.get(reverse("pingpong:player_detail", args=[other.pk]))
        row = resp.context["matches"][0]
        assert row.opponent_player == p
        assert row.opponent_label == "Viewed Vic"
        assert (row.p1_score, row.p2_score) == (0, 3)
        assert row.player_won is False

    def test_streak_calculation(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        # 2 confirmed wins
        for i in range(2):
            m = MatchFactory(player1=p, player2=other)
            # Add games to make player1/team1 win
            GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
            GameFactory(match=m, game_number=2, team1_score=11, team2_score=9)
            GameFactory(match=m, game_number=3, team1_score=11, team2_score=7)
            m.refresh_from_db()
            # Confirm the match
            confirm_match(m)

        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_detail", args=[p.pk]))
        assert resp.context["wins"] == 2
        assert resp.context["current_streak"] == 2
        assert resp.context["streak_type"] == "win"

    @pytest.mark.parametrize("doubles", [False, True], ids=["singles", "doubles"])
    @pytest.mark.parametrize(
        "newest_first, current, kind, longest_win, longest_loss",
        [
            ("LWWW", 1, "loss", 3, 1),
            ("WWL", 2, "win", 2, 1),
            ("WLLW", 1, "win", 1, 2),
            ("WWW", 3, "win", 3, 0),
            ("LL", 2, "loss", 0, 2),
            ("W", 1, "win", 1, 0),
            ("L", 1, "loss", 0, 1),
            ("", 0, None, 0, 0),
        ],
    )
    def test_streaks_read_from_the_newest_match(
        self, doubles, newest_first, current, kind, longest_win, longest_loss
    ):
        u, p = _verified_user_with_player()
        partner, rival, other = (PlayerFactory(with_user=True) for _ in range(3))
        now = timezone.now()
        for days_ago, result in enumerate(newest_first):
            # Alternate sides: the result must follow the player, not side 1.
            mine, theirs = ([p, partner], [rival, other]) if doubles else ([p], [rival])
            on_side_one = days_ago % 2 == 0
            m = MatchFactory(
                team1_players=mine if on_side_one else theirs,
                team2_players=theirs if on_side_one else mine,
                is_double=doubles,
                date_played=now - timedelta(days=days_ago),
            )
            side_one_wins = (result == "W") == on_side_one
            for n in (1, 2, 3):
                GameFactory(
                    match=m, game_number=n,
                    team1_score=11 if side_one_wins else 5,
                    team2_score=5 if side_one_wins else 11,
                )
            confirm_match(m)

        ctx = _login_client(u).get(
            reverse("pingpong:player_detail", args=[p.pk])
        ).context

        assert ctx["total_matches"] == len(newest_first)
        assert ctx["wins"] == newest_first.count("W")
        assert ctx["current_streak"] == current
        assert (ctx["streak_type"] or None) == kind
        assert ctx["longest_win_streak"] == longest_win
        assert ctx["longest_loss_streak"] == longest_loss

    def test_rating_chart_data_in_context(self):
        """Player detail includes the rating chart when history exists."""
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=9)
        GameFactory(match=m, game_number=3, team1_score=11, team2_score=7)
        m.refresh_from_db()
        confirm_match(m)

        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_detail", args=[p.pk]))
        assert resp.status_code == 200
        assert 'rating_chart_labels' in resp.context
        data = resp.context['rating_chart_data']
        assert len(data) == 2  # Start + the one match
        assert data[0] == 1500  # First point is the starting rating
        written = RatingChange.objects.get(
            player=p, rating__season=None, rating__format="singles"
        )
        assert data[1] == round(written.glicko_new_rating)
        assert data[1] > 1500
        lower, upper = resp.context['rating_chart_lower'], resp.context['rating_chart_upper']
        assert lower[1] < data[1] < upper[1]

    def test_rating_chart_empty_for_new_player(self):
        """Player with no matches has empty rating chart data."""
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_detail", args=[p.pk]))
        assert resp.context['rating_chart_data'] == []


# ===========================================================================
# PlayerCreateView
# ===========================================================================

@pytest.mark.django_db
class TestPlayerCreateView:
    def test_get_form(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_add"))
        assert resp.status_code == 200

    def test_post_valid(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.post(reverse("pingpong:player_add"), {
            "name": "New Player",
            "nickname": "",
            "playing_style": "normal",
            "notes": "",
        })
        assert resp.status_code == 302
        assert Player.objects.filter(name="New Player").exists()

    def test_post_invalid(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.post(reverse("pingpong:player_add"), {
            "name": "",  # required
        })
        assert resp.status_code == 200  # re-renders form


# ===========================================================================
# PlayerUpdateView
# ===========================================================================

@pytest.mark.django_db
class TestPlayerUpdateView:
    def test_get_form(self):
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:player_edit", args=[p.pk]))
        assert resp.status_code == 200

    def test_post_valid(self):
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.post(reverse("pingpong:player_edit", args=[p.pk]), {
            "name": "Updated Name",
            "nickname": "",
            "playing_style": "normal",
            "notes": "",
        })
        assert resp.status_code == 302
        p.refresh_from_db()
        assert p.name == "Updated Name"

    def test_other_user_cannot_open_form(self):
        _, victim = _verified_user_with_player()
        intruder, _ = _verified_user_with_player()
        resp = _login_client(intruder).get(reverse("pingpong:player_edit", args=[victim.pk]))
        assert resp.status_code == 403

    def test_other_user_cannot_rename(self):
        _, victim = _verified_user_with_player()
        intruder, _ = _verified_user_with_player()
        resp = _login_client(intruder).post(reverse("pingpong:player_edit", args=[victim.pk]), {
            "name": "Hijacked",
            "nickname": "",
            "playing_style": "normal",
            "notes": "",
        })
        assert resp.status_code == 403
        victim.refresh_from_db()
        assert victim.name != "Hijacked"

    def test_regular_user_cannot_edit_unlinked_player(self):
        u, _ = _verified_user_with_player()
        guest = PlayerFactory()
        resp = _login_client(u).get(reverse("pingpong:player_edit", args=[guest.pk]))
        assert resp.status_code == 403

    def test_staff_can_edit_any_player(self):
        staff, _ = _staff_with_player()
        _, other = _verified_user_with_player()
        resp = _login_client(staff).get(reverse("pingpong:player_edit", args=[other.pk]))
        assert resp.status_code == 200


@pytest.mark.django_db
class TestPlayerEditLinkVisibility:
    """The Edit link is shown only to someone the edit view would let in."""

    def _edit_url(self, player):
        return reverse("pingpong:player_edit", args=[player.pk])

    def test_detail_hides_edit_for_other_player(self):
        _, victim = _verified_user_with_player()
        intruder, _ = _verified_user_with_player()
        resp = _login_client(intruder).get(reverse("pingpong:player_detail", args=[victim.pk]))
        assert self._edit_url(victim) not in resp.content.decode()

    def test_detail_shows_edit_for_own_player(self):
        u, p = _verified_user_with_player()
        resp = _login_client(u).get(reverse("pingpong:player_detail", args=[p.pk]))
        assert self._edit_url(p) in resp.content.decode()

    def test_list_shows_edit_only_for_own_player(self):
        u, p = _verified_user_with_player()
        _, other = _verified_user_with_player()
        html = _login_client(u).get(reverse("pingpong:player_list")).content.decode()
        assert self._edit_url(p) in html
        assert self._edit_url(other) not in html

    def test_list_shows_edit_for_every_player_to_staff(self):
        staff, _ = _staff_with_player()
        _, other = _verified_user_with_player()
        html = _login_client(staff).get(reverse("pingpong:player_list")).content.decode()
        assert self._edit_url(other) in html


# ===========================================================================
# MatchListView
# ===========================================================================

@pytest.mark.django_db
class TestMatchListView:
    def test_authenticated_access(self):
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_list"))
        assert resp.status_code == 200

    def test_unauthenticated_redirect(self):
        resp = Client().get(reverse("pingpong:match_list"))
        assert resp.status_code == 302


# ===========================================================================
# MatchDetailView
# ===========================================================================

@pytest.mark.django_db
class TestMatchDetailView:
    def test_access(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_detail", args=[m.pk]))
        assert resp.status_code == 200

    def test_404(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_detail", args=[99999]))
        assert resp.status_code == 404


def _award(match, player, *slugs):
    for slug in slugs:
        PlayerAchievement.objects.create(
            player=player, match=match, achievement=Achievement.objects.get(slug=slug)
        )


@pytest.mark.django_db
class TestMatchUnlocks:
    """KAN-181: what a match unlocked, on its page and on Today."""

    @pytest.fixture
    def played(self):
        """(winner, loser, their confirmed match), with its awards cleared."""
        winner, loser = _verified_user_with_player()[1], _verified_user_with_player()[1]
        match = MatchFactory(player1=winner, player2=loser, best_of=3)
        for number in (1, 2):
            GameFactory(match=match, game_number=number, team1_score=11, team2_score=5)
        confirm_match(match)
        PlayerAchievement.objects.all().delete()
        return winner, loser, match

    @staticmethod
    def _page(player, match):
        url = reverse("pingpong:match_detail", args=[match.pk])
        return _login_client(player.user).get(url)

    @staticmethod
    def _rows(response):
        """[(href, text)] of the Unlocked section's rows."""
        return [
            (href, " ".join(re.sub(r"<[^>]+>", " ", body).split()))
            for href, body in re.findall(
                r'<a href="([^"]*)"[^>]*data-unlock>(.*?)</a>', response.content.decode(), re.S
            )
        ]

    def test_both_players_see_who_unlocked_what(self, played):
        winner, loser, match = played
        _award(match, winner, "first_blood")
        _award(match, loser, "win_streak_bronze")

        def link(player):
            return reverse("pingpong:player_detail", args=[player.pk]) + "#achievements"

        for viewer in (winner, loser):
            assert self._rows(self._page(viewer, match)) == [
                (link(winner), f"{winner.name} · Win your first match First Blood Earned"),
                (link(loser),
                 f"{loser.name} · Win 3 matches in a row Win Streak Bronze Earned"),
            ]

    def test_absent_when_nothing_was_earned(self, played):
        winner, _, match = played
        assert "Unlocked" not in self._page(winner, match).content.decode()

    def test_only_the_highest_tier_of_a_group(self, played):
        winner, _, match = played
        _award(match, winner, "win_streak_bronze", "win_streak_gold", "win_streak_silver")
        rows = self._rows(self._page(winner, match))
        assert [text for _, text in rows] == [
            f"{winner.name} · Win 10 matches in a row Win Streak Gold Earned"
        ]

    def test_an_unconfirmed_match_shows_nothing(self, played):
        winner, _, match = played
        _award(match, winner, "first_blood")
        Match.all_objects.filter(pk=match.pk).update(is_confirmed=False)
        assert "Unlocked" not in self._page(winner, match).content.decode()

    def test_a_backfilled_award_without_a_match_is_on_no_page(self, played):
        winner, _, match = played
        _award(None, winner, "first_blood")
        assert "Unlocked" not in self._page(winner, match).content.decode()

    def test_someone_who_cannot_open_the_match_sees_nothing(self, played):
        winner, _, match = played
        _award(match, winner, "first_blood")
        outsider = _verified_user_with_player()[1]
        assert self._page(outsider, match).status_code == 404

    def test_a_deleted_player_leaves_the_others(self, played):
        winner, loser, match = played
        _award(match, winner, "first_blood")
        _award(match, loser, "perfect_game")
        loser.delete()
        response = self._page(winner, match)
        assert response.status_code == 200
        assert len(self._rows(response)) == 1

    def test_a_player_moved_out_of_the_match_drops_out(self, played):
        winner, loser, match = played
        _award(match, winner, "first_blood")
        _award(match, loser, "perfect_game")
        MatchParticipant.objects.filter(match=match, player=loser).delete()
        assert len(self._rows(self._page(winner, match))) == 1

    def test_one_query_whatever_the_number(self, played):
        winner, loser, match = played
        client = _login_client(winner.user)
        url = reverse("pingpong:match_detail", args=[match.pk])
        client.get(url)  # warm the caches

        def counts():
            with CaptureQueriesContext(connection) as ctx:
                client.get(url)
            sql = [q["sql"] for q in ctx.captured_queries]
            return len(sql), sum("playerachievement" in s for s in sql)

        without = counts()
        assert without[1] == 1
        _award(match, winner, "first_blood", "iron_wall", "peak_performer", "win_streak_gold")
        _award(match, loser, "perfect_game", "matches_played_bronze")
        assert counts() == without

    def test_today_names_your_own_on_the_play_again_card(self, played):
        winner, loser, match = played
        _award(match, winner, "first_blood", "win_streak_bronze")

        def today(player):
            return _login_client(player.user).get(reverse("pingpong:dashboard")).content.decode()

        assert "You unlocked First Blood and 1 more." in today(winner)
        assert "You unlocked" not in today(loser)


@pytest.mark.django_db
class TestMatchDetailWinnerDisplay:
    """The singles layout used to compare match.winner (a Team) against
    match.side1_players.first() (a Player), so the winner badge never rendered. The literal
    "WINNER" appears only in the badge blocks, once per winning side.
    """

    def _finished_singles(self, winner_side):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other, best_of=5)
        hi, lo = (11, 5) if winner_side == 1 else (5, 11)
        for n in (1, 2, 3):
            GameFactory(match=m, game_number=n, team1_score=hi, team2_score=lo)
        m.refresh_from_db()
        return u, m

    def test_badge_renders_when_side1_wins(self):
        u, m = self._finished_singles(1)
        assert m.winner_side == 1
        resp = _login_client(u).get(reverse("pingpong:match_detail", args=[m.pk]))
        assert resp.status_code == 200
        assert resp.content.decode().count("WINNER") == 1

    def test_badge_renders_when_side2_wins(self):
        u, m = self._finished_singles(2)
        assert m.winner_side == 2
        resp = _login_client(u).get(reverse("pingpong:match_detail", args=[m.pk]))
        assert resp.status_code == 200
        assert resp.content.decode().count("WINNER") == 1

    def test_no_badge_while_match_unfinished(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other, best_of=5)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        m.refresh_from_db()
        assert m.winner_side is None
        resp = _login_client(u).get(reverse("pingpong:match_detail", args=[m.pk]))
        assert resp.content.decode().count("WINNER") == 0


@pytest.mark.django_db
class TestTemplatesRenderParticipantNames:
    """Templates that still dereferenced the removed Team fields.

    Django resolves a missing attribute to the empty string instead of
    raising, so these rendered blank and the whole suite stayed green.
    Worse, `game.winner == match.team1` became `'' == ''` -- always true --
    so every game was highlighted as a side-1 win, including the ones side 2
    won. Assertions here are on the exact fragments that were empty.
    """

    def _match_with_split_games(self):
        """Side 2 wins game 1; side 1 wins games 2 and 3."""
        u = UserFactory()
        p = PlayerFactory(user=u, name="Aurelio Home")
        u.profile.email_verified = True
        u.profile.save()
        other = PlayerFactory(with_user=True, name="Bartholomew Away")
        m = MatchFactory(player1=p, player2=other, best_of=5)
        GameFactory(match=m, game_number=1, team1_score=5, team2_score=11)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=3, team1_score=11, team2_score=7)
        m.refresh_from_db()
        return u, m

    def test_each_game_names_the_side_that_actually_won_it(self):
        u, m = self._match_with_split_games()
        assert [g.winner_side for g in m.games.order_by("game_number")] == [2, 1, 1]

        body = _login_client(u).get(
            reverse("pingpong:match_detail", args=[m.pk])
        ).content.decode()

        # Game 1 went to side 2; games 2 and 3 to side 1. Before the fix every
        # per-game winner slot rendered a placeholder dash instead of a name.
        assert '<span class="font-medium">Bartholomew Away</span>' in body
        assert '<span class="font-medium">Aurelio Home</span>' in body

    def test_scheduled_match_detail_title_names_both_sides(self):
        u = UserFactory()
        p = PlayerFactory(user=u, name="Aurelio Home")
        u.profile.email_verified = True
        u.profile.save()
        other = PlayerFactory(with_user=True, name="Bartholomew Away")
        sm = ScheduledMatchFactory(player1=p, player2=other)

        body = _login_client(u).get(
            reverse("pingpong:scheduled_match_detail", args=[sm.pk])
        ).content.decode()

        # Rendered as "<title> vs  - Scheduled Match</title>" before the fix.
        assert "<title>Aurelio Home vs Bartholomew Away - Scheduled Match</title>" in body
        assert "<title> vs " not in body

    def test_scheduled_match_convert_title_names_both_sides(self):
        u = UserFactory()
        p = PlayerFactory(user=u, name="Aurelio Home")
        u.profile.email_verified = True
        u.profile.save()
        other = PlayerFactory(with_user=True, name="Bartholomew Away")
        sm = ScheduledMatchFactory(player1=p, player2=other)

        body = _login_client(u).get(
            reverse(
                "pingpong:scheduled_match_convert",
                kwargs={"scheduled_match_pk": sm.pk},
            )
        ).content.decode()

        assert (
            "<title>Record Match Results - Aurelio Home vs Bartholomew Away</title>"
            in body
        )


@pytest.mark.django_db
class TestMatchFormRepopulatesOnError:
    """The match form used to hand-write its <option> loops.

    Those loops compared `form.f.value` against a literal -- but on a bound
    form the value is the raw POST *string*, so `"7" == 7` was false and the
    user's choice vanished when validation failed. Django's own widget
    rendering gets this right; these tests pin that it stays that way.
    """

    def _post_invalid(self, **overrides):
        """Same player on both sides -- fails MatchForm.clean()."""
        staff, p = _staff_with_player()
        data = {
            "player1": p.pk,
            "player2": p.pk,  # invalid: must be different
            "date_played": "2026-02-02T14:30",
            "match_type": "tournament",
            "best_of": "7",
            "is_double": "False",
        }
        data.update(overrides)
        resp = _login_client(staff).post(reverse("pingpong:match_add"), data)
        assert resp.status_code == 200, "form should redisplay, not redirect"
        return p, resp.content.decode()

    def _selected(self, body, name):
        block = re.search(rf'<select[^>]*name="{name}".*?</select>', body, re.S)
        assert block, f"no <select name={name}> in the response"
        return re.findall(r'<option value="([^"]*)"[^>]*selected', block.group(0))

    def test_best_of_keeps_the_submitted_value(self):
        """The regression: best_of came back with nothing selected at all."""
        _, body = self._post_invalid()
        assert self._selected(body, "best_of") == ["7"]

    def test_match_type_keeps_the_submitted_value(self):
        _, body = self._post_invalid()
        assert self._selected(body, "match_type") == ["tournament"]

    def test_player_choice_keeps_the_submitted_value(self):
        """Same int-vs-string comparison, on a ModelChoiceField."""
        p, body = self._post_invalid()
        assert self._selected(body, "player1") == [str(p.pk)]

    def test_date_played_keeps_the_submitted_value(self):
        _, body = self._post_invalid()
        field = re.search(r'<input[^>]*name="date_played"[^>]*>', body)
        assert field and 'value="2026-02-02T14:30"' in field.group(0)

    def test_locked_player1_keeps_the_shared_control_styling(self):
        """The non-staff path adds `bg-muted cursor-not-allowed` to player1.

        Doing that with attrs.update({"class": ...}) replaces the attribute
        outright and drops `field-input`, leaving the locked control
        unstyled. It only became visible once the widget -- rather than a
        hand-written <select> -- started rendering.
        """
        u = UserFactory()
        p = PlayerFactory(user=u)
        u.profile.email_verified = True
        u.profile.save()
        PlayerFactory(with_user=True)

        body = _login_client(u).get(reverse("pingpong:match_add")).content.decode()
        tag = re.search(r'<select[^>]*name="player1"[^>]*>', body).group(0)

        assert "field-input" in tag
        assert "bg-muted" in tag
        assert "disabled" in tag

    def test_every_error_is_shown_not_just_the_first(self):
        """_field.html loops over field.errors; templates used to print
        .errors.0 and silently drop the rest."""
        staff, p = _staff_with_player()
        other = PlayerFactory(with_user=True)
        resp = _login_client(staff).post(
            reverse("pingpong:match_add"),
            {
                "player1": p.pk,
                "player2": other.pk,
                "date_played": "not a date",
                "match_type": "tournament",
                "best_of": "999",  # not one of BEST_OF_CHOICES
                "is_double": "False",
            },
        )
        assert resp.status_code == 200
        body = resp.content.decode()
        assert "Enter a valid date/time" in body
        assert "Select a valid choice" in body


@pytest.mark.django_db
class TestLeaderboardHtmxFragment:
    """Changing a filter swaps the results block instead of reloading.

    The three filter <select>s each had a JS listener calling form.submit().
    """

    def _seeded_client(self):
        u = UserFactory(is_staff=True)
        p = PlayerFactory(user=u, name="Aurelio Ranked")
        u.profile.email_verified = True
        u.profile.save()
        other = PlayerFactory(with_user=True, name="Bartholomew Ranked")
        m = MatchFactory(player1=p, player2=other)
        for n in (1, 2, 3):
            GameFactory(match=m, game_number=n, team1_score=11, team2_score=5)
        m.refresh_from_db()
        confirm_match_silent(m)
        return _login_client(u)

    def test_normal_request_returns_the_whole_page(self):
        resp = self._seeded_client().get(reverse("pingpong:leaderboard"))
        assert resp.status_code == 200
        assert b"<!DOCTYPE" in resp.content
        assert b'id="leaderboard-results"' in resp.content

    def test_htmx_request_returns_only_the_results_block(self):
        resp = self._seeded_client().get(
            reverse("pingpong:leaderboard"), HTTP_HX_REQUEST="true"
        )
        assert resp.status_code == 200
        assert b"<!DOCTYPE" not in resp.content
        # Must carry the swap target, or hx-swap="outerHTML" replaces the
        # block with something htmx can never target again.
        assert b'id="leaderboard-results"' in resp.content
        assert b"Aurelio Ranked" in resp.content

    def test_filters_apply_to_the_fragment(self):
        """The seeded match is singles: the doubles table rates nobody, and the
        players are listed as unrated."""
        resp = self._seeded_client().get(
            reverse("pingpong:leaderboard"),
            {"format": "doubles"},
            HTTP_HX_REQUEST="true",
        )
        assert resp.status_code == 200
        body = resp.content.decode()
        assert 'id="leaderboard-results"' in body
        assert 'data-scope="all-doubles"' in body
        assert "data-rated-row" not in body
        unrated = body[body.index("data-unrated-list"):]
        assert "Aurelio Ranked" in unrated


@pytest.mark.django_db
class TestMatchValidateView:
    """Live validation, replacing the JS copy of MatchForm.clean().

    match_form.html used to rebuild every player dropdown on each change to
    remove already-picked players, and toggle `required` on player3/player4
    by hand -- two statements of rules that only Python actually enforces.
    """

    def _post(self, data):
        staff, p = _staff_with_player()
        other = PlayerFactory(with_user=True)
        payload = {"player1": p.pk, "player2": other.pk}
        payload.update({k: (p.pk if v == "SELF" else v) for k, v in data.items()})
        resp = _login_client(staff).post(reverse("pingpong:match_validate"), payload)
        assert resp.status_code == 200
        return resp.content.decode()

    def test_reports_duplicate_players(self):
        body = self._post({"player2": "SELF", "is_double": "False"})
        assert "All players must be different!" in body

    def test_reports_incomplete_doubles(self):
        """The rule the JS expressed by toggling `required` attributes."""
        body = self._post({"is_double": "True"})
        assert "Four players are required for a doubles match!" in body

    def test_silent_on_a_valid_partial_form(self):
        body = self._post(
            {
                "is_double": "False",
                "date_played": "2026-02-02T10:00",
                "match_type": "casual",
                "best_of": "5",
            }
        )
        assert 'role="alert"' not in body

    def test_does_not_nag_about_unfilled_fields(self):
        """An empty form is not yet wrong, just unfinished.

        Filtering has to key on Django's `required` error *code*: the message
        for incomplete doubles also contains the word "required".
        """
        staff, _ = _staff_with_player()
        resp = _login_client(staff).post(reverse("pingpong:match_validate"), {})
        assert resp.status_code == 200
        assert 'role="alert"' not in resp.content.decode()

    def test_saves_nothing(self):
        before = Match.all_objects.count()
        self._post({"is_double": "False", "date_played": "2026-02-02T10:00",
                    "match_type": "casual", "best_of": "5"})
        assert Match.all_objects.count() == before

    def test_requires_login(self):
        resp = Client().post(reverse("pingpong:match_validate"), {})
        assert resp.status_code == 302


# ===========================================================================
# MatchCreateView
# ===========================================================================

@pytest.mark.django_db
class TestMatchCreateView:
    def test_staff_full_form(self):
        staff, _ = _staff_with_player()
        c = _login_client(staff)
        resp = c.get(reverse("pingpong:match_add"))
        assert resp.status_code == 200
        assert resp.context["is_staff"] is True

    def test_non_staff_player1_locked(self):
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_add"))
        assert resp.status_code == 200
        form = resp.context["form"]
        assert form.fields["player1"].disabled is True

    def test_non_staff_forced_as_player1(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        c = _login_client(u)
        resp = c.post(reverse("pingpong:match_add"), {
            "player1": p.pk,
            "player2": other.pk,
            "date_played": timezone.now().strftime("%Y-%m-%dT%H:%M"),
            "match_type": "casual",
            "best_of": 5,
            "notes": "",
        })
        assert resp.status_code == 302
        # Check that a match exists where player p is in team1
        match = (
            Match.objects.filter(participants__player=p)
            .filter(participants__player=other)
            .first()
        )
        assert match is not None

    def test_same_player_rejection(self):
        staff, _ = _staff_with_player()
        p = PlayerFactory()
        c = _login_client(staff)
        resp = c.post(reverse("pingpong:match_add"), {
            "player1": p.pk,
            "player2": p.pk,
            "date_played": timezone.now().strftime("%Y-%m-%dT%H:%M"),
            "match_type": "casual",
            "best_of": 5,
            "notes": "",
        })
        assert resp.status_code == 200  # re-renders form with error

    def test_a_missing_opponent_marks_that_picker_in_error(self):
        # `field-error` is what turns the picker's border red; its rules are
        # in match_form.html and app.css.
        u, _ = _verified_user_with_player()
        resp = _login_client(u).post(reverse("pingpong:match_add"), {
            "date_played": timezone.now().strftime("%Y-%m-%dT%H:%M"),
            "match_type": "casual",
            "best_of": 5,
        })
        body = resp.content.decode()
        assert re.search(r'field-error[^"]*">\s*<label[^>]*for="id_player2"', body)
        assert not re.search(r'field-error[^"]*">\s*<label[^>]*for="id_player1"', body)


# ===========================================================================
# MatchUpdateView
# ===========================================================================

@pytest.mark.django_db
class TestMatchUpdateView:
    def test_incomplete_match_uses_match_form(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_edit", args=[m.pk]))
        assert resp.status_code == 200
        assert resp.context.get("is_complete") is False

    def test_completed_match_uses_edit_form(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other, best_of=3)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=9)
        m.refresh_from_db()
        assert m.winner_side is not None

        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_edit", args=[m.pk]))
        assert resp.status_code == 200
        assert resp.context.get("is_complete") is True

    def test_completed_match_shows_player_names_and_winner(self):
        """The read-only summary must name both sides and the winner.

        It used to read `object.player1` / `object.player2` / `object.winner`,
        which the participant-based model no longer has -- so the page rendered
        a bare " vs " and an empty Winner line, silently.
        """
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True, name="Rival Rita")
        m = MatchFactory(player1=p, player2=other, best_of=3)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=9)
        m.refresh_from_db()

        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_edit", args=[m.pk]))
        html = resp.content.decode()

        assert resp.context["is_complete"] is True
        assert f"{p.name} vs Rival Rita" in html
        assert m.winner_label == p.name
        # The winner line renders the name, not an empty trophy.
        assert "vs  </p>" not in html
        assert html.count(p.name) >= 2

    def test_completed_doubles_shows_both_side_labels(self):
        u, p = _verified_user_with_player()
        mate = PlayerFactory(with_user=True, name="Partner Pia")
        o1 = PlayerFactory(with_user=True, name="Foe Fay")
        o2 = PlayerFactory(with_user=True, name="Foe Fred")
        m = MatchFactory(
            team1_players=[p, mate], team2_players=[o1, o2],
            is_double=True, best_of=3,
        )
        GameFactory(match=m, game_number=1, team1_score=5, team2_score=11)
        GameFactory(match=m, game_number=2, team1_score=9, team2_score=11)
        m.refresh_from_db()

        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_edit", args=[m.pk]))
        html = resp.content.decode()

        assert m.side1_label in html
        assert m.side2_label in html
        assert m.winner_label == m.side2_label
        assert m.winner_label

    def test_non_participant_cannot_edit(self):
        """A user who isn't in either team must not be able to edit the match."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p1, player2=p2)

        outsider, _ = _verified_user_with_player()
        c = _login_client(outsider)
        resp = c.get(reverse("pingpong:match_edit", args=[m.pk]))
        # Manager filtering hides the match from the outsider entirely.
        assert resp.status_code == 404

        resp = c.post(
            reverse("pingpong:match_edit", args=[m.pk]),
            {"date_played": "2026-01-01T12:00", "best_of": 3, "notes": "tampered"},
        )
        assert resp.status_code == 404
        m.refresh_from_db()
        assert "tampered" not in (m.notes or "")

    def test_championship_spectator_cannot_edit_other_match(self):
        """Championship participants must not be able to edit matches between *other* players in the same championship."""
        from .conftest import ChampionshipFactory

        spectator, sp_player = _verified_user_with_player()
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        sp_team = [sp_player]
        t1 = [p1]
        t2 = [p2]

        champ = ChampionshipFactory(with_participants=[sp_team, t1, t2])
        m = MatchFactory(player1=p1, player2=p2)
        m.championship = champ
        m.save()

        c = _login_client(spectator)
        resp = c.get(reverse("pingpong:match_edit", args=[m.pk]))
        # Manager grants visibility (championship participant), but ownership
        # check on the view should reject the edit.
        assert resp.status_code == 403


# ===========================================================================
# GameCreateView
# ===========================================================================

@pytest.mark.django_db
class TestGameCreateView:
    def test_completed_match_redirect(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other, best_of=3)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=9)
        m.refresh_from_db()

        c = _login_client(u)
        resp = c.get(reverse("pingpong:game_add", args=[m.pk]))
        assert resp.status_code == 302

    def test_auto_game_number(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        c = _login_client(u)
        resp = c.get(reverse("pingpong:game_add", args=[m.pk]))
        assert resp.context["next_game_number"] == 1

    def test_add_game(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        c = _login_client(u)
        resp = c.post(reverse("pingpong:game_add", args=[m.pk]), {
            "game_number": 1,
            "team1_score": 11,
            "team2_score": 5,
        })
        assert resp.status_code == 302
        assert m.games.count() == 1

    def test_add_another_redirect(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        c = _login_client(u)
        resp = c.post(reverse("pingpong:game_add", args=[m.pk]), {
            "game_number": 1,
            "team1_score": 11,
            "team2_score": 5,
            "add_another": "true",
        })
        assert resp.status_code == 302
        assert f"/matches/{m.pk}/add-game/" in resp.url

    def test_match_completion_flow(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other, best_of=3)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        c = _login_client(u)
        # This second game should complete the match
        resp = c.post(reverse("pingpong:game_add", args=[m.pk]), {
            "game_number": 2,
            "team1_score": 11,
            "team2_score": 9,
        })
        assert resp.status_code == 302
        assert f"/matches/{m.pk}/" in resp.url
        m.refresh_from_db()
        assert m.winner_side == 1
        assert p in m.players_on(1)

    def test_championship_spectator_cannot_add_game_to_other_match(self):
        """Championship spectators must not add games to matches between other players."""
        from .conftest import ChampionshipFactory

        spectator, sp_player = _verified_user_with_player()
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        sp_team = [sp_player]
        t1 = [p1]
        t2 = [p2]

        champ = ChampionshipFactory(with_participants=[sp_team, t1, t2])
        m = MatchFactory(player1=p1, player2=p2)
        m.championship = champ
        m.save()

        c = _login_client(spectator)
        resp = c.post(reverse("pingpong:game_add", args=[m.pk]), {
            "game_number": 1,
            "team1_score": 11,
            "team2_score": 5,
        })
        assert resp.status_code == 403
        assert m.games.count() == 0


# ===========================================================================
# LeaderboardView
# ===========================================================================

@pytest.mark.django_db
class TestLeaderboardView:
    def test_authenticated_access(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:leaderboard"))
        assert resp.status_code == 200
        assert "player_stats" in resp.context

    def test_only_confirmed_matches(self):
        u, p = _verified_user_with_player()
        # Make other player verified to prevent auto-confirm
        other_user = UserFactory()
        other_user.profile.email_verified = True
        other_user.profile.save()
        other = PlayerFactory(user=other_user)

        # Confirmed match where p (in team1) wins
        m = MatchFactory(player1=p, player2=other)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=7)
        GameFactory(match=m, game_number=3, team1_score=11, team2_score=9)
        m.refresh_from_db()
        confirm_match(m)

        # Unconfirmed match (both players are verified, so won't auto-confirm)
        m2 = MatchFactory(player1=p, player2=other)
        GameFactory(match=m2, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m2, game_number=2, team1_score=11, team2_score=7)
        GameFactory(match=m2, game_number=3, team1_score=11, team2_score=9)
        m2.refresh_from_db()
        # Don't confirm m2

        c = _login_client(u)
        resp = c.get(reverse("pingpong:leaderboard"))
        stats = resp.context["player_stats"]
        p_stat = next(s for s in stats if s["player"] == p)
        # Only the confirmed match should count
        assert p_stat["total_matches"] == 1
        assert p_stat["wins"] == 1

    def test_sorting(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)

        m = MatchFactory(player1=p, player2=other)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=7)
        GameFactory(match=m, game_number=3, team1_score=11, team2_score=9)
        m.refresh_from_db()
        confirm_match(m)

        c = _login_client(u)
        resp = c.get(reverse("pingpong:leaderboard"))
        stats = resp.context["player_stats"]
        # p should be first (100% win rate)
        assert stats[0]["player"] == p


# ===========================================================================
# HeadToHeadStatsView
# ===========================================================================

@pytest.mark.django_db
class TestHeadToHeadStatsView:
    def test_no_players_selected(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:head_to_head"))
        assert resp.status_code == 200
        assert "has_data" not in resp.context

    def test_both_players_selected_with_data(self):
        u, p1 = _verified_user_with_player()
        p2 = PlayerFactory(with_user=True)

        m = MatchFactory(player1=p1, player2=p2)
        GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=m, game_number=2, team1_score=11, team2_score=9)
        GameFactory(match=m, game_number=3, team1_score=11, team2_score=7)
        m.refresh_from_db()
        confirm_match(m)

        c = _login_client(u)
        resp = c.get(reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk})
        assert resp.status_code == 200
        assert resp.context["has_data"] is True
        assert resp.context["total_matches"] == 1

    def test_no_matches_between(self):
        u, p1 = _verified_user_with_player()
        p2 = PlayerFactory(with_user=True)
        c = _login_client(u)
        resp = c.get(reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk})
        assert resp.context["has_data"] is False

    def test_the_prediction_comes_from_the_glicko_ratings(self):
        u, p1 = _verified_user_with_player()
        p2 = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p1, player2=p2)
        for n in (1, 2, 3):
            GameFactory(match=m, game_number=n, team1_score=11, team2_score=5)
        m.refresh_from_db()
        confirm_match(m)

        resp = _login_client(u).get(
            reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk}
        )

        scope = ratings.scope_for(p1.club_id, timezone.now(), False)
        expected = ratings.win_probability([p1], [p2], scope=scope)
        assert (resp.context["player1_win_pct"], resp.context["player2_win_pct"]) == expected
        assert resp.context["player1_win_pct"] > resp.context["player2_win_pct"]
        assert resp.context["player1_rating"] > 1500


@pytest.mark.django_db
class TestHowRatingsWork:
    def test_any_logged_in_user_gets_the_explainer(self):
        u, _ = _verified_user_with_player()
        resp = _login_client(u).get(reverse("pingpong:how_ratings_work"))
        assert resp.status_code == 200


# ===========================================================================
# HeadToHeadStatsView -- point-level comparison (KAN-33 / S2.7)
# ===========================================================================

@pytest.mark.django_db
class TestHeadToHeadPointComparison:
    """Extends the required head-to-head integration flow rather than
    starting a separate file, per the ticket."""

    def _shared_live_match(self, auth_client):
        from .test_point_rollups import play_a_full_match

        match, p1, p2 = play_a_full_match(auth_client)
        confirm_match(match)
        match.refresh_from_db()
        return match, p1, p2

    def test_two_players_with_shared_live_matches_get_the_comparison(self, auth_client):
        match, p1, p2 = self._shared_live_match(auth_client)

        resp = _login_client(p1.user).get(
            reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk}
        )

        assert resp.status_code == 200
        assert resp.context["has_point_comparison"] is True
        assert resp.context["point_h2h_player1"].serve.total > 0
        assert resp.context["point_h2h_player2"].serve.total > 0
        body = resp.content.decode()
        assert "Serving &amp; receiving, head to head" in body

    def test_players_with_no_shared_live_matches_see_nothing_new(self, auth_client):
        u, p1 = _verified_user_with_player()
        p2 = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p1, player2=p2)
        for n, (a, b) in enumerate([(11, 5), (11, 9), (11, 7)], start=1):
            GameFactory(match=m, game_number=n, team1_score=a, team2_score=b)
        m.refresh_from_db()
        confirm_match(m)

        resp = _login_client(u).get(
            reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk}
        )

        # The existing head-to-head content is unchanged...
        assert resp.context["has_data"] is True
        assert resp.context["total_matches"] == 1
        # ...and the point section is simply absent.
        assert resp.context["has_point_comparison"] is False
        assert "Serving &amp; receiving, head to head" not in resp.content.decode()

    def test_a_global_rate_never_leaks_into_the_comparison(self, auth_client):
        """The one number this screen exists to deny."""
        from pingpong import point_rollups, services
        from pingpong.models import MatchPointSummary
        from .test_scoreboard import _point, _started_live_match

        shared, p1, p2 = self._shared_live_match(auth_client)

        # p1 also plays a third player, a lot.
        other, client, _, _ = _started_live_match(auth_client, best_of=3)
        Match.all_objects.filter(pk=other.pk).update(club=p1.club)
        services.set_match_sides(other, [p1], list(other.side2_players))
        for _ in range(22):
            _point(client, other, "team1")

        career = point_rollups.player_point_stats(p1)
        resp = _login_client(p1.user).get(
            reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk}
        )

        shared_only = resp.context["point_h2h_player1"]
        assert career.points.total > shared_only.points.total
        assert shared_only.points.total == (
            MatchPointSummary.objects.get(match=shared, player=p1).points_total
        )

    def test_the_comparison_is_absent_when_a_player_is_compared_with_themselves(
        self, auth_client
    ):
        match, p1, _ = self._shared_live_match(auth_client)

        resp = _login_client(p1.user).get(
            reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p1.pk}
        )

        assert resp.status_code == 200
        assert resp.context.get("has_point_comparison") is False

    def test_the_query_count_does_not_regress(self, auth_client):
        from django.core.cache import cache
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        match, p1, p2 = self._shared_live_match(auth_client)
        client = _login_client(p1.user)
        url = reverse("pingpong:head_to_head")
        params = {"player1": p1.pk, "player2": p2.pk}

        client.get(url, params)  # warm both caches
        with CaptureQueriesContext(connection) as ctx:
            client.get(url, params)
        warm = len(ctx.captured_queries)

        from pingpong import cache_utils
        cache.delete(cache_utils.h2h_point_stats_key(p1, p2))
        with CaptureQueriesContext(connection) as ctx:
            client.get(url, params)
        cold_fold = len(ctx.captured_queries)

        # One query per player on a miss, none once warm.
        assert cold_fold - warm == 2


# ===========================================================================
# PlayerRegistrationView
# ===========================================================================

@pytest.mark.django_db
@pytest.mark.django_db
class TestPlayerRegistrationView:
    def test_successful_signup(self):
        c = Client()
        resp = c.post(reverse("pingpong:signup"), {
            "username": "newbie",
            "email": "newbie@example.com",
            "password1": "Str0ngP@ssw0rd!",
            "password2": "Str0ngP@ssw0rd!",
            "full_name": "New Player",
            "nickname": "",
            "playing_style": "normal",
        })
        assert resp.status_code == 200  # renders verify_email_sent template
        assert Player.objects.filter(name="New Player").exists()

    def test_logged_in_redirect(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:signup"))
        assert resp.status_code == 302

    def test_verification_email_sent(self):
        mail.outbox.clear()
        c = Client()
        c.post(reverse("pingpong:signup"), {
            "username": "emailtest",
            "email": "emailtest@example.com",
            "password1": "Str0ngP@ssw0rd!",
            "password2": "Str0ngP@ssw0rd!",
            "full_name": "Email Test",
            "nickname": "",
            "playing_style": "normal",
        })
        assert len(mail.outbox) == 1
        assert "verify" in mail.outbox[0].body.lower()

    def test_registration_rate_limited(self):
        """Test that registration is rate limited after too many attempts"""
        c = Client()
        rate_limited = False
        successful_requests = 0

        # Make registration attempts until we get rate limited
        for i in range(10):
            resp = c.post(reverse("pingpong:signup"), {
                "username": f"ratelimituser{i}",
                "email": f"ratelimit{i}@example.com",
                "password1": "Str0ngP@ssw0rd!",
                "password2": "Str0ngP@ssw0rd!",
                "full_name": f"Rate Limit User {i}",
                "nickname": "",
                "playing_style": "normal",
            })
            if resp.status_code == 403:
                rate_limited = True
                break
            successful_requests += 1

        # Should have been rate limited at some point
        assert rate_limited, "Rate limiting did not kick in after 10 requests"
        # Should have allowed at least some requests before limiting
        assert successful_requests >= 1, "Rate limiting blocked the very first request"


# ===========================================================================
# CustomLoginView
# ===========================================================================

@pytest.mark.django_db
class TestCustomLoginView:
    def test_verified_user_login(self):
        u = UserFactory(username="verified_login")
        u.profile.email_verified = True
        u.profile.save()
        c = Client()
        resp = c.post("/accounts/login/", {
            "username": "verified_login",
            "password": "testpass123",
        })
        assert resp.status_code == 302
        assert "/pingpong/" in resp.url

    def test_unverified_user_blocked(self):
        u = UserFactory(username="unverified_login")
        u.profile.email_verified = False
        u.profile.save()
        c = Client()
        resp = c.post("/accounts/login/", {
            "username": "unverified_login",
            "password": "testpass123",
        })
        # Redirects back to login
        assert resp.status_code == 302
        assert "login" in resp.url

    def test_already_authenticated_redirect(self):
        u = UserFactory()
        u.profile.email_verified = True
        u.profile.save()
        c = _login_client(u)
        resp = c.get("/accounts/login/")
        assert resp.status_code == 302

    def test_a_safe_next_is_honoured(self):
        """KAN-81: "Sign in again to save the score" returns to the scoreboard,
        where the kept outbox flushes."""
        u = UserFactory(username="next_login")
        u.profile.email_verified = True
        u.profile.save()
        resp = Client().post("/accounts/login/?next=/pingpong/matches/7/live/", {
            "username": "next_login",
            "password": "testpass123",
        })
        assert resp.status_code == 302
        assert resp.url == "/pingpong/matches/7/live/"

    def test_an_offsite_next_is_ignored(self):
        u = UserFactory(username="evil_next_login")
        u.profile.email_verified = True
        u.profile.save()
        resp = Client().post("/accounts/login/?next=https://evil.example/", {
            "username": "evil_next_login",
            "password": "testpass123",
        })
        assert resp.status_code == 302
        assert resp.url == reverse("pingpong:dashboard")

    def test_an_authenticated_visit_follows_next(self):
        u = UserFactory()
        u.profile.email_verified = True
        u.profile.save()
        resp = _login_client(u).get("/accounts/login/?next=/pingpong/matches/7/live/")
        assert resp.status_code == 302
        assert resp.url == "/pingpong/matches/7/live/"


# ===========================================================================
# EmailVerifyView
# ===========================================================================

@pytest.mark.django_db
class TestEmailVerifyView:
    def test_valid_token(self):
        u = UserFactory()
        token = u.profile.email_verification_token
        c = Client()
        resp = c.get(reverse("pingpong:email_verify", args=[token]))
        assert resp.status_code == 302
        u.profile.refresh_from_db()
        assert u.profile.email_verified is True

    def test_invalid_token(self):
        c = Client()
        resp = c.get(reverse("pingpong:email_verify", args=["badtoken123"]))
        assert resp.status_code == 302

    def test_already_verified(self):
        u = UserFactory()
        token = u.profile.email_verification_token
        u.profile.email_verified = True
        u.profile.save()
        c = Client()
        resp = c.get(reverse("pingpong:email_verify", args=[token]))
        assert resp.status_code == 302

    def test_expired_token_rejected(self):
        """Test that expired tokens (>24 hours old) are rejected"""
        u = UserFactory()
        token = u.profile.email_verification_token
        # Set token creation time to 25 hours ago
        u.profile.email_verification_sent_at = timezone.now() - timedelta(hours=25)
        u.profile.save()
        c = Client()
        resp = c.get(reverse("pingpong:email_verify", args=[token]))
        assert resp.status_code == 302  # Redirects to login
        u.profile.refresh_from_db()
        assert u.profile.email_verified is False  # Still not verified

    def test_fresh_token_accepted(self):
        """Test that fresh tokens (within 24 hours) are accepted"""
        u = UserFactory()
        token = u.profile.email_verification_token
        # Set token creation time to 23 hours ago (within limit)
        u.profile.email_verification_sent_at = timezone.now() - timedelta(hours=23)
        u.profile.save()
        c = Client()
        resp = c.get(reverse("pingpong:email_verify", args=[token]))
        assert resp.status_code == 302  # Redirects to dashboard on success
        u.profile.refresh_from_db()
        assert u.profile.email_verified is True


# ===========================================================================
# EmailResendVerificationView
# ===========================================================================

@pytest.mark.django_db
class TestEmailResendVerificationView:
    def test_resend_for_unverified(self):
        u = UserFactory()
        u.profile.email_verified = False
        u.profile.save()
        mail.outbox.clear()
        c = _login_client(u)
        resp = c.post(reverse("pingpong:email_resend_verification"))
        assert resp.status_code == 302
        assert len(mail.outbox) == 1

    def test_already_verified(self):
        u = UserFactory()
        u.profile.email_verified = True
        u.profile.save()
        mail.outbox.clear()
        c = _login_client(u)
        resp = c.post(reverse("pingpong:email_resend_verification"))
        assert resp.status_code == 302
        assert len(mail.outbox) == 0


# ===========================================================================
# match_confirm
# ===========================================================================

@pytest.mark.django_db
class TestMatchConfirm:
    def test_confirm_as_player1(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        c = _login_client(u)
        resp = c.post(reverse("pingpong:match_confirm", args=[m.pk]))
        assert resp.status_code == 302
        m.refresh_from_db()
        # Check that player p (team1) has confirmed
        assert p in m.confirmations.all()

    def test_confirm_as_player2(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=other, player2=p)
        c = _login_client(u)
        resp = c.post(reverse("pingpong:match_confirm", args=[m.pk]))
        assert resp.status_code == 302
        m.refresh_from_db()
        # Check that player p (team2) has confirmed
        assert p in m.confirmations.all()

    def test_already_confirmed(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        # Pre-confirm the match for player p
        confirm_side(m, 1)
        c = _login_client(u)
        resp = c.post(reverse("pingpong:match_confirm", args=[m.pk]))
        assert resp.status_code == 302

    def test_not_participant(self):
        """Non-participant can't see match (MatchManager filters) -> 404."""
        u, p = _verified_user_with_player()
        m = MatchFactory()  # u is not in this match
        c = _login_client(u)
        resp = c.post(reverse("pingpong:match_confirm", args=[m.pk]))
        assert resp.status_code == 404

    def test_no_player_profile(self):
        """User without player can't see any match (MatchManager) -> 404."""
        u, p = _verified_user_with_player()
        # Use a staff user without player to bypass manager, or accept 404
        # Since MatchManager returns none() for users without a player,
        # we use a staff user who can see the match
        staff, _ = _staff_with_player()
        m = MatchFactory()
        c = _login_client(staff)
        # Staff can see the match but is not a participant
        resp = c.post(reverse("pingpong:match_confirm", args=[m.pk]))
        assert resp.status_code == 302  # redirects with error message

    def test_get_does_not_confirm(self):
        """A GET carries no CSRF check: a link or <img> must not confirm."""
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        resp = _login_client(u).get(reverse("pingpong:match_confirm", args=[m.pk]))
        assert resp.status_code == 302
        assert resp.url == reverse("pingpong:match_detail", args=[m.pk])
        assert not m.confirmations.filter(pk=p.pk).exists()

    def test_post_without_csrf_token_is_refused(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        m = MatchFactory(player1=p, player2=other)
        c = Client(enforce_csrf_checks=True)
        c.force_login(u)
        resp = c.post(reverse("pingpong:match_confirm", args=[m.pk]))
        assert resp.status_code == 403
        assert not m.confirmations.filter(pk=p.pk).exists()


# ===========================================================================
# ScheduledMatchCreateView
# ===========================================================================

@pytest.mark.django_db
class TestScheduledMatchCreateView:
    def test_non_staff_player1_locked(self):
        u, p = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:match_schedule"))
        assert resp.status_code == 200
        form = resp.context["form"]
        assert form.fields["player1"].disabled is True

    def test_staff_full_form(self):
        staff, _ = _staff_with_player()
        c = _login_client(staff)
        resp = c.get(reverse("pingpong:match_schedule"))
        assert resp.status_code == 200
        assert resp.context["is_staff"] is True

    def test_email_notifications_sent(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        mail.outbox.clear()
        c = _login_client(u)
        resp = c.post(reverse("pingpong:match_schedule"), {
            "player1": p.pk,
            "player2": other.pk,
            "scheduled_date": (date.today() + timedelta(days=3)).isoformat(),
            "scheduled_time": "14:00",
            "notes": "",
        })
        assert resp.status_code == 302
        # Both players should get notification
        assert len(mail.outbox) == 2
        assert ScheduledMatch.objects.count() == 1


# ===========================================================================
# CalendarView
# ===========================================================================

@pytest.mark.django_db
class TestCalendarView:
    def test_default_month(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:calendar"))
        assert resp.status_code == 200
        today = timezone.now().date()
        assert resp.context["current_date"].month == today.month
        assert resp.context["current_date"].year == today.year

    def test_navigation(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:calendar"), {"year": 2025, "month": 6})
        assert resp.context["current_date"].month == 6
        assert resp.context["current_date"].year == 2025
        assert resp.context["prev_month"].month == 5
        assert resp.context["next_month"].month == 7

    def test_navigation_year_boundary(self):
        u, _ = _verified_user_with_player()
        c = _login_client(u)
        resp = c.get(reverse("pingpong:calendar"), {"year": 2025, "month": 1})
        assert resp.context["prev_month"].month == 12
        assert resp.context["prev_month"].year == 2024

        resp = c.get(reverse("pingpong:calendar"), {"year": 2025, "month": 12})
        assert resp.context["next_month"].month == 1
        assert resp.context["next_month"].year == 2026

    def test_matches_by_day(self):
        u, p = _verified_user_with_player()
        other = PlayerFactory(with_user=True)
        today = timezone.now().date()
        sm = ScheduledMatchFactory(
            player1=p, player2=other,
            scheduled_date=today,
            scheduled_time=time(14, 0),
        )
        c = _login_client(u)
        resp = c.get(reverse("pingpong:calendar"), {
            "year": today.year,
            "month": today.month,
        })
        assert resp.status_code == 200
        weeks = resp.context["calendar_weeks"]
        # Find today's data
        found = False
        for week in weeks:
            for day in week:
                if day["date"] == today and not day["is_other_month"]:
                    assert len(day["matches"]) >= 1
                    found = True
        assert found


# ===========================================================================
# Match confirmation writes the ratings
# ===========================================================================


@pytest.mark.django_db
class TestMatchConfirmRatingUpdate:
    """Ratings are written when the match is confirmed via the UI, not before."""

    def test_ratings_update_on_second_confirmation(self):
        user1 = UserFactory(username='player1', email='p1@test.com')
        user1.profile.email_verified = True
        user1.profile.save()
        player1 = PlayerFactory(user=user1)

        user2 = UserFactory(username='player2', email='p2@test.com')
        user2.profile.email_verified = True
        user2.profile.save()
        player2 = PlayerFactory(user=user2)

        match = MatchFactory(player1=player1, player2=player2, best_of=5)
        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=match, game_number=2, team1_score=11, team2_score=7)
        GameFactory(match=match, game_number=3, team1_score=11, team2_score=9)
        match.refresh_from_db()

        assert match.winner_side == 1
        assert player1 in match.players_on(1)
        assert not match.team1_confirmed
        assert not match.team2_confirmed
        assert RatingChange.objects.count() == 0

        # Player 1 confirms via UI: nothing is written yet.
        c = Client()
        c.force_login(user1)
        response = c.post(reverse('pingpong:match_confirm', args=[match.pk]))
        assert response.status_code == 302

        match.refresh_from_db()
        assert match.team1_confirmed
        assert not match.team2_confirmed
        assert RatingChange.objects.count() == 0
        assert not PlayerRating.all_objects.filter(player=player1).exists()

        # Player 2 confirms via UI: the second confirmation writes.
        c.force_login(user2)
        response = c.post(reverse('pingpong:match_confirm', args=[match.pk]))
        assert response.status_code == 302

        match.refresh_from_db()
        assert match.team1_confirmed
        assert match.team2_confirmed
        assert match.match_confirmed

        def all_time(player):
            return PlayerRating.all_objects.get(
                player=player, season=None, format="singles"
            )

        assert all_time(player1).glicko_rating > 1500
        assert all_time(player2).glicko_rating < 1500
        assert all_time(player1).matches == 1

        history_p1 = RatingChange.objects.get(
            match=match, player=player1, rating__season=None
        )
        assert history_p1.glicko_old_rating == 1500
        assert history_p1.glicko_new_rating == pytest.approx(all_time(player1).glicko_rating)
        assert history_p1.glicko_change > 0
        # Frozen pre-KAN-73 columns are never written.
        assert history_p1.elo_new_rating is None


@pytest.mark.django_db
class TestHeadToHeadSinglesDetection:
    """Head-to-head is singles-only. That used to be enforced by annotating
    each team's player count; it is now a participant count.
    """

    def _h2h(self, client, p1, p2):
        return client.get(
            reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk}
        )

    def test_doubles_match_between_the_same_pair_is_excluded(self):
        u, me = _verified_user_with_player()
        opponent = PlayerFactory(with_user=True)
        partner = PlayerFactory(with_user=True)
        other = PlayerFactory(with_user=True)

        doubles = MatchFactory(
            team1_players=[me, partner],
            team2_players=[opponent, other],
            is_double=True,
        )
        for n in (1, 2, 3):
            GameFactory(match=doubles, game_number=n, team1_score=11, team2_score=5)
        doubles.refresh_from_db()
        confirm_match(doubles)

        resp = self._h2h(_login_client(u), me, opponent)
        assert resp.status_code == 200
        assert resp.context.get("total_matches") in (None, 0)
        assert resp.context.get("has_2v2_matches") is True

    def test_match_table_scores_are_oriented_to_player1(self):
        """match.player1_score / player2_score were read by the template but
        never set by the view, so the score column rendered blank.
        """
        u, me = _verified_user_with_player()
        opponent = PlayerFactory(with_user=True)

        # me on side 2, so orientation actually has to do something
        m = MatchFactory(player1=opponent, player2=me, best_of=5)
        for n in (1, 2, 3):
            GameFactory(match=m, game_number=n, team1_score=11, team2_score=5)
        m.refresh_from_db()
        confirm_match(m)

        resp = self._h2h(_login_client(u), me, opponent)
        row = resp.context["matches"][0]
        assert (row.player1_score, row.player2_score) == (0, 3)
        assert row.player1_won is False

    def test_singles_matches_are_counted(self):
        u, me = _verified_user_with_player()
        opponent = PlayerFactory(with_user=True)

        m = MatchFactory(player1=me, player2=opponent)
        for n in (1, 2, 3):
            GameFactory(match=m, game_number=n, team1_score=11, team2_score=5)
        m.refresh_from_db()
        confirm_match(m)

        resp = self._h2h(_login_client(u), me, opponent)
        assert resp.status_code == 200
        assert resp.context["total_matches"] == 1
        assert resp.context["player1_match_wins"] == 1
        assert resp.context["player2_match_wins"] == 0


# ---------------------------------------------------------------------------
# Flash-message auto-dismiss coupling
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestFlashMessageMarkup:
    """base.html's 5s auto-dismiss and _messages.html must agree on a hook.

    The script used to sweep every `[role="alert"]` on the page, which meant
    any long-lived alert elsewhere -- the scoreboard's error toast -- was
    silently deleted from the DOM five seconds after load, whether or not it
    had ever been shown.
    """

    def test_messages_carry_the_dismiss_hook(self):
        from django.template.loader import render_to_string
        from django.contrib.messages.storage.base import Message
        from django.contrib.messages import constants

        html = render_to_string(
            "pingpong/_messages.html",
            {"messages": [Message(constants.SUCCESS, "Saved.")]},
        )
        assert "data-flash" in html

    def test_auto_dismiss_targets_only_flash_messages(self, client):
        user = UserFactory()
        PlayerFactory(user=user)
        client.force_login(user)
        body = client.get(reverse("pingpong:dashboard")).content.decode()
        assert "[data-flash]" in body
        assert 'querySelectorAll(\'[role="alert"]\')' not in body


@pytest.mark.django_db
class TestDashboardLiveBanner:
    """The live-match banner's timestamp.

    live_state stores last_point_at as an ISO *string*, and Django's date and
    timesince filters silently no-op on a string rather than erroring -- so
    the banner rendered the raw "2026-08-17T23:15:21.959836+00:00" at the
    user. The view now hands the template a datetime.
    """

    def _live_match_for(self, client):
        from pingpong import live_scoring as ls
        from pingpong.models import Match
        from pingpong.services import set_match_sides

        player = PlayerFactory(with_user=True)
        opponent = PlayerFactory()
        client.force_login(player.user)

        match = Match.objects.create(best_of=5, is_live=True, scorekeeper=player)
        set_match_sides(match, [player], [opponent])
        state = ls.set_initial_server(ls.initial_state(5), "team1")
        state, _ = ls.apply_point(state, "team1")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
        return match

    def test_last_point_at_is_a_datetime_not_a_string(self, client):
        self._live_match_for(client)

        response = client.get(reverse("pingpong:dashboard"))

        banner = response.context["live_matches"][0]
        assert isinstance(banner["last_point_at"], datetime)

    def test_the_raw_iso_string_never_reaches_the_page(self, client):
        self._live_match_for(client)

        content = client.get(reverse("pingpong:dashboard")).content.decode()
        # <html data-rendered-at> is machine-readable ISO on purpose (KAN-132);
        # this test is about the banner's human-readable text.
        content = re.sub(r'data-rendered-at="[^"]*"', "", content)

        # The giveaway is the ISO separator between date and time.
        assert not re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", content)

    def test_a_malformed_timestamp_costs_the_line_not_the_page(self, client):
        from pingpong.models import Match

        match = self._live_match_for(client)
        state = dict(match.live_state or {}, last_point_at="not a timestamp")
        Match.all_objects.filter(pk=match.pk).update(live_state=state)

        response = client.get(reverse("pingpong:dashboard"))

        assert response.status_code == 200
        assert response.context["live_matches"][0]["last_point_at"] is None
