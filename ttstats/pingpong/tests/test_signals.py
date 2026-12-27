from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.db.models.signals import post_save
from django.test import Client, TestCase
from django.urls import reverse

from pingpong import achievements, services, signals
from pingpong.models import (
    Player, Match, MatchConfirmation, Game, PlayerAchievement, RatingChange, Side,
    UserProfile,
)
from .conftest import (
    GameFactory, MatchFactory, PlayerFactory, UserFactory, confirm_match,
    confirm_match_silent, create_match, live_match,
)


class UserProfileSignalTest(TestCase):
    """Tests for user profile creation signal"""

    def test_profile_created_on_user_creation(self):
        """Test that UserProfile is created when User is created"""
        user = User.objects.create_user(
            username="newuser", email="new@example.com", password="password123"
        )

        # Profile should exist
        self.assertTrue(hasattr(user, "profile"))
        self.assertIsInstance(user.profile, UserProfile)

        # Verification token should be created
        self.assertNotEqual(user.profile.email_verification_token, "")
        self.assertIsNotNone(user.profile.email_verification_sent_at)


class MatchCompletionSignalTest(TestCase):
    """Tests for match completion signal (winner set)"""

    def setUp(self):
        """Set up test data"""
        self.user1 = User.objects.create_user(
            username="player1", email="p1@example.com", password="pass"
        )
        self.user2 = User.objects.create_user(
            username="player2", email="p2@example.com", password="pass"
        )
        self.user3 = User.objects.create_user(
            username="player3", email="p3@example.com", password="pass"
        )
        self.user4 = User.objects.create_user(
            username="player4", email="p4@example.com", password="pass"
        )
        self.player1 = Player.objects.create(user=self.user1, name="Player 1")
        self.player2 = Player.objects.create(user=self.user2, name="Player 2")
        self.player3 = Player.objects.create(user=self.user3, name="Player 3")
        self.player4 = Player.objects.create(user=self.user4, name="Player 4")

        self.team1_players = [self.player1]

        self.team2_players = [self.player2]

        self.team_double1_players = [self.player1, self.player2]

        self.team_double2_players = [self.player3, self.player4]

        # Clear any emails from user creation
        mail.outbox = []

    def test_auto_confirm_for_unverified_users_singles(self):
        """Test match is auto-confirmed when users are unverified"""
        # Ensure users are not verified
        self.user1.profile.email_verified = False
        self.user1.profile.save()
        self.user2.profile.email_verified = False
        self.user2.profile.save()

        # Create match without winner
        match = create_match(self.team1_players, self.team2_players, best_of=5)

        # Add games to set winner (triggers signal)
        Game.objects.create(
            match=match, game_number=1, team1_score=11, team2_score=5
        )
        Game.objects.create(
            match=match, game_number=2, team1_score=11, team2_score=9
        )
        Game.objects.create(
            match=match, game_number=3, team1_score=11, team2_score=7
        )

        match.refresh_from_db()

        # Should be auto-confirmed
        self.assertTrue(match.team1_confirmed)
        self.assertTrue(match.team2_confirmed)

        # No emails should be sent
        self.assertEqual(len(mail.outbox), 0)

    def test_auto_confirm_for_unverified_users_doubles(self):
        """Test match is auto-confirmed when users are unverified"""
        # Ensure users are not verified
        self.user1.profile.email_verified = False
        self.user1.profile.save()
        self.user2.profile.email_verified = False
        self.user2.profile.save()
        self.user3.profile.email_verified = False
        self.user3.profile.save()
        self.user4.profile.email_verified = False
        self.user4.profile.save()

        # Create match without winner
        match = create_match(self.team_double1_players, self.team_double2_players, best_of=5)

        # Add games to set winner (triggers signal)
        Game.objects.create(
            match=match, game_number=1, team1_score=11, team2_score=5
        )
        Game.objects.create(
            match=match, game_number=2, team1_score=11, team2_score=9
        )
        Game.objects.create(
            match=match, game_number=3, team1_score=11, team2_score=7
        )

        match.refresh_from_db()

        # Should be auto-confirmed
        self.assertTrue(match.team1_confirmed)
        self.assertTrue(match.team2_confirmed)

        # No emails should be sent
        self.assertEqual(len(mail.outbox), 0)

    def test_send_emails_for_verified_users_singles(self):
        """Test confirmation emails sent when both users are verified"""
        # Mark users as verified
        self.user1.profile.email_verified = True
        self.user1.profile.save()
        self.user2.profile.email_verified = True
        self.user2.profile.save()

        # Create match
        match = create_match(self.team1_players, self.team2_players, best_of=5)

        # Set winner (triggers signal)
        Game.objects.create(
            match=match, game_number=1, team1_score=11, team2_score=5
        )
        Game.objects.create(
            match=match, game_number=2, team1_score=11, team2_score=9
        )
        Game.objects.create(
            match=match, game_number=3, team1_score=11, team2_score=7
        )

        match.refresh_from_db()

        self.assertFalse(match.team1_confirmed)
        self.assertFalse(match.team2_confirmed)

        # Two emails should be sent (one to each player)
        self.assertEqual(len(mail.outbox), 2)

        # Check emails were sent to correct recipients
        recipients = [email.to[0] for email in mail.outbox]
        self.assertIn(self.user1.email, recipients)
        self.assertIn(self.user2.email, recipients)

    def test_send_emails_for_verified_users_doubles(self):
        """Test confirmation emails sent when both teams are verified"""
        # Mark users as verified
        self.user1.profile.email_verified = True
        self.user1.profile.save()
        self.user2.profile.email_verified = True
        self.user2.profile.save()
        self.user3.profile.email_verified = True
        self.user3.profile.save()
        self.user4.profile.email_verified = True
        self.user4.profile.save()

        # Create match
        match = create_match(self.team_double1_players, self.team_double2_players, best_of=5)

        # Set winner (triggers signal)
        Game.objects.create(
            match=match, game_number=1, team1_score=11, team2_score=5
        )
        Game.objects.create(
            match=match, game_number=2, team1_score=11, team2_score=9
        )
        Game.objects.create(
            match=match, game_number=3, team1_score=11, team2_score=7
        )

        match.refresh_from_db()

        self.assertFalse(match.team1_confirmed)
        self.assertFalse(match.team2_confirmed)

        # Two emails should be sent (one to each player)
        self.assertEqual(len(mail.outbox), 4)

        # Check emails were sent to correct recipients
        recipients = [email.to[0] for email in mail.outbox]
        self.assertIn(self.user1.email, recipients)
        self.assertIn(self.user2.email, recipients)
        self.assertIn(self.user3.email, recipients)
        self.assertIn(self.user4.email, recipients)

    def test_no_emails_for_one_verified_one_unverified_singles(self):
        """Test auto-confirm when one player is verified, one is not"""
        # Only player1 verified
        self.user1.profile.email_verified = True
        self.user1.profile.save()
        self.user2.profile.email_verified = False
        self.user2.profile.save()

        match = create_match(self.team1_players, self.team2_players, best_of=5)

        Game.objects.create(
            match=match, game_number=1, team1_score=11, team2_score=5
        )
        Game.objects.create(
            match=match, game_number=2, team1_score=11, team2_score=9
        )
        Game.objects.create(
            match=match, game_number=3, team1_score=11, team2_score=7
        )

        match.refresh_from_db()

        self.assertTrue(match.team1_confirmed)
        self.assertTrue(match.team2_confirmed)
        self.assertEqual(len(mail.outbox), 0)

    def test_no_emails_for_one_team_verified_one_team_unverified_doubles(self):
        """Test auto-confirm when one team is verified, one is not"""
        # Only player1 verified
        self.user1.profile.email_verified = True
        self.user1.profile.save()
        self.user2.profile.email_verified = True
        self.user2.profile.save()
        self.user3.profile.email_verified = False
        self.user3.profile.save()
        self.user4.profile.email_verified = False
        self.user4.profile.save()

        match = create_match(self.team_double1_players, self.team_double2_players, best_of=5)

        Game.objects.create(
            match=match, game_number=1, team1_score=11, team2_score=5
        )
        Game.objects.create(
            match=match, game_number=2, team1_score=11, team2_score=9
        )
        Game.objects.create(
            match=match, game_number=3, team1_score=11, team2_score=7
        )

        match.confirmations.set([self.player1, self.player2])

        match.refresh_from_db()

        self.assertTrue(match.team1_confirmed)
        self.assertTrue(match.team2_confirmed)
        self.assertEqual(len(mail.outbox), 0)
    
    def test_match_saved_without_winner(self):
        """Test signal doesn't trigger when match is saved without setting winner"""
        self.user1.profile.email_verified = True
        self.user1.profile.save()
        self.user2.profile.email_verified = True
        self.user2.profile.save()

        match = create_match(
            self.team1_players,
            self.team2_players,
            best_of=5,
        )

        match.notes = "Some notes"
        match.save()

        self.assertEqual(len(mail.outbox), 0)

    def test_signal_not_triggered_when_winner_unchanged(self):
        """Test signal doesn't trigger when updating match without changing winner"""
        self.user1.profile.email_verified = True
        self.user1.profile.save()
        self.user2.profile.email_verified = True
        self.user2.profile.save()

        match = create_match(
            self.team1_players,
            self.team2_players,
            winner_side=1,  # Already has winner
        )

        # Update match without changing winner
        match.notes = "Updated notes"
        match.save()

        # No emails should be sent
        self.assertEqual(len(mail.outbox), 0)


