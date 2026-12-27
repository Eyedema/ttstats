import pytest

from pingpong import services
from pingpong.models import Game, Match, MatchParticipant, ScheduledMatchParticipant, Side
from pingpong.services import set_match_sides, set_scheduled_match_sides
from .conftest import MatchFactory, PlayerFactory, ScheduledMatchFactory


@pytest.mark.django_db
class TestSetMatchSides:
    def test_writes_one_participant_per_player(self):
        a, b = PlayerFactory(), PlayerFactory()
        match = MatchFactory()

        set_match_sides(match, [a], [b])

        assert list(match.players_on(Side.ONE)) == [a]
        assert list(match.players_on(Side.TWO)) == [b]
        assert match.participants.count() == 2

    def test_doubles_sides(self):
        players = [PlayerFactory() for _ in range(4)]
        match = MatchFactory()

        set_match_sides(match, players[:2], players[2:])

        assert set(match.players_on(Side.ONE)) == set(players[:2])
        assert set(match.players_on(Side.TWO)) == set(players[2:])

    def test_replaces_previous_sides(self):
        old_a, old_b = PlayerFactory(), PlayerFactory()
        new_a, new_b = PlayerFactory(), PlayerFactory()
        match = MatchFactory()

        set_match_sides(match, [old_a], [old_b])
        set_match_sides(match, [new_a], [new_b])

        assert match.participants.count() == 2
        assert list(match.players_on(Side.ONE)) == [new_a]
        assert list(match.players_on(Side.TWO)) == [new_b]

    def test_is_scoped_to_one_match(self):
        a, b = PlayerFactory(), PlayerFactory()
        mine = MatchFactory()
        other = MatchFactory()
        other_participants = set(
            other.participants.values_list("player_id", flat=True)
        )

        set_match_sides(mine, [a], [b])

        assert (
            set(other.participants.values_list("player_id", flat=True))
            == other_participants
        )

    def test_empty_sides_are_allowed(self):
        match = MatchFactory()
        set_match_sides(match, [], [])
        assert match.participants.count() == 0


@pytest.mark.django_db
class TestSetScheduledMatchSides:
    def test_writes_participants(self):
        a, b = PlayerFactory(), PlayerFactory()
        scheduled = ScheduledMatchFactory()

        set_scheduled_match_sides(scheduled, [a], [b])

        assert list(scheduled.players_on(Side.ONE)) == [a]
        assert list(scheduled.players_on(Side.TWO)) == [b]

    def test_does_not_touch_match_participants(self):
        a, b = PlayerFactory(), PlayerFactory()
        scheduled = ScheduledMatchFactory()
        before = MatchParticipant.objects.count()

        set_scheduled_match_sides(scheduled, [a], [b])

        assert MatchParticipant.objects.count() == before
        assert ScheduledMatchParticipant.objects.filter(
            scheduled_match=scheduled
        ).count() == 2


A = (11, 5)  # side 1 wins
B = (7, 11)  # side 2 wins


def _games(*scores):
    return [
        {"number": n, "side1": s1, "side2": s2}
        for n, (s1, s2) in enumerate(scores, start=1)
    ]


def _verified_player():
    player = PlayerFactory(with_user=True)
    player.user.profile.email_verified = True
    player.user.profile.save()
    return player


@pytest.mark.django_db
class TestReplaceGames:
    """Why it is not a loop over Game.save(): each save completes the match on
    whatever is stored at that moment, and recompute() never clears a winner."""

    @pytest.fixture
    def me(self):
        return _verified_player()

    @pytest.fixture
    def short(self, me):
        match = MatchFactory(player1=me, player2=_verified_player(), best_of=3)
        services.replace_games(match, _games(A, B))
        return Match.all_objects.get(pk=match.pk)

    def test_swapping_two_winners_declares_nobody(self, short, mailoutbox):
        services.replace_games(short, _games(B, A))
        short.refresh_from_db()
        assert short.winner_side is None
        assert mailoutbox == []

    def test_swapping_and_finishing_in_one_go_ends_with_the_right_winner(self, short, mailoutbox):
        services.replace_games(short, _games(B, A, A))
        short.refresh_from_db()
        assert short.winner_side == Side.ONE
        assert (short.team1_score_cache, short.team2_score_cache) == (2, 1)
        assert len(mailoutbox) == 2

    def test_the_loop_it_replaces_does_get_it_wrong(self, short):
        """The control: if this ever passes the other way, the bulk writes are
        no longer needed."""
        for n, (one, two) in enumerate((B, A), start=1):
            game = Game.all_objects.get(match=short, game_number=n)
            game.match = short
            game.team1_score, game.team2_score = one, two
            game.save()
        short.refresh_from_db()
        assert short.winner_side is not None

    def test_it_bumps_the_revision_and_drops_the_caches(self, short, me):
        from django.core.cache import cache

        key = f"pending_matches_{me.pk}"
        cache.set(key, 99)
        services.replace_games(short, _games(A))
        assert cache.get(key) is None
        short.refresh_from_db()
        assert short.live_rev == 2
