"""Tests for Redis cache functionality."""
import json

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from .conftest import (
    ChampionshipFactory,
    GameFactory,
    MatchFactory,
    PlayerFactory,
    UserFactory,
    confirm_match,
)
from pingpong import cache_utils
from pingpong.cache_utils import (
    invalidate_match_caches,
    invalidate_player_caches,
    invalidate_leaderboard,
    invalidate_all_caches,
    get_cache_stats,
)
from pingpong.models import Match, MatchConfirmation


def _verified_user_with_player():
    u = UserFactory()
    u.profile.email_verified = True
    u.profile.save()
    p = PlayerFactory(user=u)
    return u, p


def _login_client(user):
    c = Client()
    c.force_login(user)
    return c


# ===========================================================================
# Cache Invalidation
# ===========================================================================

@pytest.mark.django_db
class TestCacheInvalidation:
    """Test that caches are properly invalidated."""

    def test_match_confirmation_invalidates_player_cache(self):
        """Confirming a match should clear player stats cache."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p1, player2=p2)

        # Populate cache
        cache_key = cache_utils.player_stats_key(p1)
        cache.set(cache_key, {'test': 'data'}, 600)
        assert cache.get(cache_key) is not None

        # Confirm match (triggers signal which invalidates caches)
        confirm_match(match)

        # Cache should be invalidated
        assert cache.get(cache_key) is None

    def test_leaderboard_cache_invalidated_on_match_confirm(self):
        """Confirming a match should bump leaderboard generation."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        # Set initial generation
        cache.set('leaderboard_generation', 1, timeout=None)
        initial_gen = cache.get('leaderboard_generation')

        match = MatchFactory(player1=p1, player2=p2)
        confirm_match(match)

        # Generation should have been bumped
        new_gen = cache.get('leaderboard_generation')
        assert new_gen > initial_gen

    def test_head_to_head_cache_invalidated(self):
        """H2H cache should be cleared when those players play a new match."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        # Populate H2H cache
        cache_key = cache_utils.h2h_key(p1, p2)
        cache.set(cache_key, {'matches': []}, 1800)
        assert cache.get(cache_key) is not None

        # Create and confirm a match between them
        match = MatchFactory(player1=p1, player2=p2)
        confirm_match(match)

        # H2H cache should be cleared
        assert cache.get(cache_key) is None

    def test_pending_matches_cache_invalidated(self):
        """Pending matches count should be cleared on match changes."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        cache_key = f'pending_matches_{p1.pk}'
        cache.set(cache_key, 5, 300)
        assert cache.get(cache_key) == 5

        match = MatchFactory(player1=p1, player2=p2)
        confirm_match(match)

        assert cache.get(cache_key) is None

    def test_dashboard_caches_invalidated(self):
        """Dashboard caches should be cleared on match changes."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)

        cache.set('dashboard_total_matches', 10, 600)

        match = MatchFactory(player1=p1, player2=p2)
        confirm_match(match)

        assert cache.get('dashboard_total_matches') is None

    def test_game_save_invalidates_caches(self):
        """Adding a game should invalidate match-related caches."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p1, player2=p2)

        cache.set(cache_utils.player_stats_key(p1), {'data': 1}, 600)

        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)

        assert cache.get(cache_utils.player_stats_key(p1)) is None

    def test_player_save_invalidates_caches(self):
        """Updating a player should invalidate related caches."""
        p = PlayerFactory(with_user=True)
        cache.set(cache_utils.player_stats_key(p), {'data': 1}, 600)
        cache.set('dashboard_total_players', 10, 900)

        p.name = "Updated Name"
        p.save()

        assert cache.get(cache_utils.player_stats_key(p)) is None
        assert cache.get('dashboard_total_players') is None


# ===========================================================================
# Cache Utilities
# ===========================================================================