# ===========================================================================
# KAN-181: ratings, then achievements, then the one notification
# ===========================================================================

def _member(name, verified=True):
    player = PlayerFactory(name=name, with_user=True)
    player.user.profile.email_verified = verified
    player.user.profile.save()
    return player


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _won_match(winner, loser):
    """A best of 3 the winner took 2-0, waiting for confirmations."""
    match = MatchFactory(player1=winner, player2=loser, best_of=3)
    for number in (1, 2):
        GameFactory(match=match, game_number=number, team1_score=11, team2_score=5)
    match.refresh_from_db()
    return match


def _finish_between_games(winner):
    match = Match.all_objects.get()
    resp = _client(winner.user).post(
        reverse("pingpong:match_games_sync", args=[match.pk]),
        {
            "user_id": winner.user.pk, "base_rev": match.live_rev, "base_games": [],
            "games": [{"number": n, "side1": 11, "side2": 5} for n in (1, 2)],
            "finish": True,
        },
        content_type="application/json",
    )
    assert resp.status_code == 200


def _finish_live(winner):
    match = Match.all_objects.get()
    client = _client(winner.user)
    for seq in range(1, 23):
        resp = client.post(
            reverse("pingpong:live_point", args=[match.pk]),
            {"side": "team1", "seq": seq}, content_type="application/json",
        )
        assert resp.status_code == 200


