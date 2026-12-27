"""The player page's query count must not grow with the match history.

Sentry PINGPONG-4: the doubles rows read `match.side1_players` and friends,
each a fresh queryset, in both the desktop and the mobile layout; the rivalry
achievement asked for each singles opponent one by one.
"""
import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .conftest import GameFactory, MatchFactory, PlayerFactory, confirm_match


def _finished(side1, side2, **kwargs):
    match = MatchFactory(team1_players=side1, team2_players=side2, **kwargs)
    for number in (1, 2, 3):
        GameFactory(match=match, game_number=number, team1_score=11, team2_score=5)
    confirm_match(match)
    match.refresh_from_db()
    assert match.is_confirmed
    return match


def _get(client, player):
    cache.clear()
    with CaptureQueriesContext(connection) as context:
        response = client.get(reverse("pingpong:player_detail", args=[player.pk]))
    assert response.status_code == 200
    return response, len(context.captured_queries)


@pytest.mark.django_db
class TestPlayerDetailQueries:
    @pytest.fixture
    def players(self, client):
        players = [PlayerFactory(with_user=True, name=n) for n in ("Ada", "Bob", "Cy", "Di")]
        for player in players:
            player.user.profile.email_verified = True
            player.user.profile.save()
        client.force_login(players[0].user)
        return players

    def test_doubles_history_costs_no_extra_queries(self, client, players):
        ada, bob, cy, di = players
        _finished([ada, bob], [cy, di], is_double=True)
        _, before = _get(client, ada)
        for _ in range(4):
            _finished([cy, di], [ada, bob], is_double=True)
        _, after = _get(client, ada)
        assert after <= before

    def test_singles_history_costs_no_extra_queries(self, client, players):
        ada, bob, *_ = players
        _finished([ada], [bob])
        _, before = _get(client, ada)
        for _ in range(4):
            _finished([ada], [bob])
        _, after = _get(client, ada)
        assert after <= before

    @pytest.mark.parametrize("ada_first", [True, False])
    def test_a_doubles_row_names_opponents_and_partner(self, client, players, ada_first):
        ada, bob, cy, di = players
        sides = ([ada, bob], [cy, di]) if ada_first else ([cy, di], [ada, bob])
        _finished(*sides, is_double=True)
        response, _ = _get(client, ada)

        match = response.context["matches"][0]
        assert match.opponent_players == [cy, di]
        assert match.partner_players == [bob]
        html = response.content.decode()
        # Once in the desktop table, once in the mobile card.
        assert html.count(f"vs {match.opponent_label}") == 2
        for other in (bob, cy, di):
            assert html.count(f'href="{reverse("pingpong:player_detail", args=[other.pk])}"') >= 2