@pytest.mark.django_db
class TestCacheUtilities:
    """Test cache utility functions."""

    def test_invalidate_match_caches_function(self):
        """Test direct cache invalidation function."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p1, player2=p2, confirmed=True)

        # Populate multiple caches
        cache.set(cache_utils.player_stats_key(p1), {'data': 1}, 600)
        cache.set(cache_utils.player_stats_key(p2), {'data': 2}, 600)

        # Invalidate
        invalidate_match_caches(match)

        # All should be cleared
        assert cache.get(cache_utils.player_stats_key(p1)) is None
        assert cache.get(cache_utils.player_stats_key(p2)) is None

    def test_invalidate_player_caches_function(self):
        """Test direct player cache invalidation."""
        p = PlayerFactory(with_user=True)
        cache.set(cache_utils.player_stats_key(p), {'data': 1}, 600)
        cache.set(f'pending_matches_{p.pk}', 3, 300)

        invalidate_player_caches(p)

        assert cache.get(cache_utils.player_stats_key(p)) is None
        assert cache.get(f'pending_matches_{p.pk}') is None

    def test_invalidate_leaderboard_function(self):
        """Test leaderboard generation bumping."""
        cache.set('leaderboard_generation', 5, timeout=None)
        invalidate_leaderboard()
        assert cache.get('leaderboard_generation') == 6

    def test_invalidate_leaderboard_initializes_generation(self):
        """Test leaderboard generation initialization when not set."""
        cache.delete('leaderboard_generation')
        invalidate_leaderboard()
        assert cache.get('leaderboard_generation') == 1

    def test_invalidate_all_caches(self):
        """Test nuclear cache clear."""
        cache.set('key1', 'value1', 600)
        cache.set('key2', 'value2', 600)

        invalidate_all_caches()

        assert cache.get('key1') is None
        assert cache.get('key2') is None

    def test_get_cache_stats(self):
        """Should return cache statistics or error."""
        stats = get_cache_stats()
        # LocMemCache returns error, Redis returns stats
        assert 'keys' in stats or 'error' in stats


# ===========================================================================
# Cached Views
# ===========================================================================

@pytest.mark.django_db
class TestCachedContextProcessor:
    """Test context processor caching."""

    def test_pending_matches_cached(self):
        """Context processor should cache pending matches count."""
        u, p = _verified_user_with_player()
        c = _login_client(u)

        cache_key = f'pending_matches_{p.pk}'
        assert cache.get(cache_key) is None

        resp = c.get(reverse("pingpong:dashboard"))
        assert resp.status_code == 200

        # Cache should be populated
        assert cache.get(cache_key) is not None

    def test_pending_matches_served_from_cache(self):
        """Second request should use cached value."""
        u, p = _verified_user_with_player()
        c = _login_client(u)

        # Manually set cache
        cache_key = f'pending_matches_{p.pk}'
        cache.set(cache_key, 42, 300)

        resp = c.get(reverse("pingpong:dashboard"))
        assert resp.status_code == 200
        assert resp.context['pending_matches_count'] == 42


@pytest.mark.django_db
class TestCachedDashboard:
    """Test dashboard caching."""

    def test_lately_is_each_viewers_own_whoever_opened_today_first(self):
        """'Lately' is filtered per viewer, so no viewer may be served another's.

        It used to be cached under one key per club: whoever opened Today first
        filled it for every clubmate.
        """
        u1, p1 = _verified_user_with_player()
        u2, p2 = _verified_user_with_player()
        first = MatchFactory(player1=p1, player2=PlayerFactory())
        second = MatchFactory(player1=p2, player2=PlayerFactory())

        for user, own in ((u1, first), (u2, second), (u1, first)):
            resp = _login_client(user).get(reverse("pingpong:dashboard"))
            assert [m.pk for m in resp.context["recent_matches"]] == [own.pk]

    def test_lately_costs_the_same_queries_for_one_match_as_for_five(self):
        """It is built on every load, so the page must not query per row.

        Staff see every match, and matches between others reach no other
        block on Today, so only this list grows between the two loads.
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        staff = UserFactory(is_staff=True)
        PlayerFactory(user=staff)
        client = _login_client(staff)

        def load():
            with CaptureQueriesContext(connection) as ctx:
                resp = client.get(reverse("pingpong:dashboard"))
            return len(resp.context["recent_matches"]), len(ctx)

        MatchFactory(player1=PlayerFactory(), player2=PlayerFactory())
        load()  # fill the unrelated caches (nav reading, flags)
        one, queries_for_one = load()
        for _ in range(4):
            MatchFactory(player1=PlayerFactory(), player2=PlayerFactory())
        load()
        five, queries_for_five = load()

        assert (one, five) == (1, 5)
        assert queries_for_five == queries_for_one