def _confirm(player):
    match = Match.all_objects.get()
    _client(player.user).post(reverse("pingpong:match_confirm", args=[match.pk]))


# Each path takes the two players and leaves one confirmed match behind.

def _path_both_confirm(ada, bob):
    _won_match(ada, bob)
    _confirm(ada)
    _confirm(bob)


def _path_auto_confirm(ada, bob):
    bob.user.profile.email_verified = False
    bob.user.profile.save()
    _won_match(ada, bob)


def _path_between_games(ada, bob):
    MatchFactory(player1=ada, player2=bob, best_of=3)
    _finish_between_games(ada)
    _confirm(bob)


def _path_between_games_auto(ada, bob):
    bob.user.profile.email_verified = False
    bob.user.profile.save()
    MatchFactory(player1=ada, player2=bob, best_of=3)
    _finish_between_games(ada)


def _path_live(ada, bob):
    live_match(ada, bob, best_of=3, started=True)
    _finish_live(ada)
    _confirm(bob)


def _path_live_auto(ada, bob):
    bob.user.profile.email_verified = False
    bob.user.profile.save()
    live_match(ada, bob, best_of=3, started=True, verified=False)
    _finish_live(ada)


def _path_staff_confirms(ada, bob):
    match = _won_match(ada, bob)
    _confirm(ada)
    staff = UserFactory(is_staff=True, is_superuser=True)
    PlayerFactory(user=staff)
    resp = _client(staff).post(
        reverse("admin:pingpong_matchconfirmation_add"),
        {"match": match.pk, "player": bob.pk},
    )
    assert resp.status_code == 302


def _path_match_save(ada, bob):
    """Confirmations no signal saw; the next Match save finds it confirmed."""
    match = _won_match(ada, bob)
    confirm_match_silent(match)
    Match.all_objects.get(pk=match.pk).save()


CONFIRMED_BY = [
    _path_both_confirm, _path_auto_confirm, _path_between_games,
    _path_between_games_auto, _path_live, _path_live_auto, _path_staff_confirms,
    _path_match_save,
]


def _results(send):
    """[(user pk, body)] of the match-result pushes."""
    return [
        (call.args[0].pk, call.kwargs["body"])
        for call in send.call_args_list
        if call.kwargs["title"] == "Match confirmed"
    ]


@pytest.mark.django_db
@pytest.mark.usefixtures("seeded_achievements")
class TestAwardsBeforeTheResultNotification:
    @pytest.mark.parametrize(
        "path", CONFIRMED_BY, ids=lambda f: f.__name__.removeprefix("_path_")
    )
    def test_every_path_tells_the_winner_what_they_unlocked(self, path):
        ada, bob = _member("Ada"), _member("Bob")
        with patch("pingpong.push.send_to_user", return_value=1) as send:
            path(ada, bob)

        assert Match.all_objects.get().is_confirmed
        bodies = _results(send)
        assert sorted(pk for pk, _ in bodies) == sorted([ada.user.pk, bob.user.pk])
        assert " Unlocked: First Blood" in dict(bodies)[ada.user.pk]
        assert "First Blood" not in dict(bodies)[bob.user.pk]

    def test_an_unconfirmed_match_awards_and_sends_nothing(self):
        ada, bob = _member("Ada"), _member("Bob")
        with patch("pingpong.push.send_to_user", return_value=1) as send:
            _won_match(ada, bob)
            _confirm(ada)
        assert _results(send) == []
        assert not PlayerAchievement.objects.exists()

    def test_editing_a_notified_match_awards_nothing_late(self):
        """The achievement belongs to the match that earned it, not to an edit."""
        ada, bob = _member("Ada"), _member("Bob")
        match = _won_match(ada, bob)
        confirm_match(match)
        PlayerAchievement.objects.all().delete()
        Match.all_objects.get(pk=match.pk).save()
        assert not PlayerAchievement.objects.exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("seeded_achievements")