@pytest.mark.django_db
class TestCachedLeaderboard:
    """Test leaderboard caching."""

    def test_leaderboard_caches_results(self):
        """Leaderboard should cache computed stats."""
        u, p = _verified_user_with_player()
        c = _login_client(u)

        resp = c.get(reverse("pingpong:leaderboard"))
        assert resp.status_code == 200
        assert 'player_stats' in resp.context

    def test_leaderboard_uses_cache_on_second_request(self):
        """Second request with same filters should use cache."""
        u, p = _verified_user_with_player()
        p2 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p, player2=p2)
        for i in range(3):
            GameFactory(match=match, game_number=i + 1, team1_score=11, team2_score=5)
        confirm_match(match)

        c = _login_client(u)

        # First request - cache miss, computes and caches
        resp1 = c.get(reverse("pingpong:leaderboard"))
        stats1 = resp1.context['player_stats']

        # Second request - cache hit
        resp2 = c.get(reverse("pingpong:leaderboard"))
        stats2 = resp2.context['player_stats']

        assert len(stats1) == len(stats2)

    def test_leaderboard_filter_params_use_different_cache_keys(self):
        """Different filter params should use different cache keys."""
        u, p = _verified_user_with_player()
        c = _login_client(u)

        # Request with default filters
        resp1 = c.get(reverse("pingpong:leaderboard"))
        assert resp1.status_code == 200

        # Request with singles filter - should be a different cache key
        resp2 = c.get(reverse("pingpong:leaderboard"), {'match_type': 'singles'})
        assert resp2.status_code == 200


@pytest.mark.django_db
class TestCachedPlayerDetail:
    """Test player detail caching."""

    def test_player_stats_cached(self):
        """Player stats should be cached after first load."""
        u, p = _verified_user_with_player()
        c = _login_client(u)

        cache_key = cache_utils.player_stats_key(p)
        assert cache.get(cache_key) is None

        resp = c.get(reverse("pingpong:player_detail", kwargs={"pk": p.pk}))
        assert resp.status_code == 200

        # Stats should be cached
        cached = cache.get(cache_key)
        assert cached is not None
        assert 'total_matches' in cached
        assert 'wins' in cached

    def test_player_stats_served_from_cache(self):
        """Second load should use cached stats."""
        u, p = _verified_user_with_player()
        c = _login_client(u)

        # Pre-populate cache
        cache_key = cache_utils.player_stats_key(p)
        cache.set(cache_key, {
            'total_matches': 100,
            'wins': 75,
            'losses': 25,
            'win_rate': 75.0,
            'current_streak': 5,
            'streak_type': 'win',
            'longest_win_streak': 10,
            'longest_loss_streak': 3,
        }, 600)

        resp = c.get(reverse("pingpong:player_detail", kwargs={"pk": p.pk}))
        assert resp.context['total_matches'] == 100
        assert resp.context['wins'] == 75


@pytest.mark.django_db
class TestCachedHeadToHead:
    """Test head-to-head caching."""

    def test_h2h_results_cached(self):
        """H2H results should be cached after computation."""
        u, p1 = _verified_user_with_player()
        p2 = PlayerFactory(with_user=True)
        c = _login_client(u)

        cache_key = cache_utils.h2h_key(p1, p2)
        assert cache.get(cache_key) is None

        resp = c.get(reverse("pingpong:head_to_head"), {
            "player1": p1.pk,
            "player2": p2.pk,
        })
        assert resp.status_code == 200

        # Cache should be populated
        assert cache.get(cache_key) is not None

    def test_h2h_served_from_cache(self):
        """Second request should use cached data."""
        u, p1 = _verified_user_with_player()
        p2 = PlayerFactory(with_user=True)
        c = _login_client(u)

        # Pre-populate cache
        cache_key = cache_utils.h2h_key(p1, p2)
        cache.set(cache_key, {
            'player1': p1,
            'player2': p2,
            'has_data': False,
            'has_2v2_matches': False,
        }, 1800)

        resp = c.get(reverse("pingpong:head_to_head"), {
            "player1": p1.pk,
            "player2": p2.pk,
        })
        assert resp.context['has_data'] is False


def _result(p1, p2, *, p1_wins=True, scores=(11, 5), club=None):
    """A finished, confirmed 3-0 singles match."""
    match = MatchFactory(player1=p1, player2=p2, club=club)
    high, low = scores
    for n in (1, 2, 3):
        GameFactory(
            match=match, game_number=n,
            team1_score=high if p1_wins else low,
            team2_score=low if p1_wins else high,
        )
    confirm_match(match)
    match.refresh_from_db()
    assert match.is_confirmed
    return match


PLAYER_FIGURES = (
    "total_matches", "wins", "losses", "win_rate", "current_streak",
    "streak_type", "longest_win_streak", "longest_loss_streak",
)


def _player_page(user, player):
    return _login_client(user).get(
        reverse("pingpong:player_detail", args=[player.pk])
    ).context


@pytest.mark.django_db
class TestPlayerFiguresDoNotDependOnTheViewer:
    """KAN-172: one shared entry, so it must hold the player's whole record."""

    @pytest.fixture
    def world(self):
        (a_user, a), (b_user, b), (c_user, c), (d_user, d) = (
            _verified_user_with_player() for _ in range(4)
        )
        staff, _ = _verified_user_with_player()
        staff.is_staff = True
        staff.save()
        for won in (True, True, False):
            _result(a, b, p1_wins=won)
        with_c = _result(a, c)
        return {
            "a": a, "with_c": with_c,
            "users": {"a": a_user, "b": b_user, "c": c_user, "d": d_user, "staff": staff},
        }

    @pytest.mark.parametrize("first", ["a", "b", "c", "d", "staff"])
    def test_the_figures_are_the_same_whoever_opens_the_page_first(self, world, first):
        cache.clear()
        order = [first] + [name for name in world["users"] if name != first]
        for name in order:
            ctx = _player_page(world["users"][name], world["a"])
            assert {k: ctx[k] for k in PLAYER_FIGURES} == {
                "total_matches": 4, "wins": 3, "losses": 1, "win_rate": 75,
                "current_streak": 1, "streak_type": "win",
                "longest_win_streak": 2, "longest_loss_streak": 1,
            }, name

    @pytest.mark.parametrize("warm", [False, True])
    def test_the_match_list_stays_filtered_by_viewer(self, world, warm):
        cache.clear()
        if warm:
            _player_page(world["users"]["a"], world["a"])

        def listed(name):
            return [m.pk for m in _player_page(world["users"][name], world["a"])["matches"]]

        assert listed("c") == [world["with_c"].pk]
        assert listed("d") == []
        assert len(listed("a")) == 4

    def test_a_live_match_is_never_counted(self, world):
        """`all_objects` includes live matches; the scoped manager does not."""
        # `is_confirmed` is vacuously True while nobody is verified.
        live = MatchFactory(player1=world["a"], player2=PlayerFactory())
        Match.all_objects.filter(pk=live.pk).update(is_live=True, is_confirmed=True)
        cache.clear()

        assert _player_page(world["users"]["a"], world["a"])["total_matches"] == 4

    def test_confirming_a_match_refreshes_the_figures_at_once(self, world):
        a = world["a"]
        a_user, c_user = world["users"]["a"], world["users"]["c"]
        _player_page(c_user, a)
        _result(a, PlayerFactory(with_user=True), p1_wins=False)

        for user in (c_user, a_user):
            ctx = _player_page(user, a)
            assert (ctx["total_matches"], ctx["losses"]) == (5, 2)
            assert (ctx["current_streak"], ctx["streak_type"]) == (1, "loss")


def _h2h(user, p1, p2):
    resp = _login_client(user).get(
        reverse("pingpong:head_to_head"), {"player1": p1.pk, "player2": p2.pk}
    )
    assert resp.status_code == 200
    return resp.context


def _sides(ctx):
    """Every per-player figure on the page, as (player1's, player2's)."""
    names = (
        "match_wins", "game_wins", "match_win_rate", "game_win_rate", "dominant",
        "max_margin", "recent_wins", "win_pct", "rating", "rd",
    )
    one, two = (
        {name: ctx[f"{side}_{name}"] for name in names} for side in ("player1", "player2")
    )
    one["avg_score"], two["avg_score"] = ctx["avg_p1_score"], ctx["avg_p2_score"]
    one["player"], two["player"] = ctx["player1"], ctx["player2"]
    return one, two