class TestTwoConfirmationsAtOnce:
    """Both handlers see both confirmations; one runs inside the other.

    SQLite has no row locks, so the overlap is made by hand: the second
    handler, on its own stale copy of the match, runs to completion at a
    chosen point of the first.
    """

    @pytest.mark.parametrize("overlap", ["before_awards", "before_insert"])
    def test_one_message_each_with_the_achievements(self, overlap, monkeypatch):
        ada, bob = _member("Ada"), _member("Bob")
        match = _won_match(ada, bob)
        first, second = confirm_match_silent(match)
        runs = []

        def handle(confirmation):
            confirmation.match = Match.all_objects.get(pk=match.pk)
            signals.update_ratings_on_match_confirmation(
                MatchConfirmation, confirmation, created=True
            )

        def let_the_other_in():
            runs.append(overlap)
            if len(runs) == 1:
                handle(second)

        if overlap == "before_awards":
            rate = signals.apply_match_ratings

            def rate_then_overlap(m):
                rate(m)
                let_the_other_in()

            monkeypatch.setattr(signals, "apply_match_ratings", rate_then_overlap)
        else:
            # A checker runs after `already_earned` was read and before the
            # insert: the first handler then writes rows that exist by now.
            def overlapping_checker(player, m, ctx=None):
                let_the_other_in()
                return []

            monkeypatch.setattr(
                achievements, "_CHECKERS", [*achievements._CHECKERS, overlapping_checker]
            )

        with patch("pingpong.push.send_to_user", return_value=1) as send:
            handle(first)

        assert len(runs) >= 2, "the two handlers never overlapped"
        bodies = _results(send)
        assert sorted(pk for pk, _ in bodies) == sorted([ada.user.pk, bob.user.pk])
        assert " Unlocked: First Blood" in dict(bodies)[ada.user.pk]
        assert PlayerAchievement.objects.filter(
            player=ada, achievement__slug="first_blood"
        ).count() == 1

    def test_confirming_locks_the_match_before_writing(self):
        """Without the lock two simultaneous transactions each see only their
        own confirmation, and the match stays unconfirmed for good."""
        ada, bob = _member("Ada"), _member("Bob")
        match = _won_match(ada, bob)
        order = []
        lock = Match.all_objects.select_for_update

        def locking(*args, **kwargs):
            order.append("lock")
            return lock(*args, **kwargs)

        def inserted(sender, **kwargs):
            order.append("insert")

        post_save.connect(inserted, sender=MatchConfirmation)
        try:
            with patch.object(Match.all_objects, "select_for_update", locking):
                services.confirm_as_participant(match, ada)
        finally:
            post_save.disconnect(inserted, sender=MatchConfirmation)
        assert order == ["lock", "insert"]


@pytest.mark.django_db
@pytest.mark.usefixtures("seeded_achievements")
class TestAFailingAchievementStopsNothing:
    def _confirm_with(self, monkeypatch, checker):
        ada, bob = _member("Ada"), _member("Bob")
        match = _won_match(ada, bob)
        monkeypatch.setattr(
            achievements, "_CHECKERS", [*achievements._CHECKERS, checker]
        )
        with patch("pingpong.push.send_to_user", return_value=1) as send:
            _confirm(ada)
            _confirm(bob)
        match.refresh_from_db()
        assert match.is_confirmed and match.result_notified_at
        assert RatingChange.objects.filter(match=match).count() == 2
        return ada, bob, dict(_results(send))

    def test_a_broken_checker(self, monkeypatch):
        def broken(player, match, ctx=None):
            if player.name == "Bob":
                raise RuntimeError("boom")
            return []

        ada, bob, bodies = self._confirm_with(monkeypatch, broken)
        assert "Unlocked: First Blood" in bodies[ada.user.pk]  # not hers to lose
        assert bodies[bob.user.pk].startswith("You lost")

    def test_a_database_error_does_not_poison_the_confirmation(self, monkeypatch):
        def duplicate_row(player, match, ctx=None):
            MatchConfirmation.objects.bulk_create(
                [MatchConfirmation(match=match, player=player)]
            )
            return []

        ada, bob, bodies = self._confirm_with(monkeypatch, duplicate_row)
        assert bodies.keys() == {ada.user.pk, bob.user.pk}
        assert not PlayerAchievement.objects.exists()