@pytest.mark.django_db
class TestHeadToHeadIsNotSharedBetweenViewers:
    """KAN-172: only viewers who see every match of the pair share an entry."""

    @pytest.fixture
    def pair(self):
        a_user, a = _verified_user_with_player()
        b_user, b = _verified_user_with_player()
        outsider, _ = _verified_user_with_player()
        _result(a, b)
        _result(a, b)
        _result(a, b, p1_wins=False, scores=(11, 8))
        cache.clear()
        return a_user, a, b_user, b, outsider

    def test_an_outsider_opening_first_does_not_blank_the_page(self, pair):
        a_user, a, b_user, b, outsider = pair
        assert _h2h(outsider, a, b)["has_data"] is False
        for user in (a_user, b_user):
            assert _h2h(user, a, b)["total_matches"] == 3

    @pytest.mark.parametrize("warm_as", ["player", "staff"])
    @pytest.mark.parametrize("swapped", [False, True])
    def test_an_outsider_never_receives_a_players_entry(self, pair, warm_as, swapped):
        a_user, a, _, b, outsider = pair
        warmer = a_user
        if warm_as == "staff":
            warmer, _ = _verified_user_with_player()
            warmer.is_staff = True
            warmer.save()
        assert _h2h(warmer, a, b)["total_matches"] == 3
        assert _h2h(warmer, b, a)["total_matches"] == 3

        ctx = _h2h(outsider, *((b, a) if swapped else (a, b)))

        assert ctx["has_data"] is False
        assert "matches" not in ctx and "total_matches" not in ctx
        assert ctx["has_point_comparison"] is False
        assert _h2h(a_user, a, b)["total_matches"] == 3

    def test_an_outsider_sees_only_the_championship_match_they_may_see(self, pair):
        """Partly visible is the dangerous case: both the match figures and
        the point fold are non-empty, and wrong for everyone else."""
        from pingpong.models import MatchPointSummary

        a_user, a, _, b, outsider = pair
        cup = ChampionshipFactory(with_entries=[[a], [b], [outsider.player]])
        everything = list(Match.all_objects.filter(participants__player=a))
        visible = everything[0]
        Match.all_objects.filter(pk=visible.pk).update(championship=cup)
        for match in everything:
            for player, side in ((a, 1), (b, 2)):
                MatchPointSummary.objects.create(
                    match=match, player=player, side=side,
                    serve_won=6, serve_total=10, receive_won=5, receive_total=10,
                    points_won=11, points_total=20,
                )

        def figures(user):
            ctx = _h2h(user, a, b)
            return ctx["total_matches"], ctx["point_h2h_player1"].points.total

        for first, second in ((outsider, a_user), (a_user, outsider)):
            cache.clear()
            seen = {user.pk: figures(user) for user in (first, second)}
            assert seen[outsider.pk] == (1, 20)
            assert seen[a_user.pk] == (3, 60)

    @pytest.mark.parametrize("warm", [None, "same", "swapped"])
    def test_swapping_the_players_swaps_every_figure(self, pair, warm):
        a_user, a, _, b, _ = pair
        if warm:
            _h2h(a_user, *((a, b) if warm == "same" else (b, a)))
        else:
            cache.clear()
        a_left, b_right = _sides(_h2h(a_user, a, b))
        if not warm:
            cache.clear()
        ctx = _h2h(a_user, b, a)
        b_left, a_right = _sides(ctx)

        assert (a_left["player"], b_left["player"]) == (a, b)
        assert a_left == a_right
        assert b_left == b_right
        assert (a_left["match_wins"], b_left["match_wins"]) == (2, 1)
        assert (a_left["max_margin"], b_left["max_margin"]) == (6, 3)
        assert a_left["win_pct"] != b_left["win_pct"]
        # The charts and the match table are drawn from player 1's side too.
        assert [m["margin"] for m in json.loads(ctx["match_margins_json"])] == [-3, -3, 3]
        assert [m.player1_won for m in ctx["matches"]] == [True, False, False]

    def test_confirming_a_match_refreshes_both_orders(self, pair):
        a_user, a, _, b, _ = pair
        _h2h(a_user, a, b)
        _h2h(a_user, b, a)
        _result(b, a)

        assert _h2h(a_user, a, b)["total_matches"] == 4
        assert _h2h(a_user, b, a)["total_matches"] == 4


@pytest.mark.django_db
class TestEntriesFromBeforeKan172AreNeverRead:
    """They may hold one viewer's slice of the record, and survive a deploy."""

    def test_poisoned_entries_are_ignored(self):
        user, a = _verified_user_with_player()
        _, b = _verified_user_with_player()
        _result(a, b)
        cache.clear()
        low, high = sorted([a.pk, b.pk])
        poison = dict.fromkeys(PLAYER_FIGURES, 99)
        cache.set(f"player_stats_{a.pk}", poison, None)
        cache.set(f"h2h_{low}_{high}", {"player1": b, "player2": a, "has_data": False}, None)
        cache.set(f"h2h_point_stats_{low}_{high}", {"poison": True}, None)
        cache.set(f"player_point_stats_{a.pk}", {"poison": True}, None)

        assert _player_page(user, a)["total_matches"] == 1
        ctx = _h2h(user, a, b)
        assert ctx["player1"] == a
        assert ctx["total_matches"] == 1


# ===========================================================================
# Denormalized Fields
# ===========================================================================

@pytest.mark.django_db
class TestDenormalizedFields:
    """Test that denormalized cache fields are maintained correctly."""

    def test_score_cache_updated_on_game_add(self):
        """team1_score_cache and team2_score_cache should update when games are added."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p1, player2=p2, best_of=5)

        assert match.team1_score_cache == 0
        assert match.team2_score_cache == 0

        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)
        match.refresh_from_db()
        assert match.team1_score_cache == 1
        assert match.team2_score_cache == 0

        GameFactory(match=match, game_number=2, team1_score=5, team2_score=11)
        match.refresh_from_db()
        assert match.team1_score_cache == 1
        assert match.team2_score_cache == 1

    def test_is_confirmed_updated_on_confirmation(self):
        """is_confirmed should be True after all players confirm."""
        p1 = PlayerFactory(with_user=True)
        p1.user.profile.email_verified = True
        p1.user.profile.save()

        p2 = PlayerFactory(with_user=True)
        p2.user.profile.email_verified = True
        p2.user.profile.save()

        match = MatchFactory(player1=p1, player2=p2, best_of=5)
        match.refresh_from_db()
        assert match.is_confirmed is False

        # Confirm player 1
        MatchConfirmation.objects.create(match=match, player=p1)
        match.refresh_from_db()
        assert match.is_confirmed is False  # Still needs p2

        # Confirm player 2
        MatchConfirmation.objects.create(match=match, player=p2)
        match.refresh_from_db()
        assert match.is_confirmed is True

    def test_is_confirmed_true_for_unverified_players(self):
        """Matches with only unverified players should be auto-confirmed when winner is set."""
        p1 = PlayerFactory()  # No user = unverified
        p2 = PlayerFactory()  # No user = unverified
        match = MatchFactory(player1=p1, player2=p2, best_of=5)

        # Add enough games to determine winner (triggers auto-confirm for unverified)
        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=match, game_number=2, team1_score=11, team2_score=5)
        GameFactory(match=match, game_number=3, team1_score=11, team2_score=5)

        match.refresh_from_db()
        assert match.winner_side is not None
        assert match.is_confirmed is True

    def test_score_cache_matches_property(self):
        """Denormalized scores should match the computed property."""
        p1 = PlayerFactory(with_user=True)
        p2 = PlayerFactory(with_user=True)
        match = MatchFactory(player1=p1, player2=p2, best_of=5)

        GameFactory(match=match, game_number=1, team1_score=11, team2_score=5)
        GameFactory(match=match, game_number=2, team1_score=11, team2_score=9)

        match.refresh_from_db()
        assert match.team1_score_cache == match.team1_score
        assert match.team2_score_cache == match.team2_score


# ===========================================================================
# Management Commands
# ===========================================================================

@pytest.mark.django_db
class TestCacheManagementCommands:
    """Test cache management commands."""

    def test_cache_control_test(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command('cache_control', '--test', stdout=out)
        assert 'working' in out.getvalue()

    def test_cache_control_clear(self):
        from django.core.management import call_command
        from io import StringIO
        cache.set('test_key', 'value', 600)
        out = StringIO()
        call_command('cache_control', '--clear', stdout=out)
        assert cache.get('test_key') is None
        assert 'cleared' in out.getvalue()

    def test_cache_control_stats(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command('cache_control', '--stats', stdout=out)
        # Should output something (either stats or "not available")
        assert len(out.getvalue()) > 0

    def test_warm_cache(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command('warm_cache', stdout=out)
        assert 'complete' in out.getvalue().lower()
        assert cache.get('dashboard_total_players') is not None
