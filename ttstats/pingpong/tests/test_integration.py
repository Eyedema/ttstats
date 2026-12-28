"""End-to-end flows, exercised through the HTTP client.

CLAUDE.md mandates these flows. Some are covered elsewhere --
scheduled-match conversion in test_scheduled_match_conversion.py's
TestConversionIntegration, head-to-head in test_views.py's TestHeadToHead*
classes, club invites in test_club_invites.py -- so this module carries
registration, the singles and doubles lifecycles, between-games recording,
rematches and the season lifecycle.

The point of these is different from the unit tests around them: each one
walks the whole path a user actually takes, through real view calls, so a
break in the seams between form, view, signal and template shows up here
even when every part passes its own test.
"""
from datetime import date, datetime, timezone as dt_timezone
from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from pingpong import season_rollover
from pingpong.models import (
    JobRun,
    Match,
    Player,
    PlayerRating,
    RatingChange,
    Season,
    SeasonStanding,
    Side,
    UserProfile,
)

from .conftest import (
    ClubFactory,
    ClubMembershipFactory,
    GameFactory,
    LocationFactory,
    MatchFactory,
    PlayerFactory,
    SeasonFactory,
    UserFactory,
)


def _verified(user):
    user.profile.email_verified = True
    user.profile.save()
    return user


def _player(name, **kwargs):
    """A verified user with a linked player, ready to log in."""
    user = UserFactory(**kwargs)
    _verified(user)
    return PlayerFactory(user=user, name=name)


def _all_time(player, fmt):
    """The player's all-time Glicko rating in a format."""
    return PlayerRating.all_objects.get(player=player, season=None, format=fmt).glicko_rating


def _login(user):
    client = Client()
    client.force_login(user)
    return client


# ---------------------------------------------------------------------------
# Flow 1: registration -> verification -> login
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRegistrationToLogin:
    def test_signup_verify_then_reach_the_dashboard(self):
        client = Client()

        resp = client.post(
            reverse("pingpong:signup"),
            {
                "username": "newcomer",
                "email": "newcomer@example.com",
                "password1": "Str0ngP@ssw0rd!",
                "password2": "Str0ngP@ssw0rd!",
                "full_name": "Newcomer Person",
                "nickname": "",
                "playing_style": "normal",
            },
        )
        assert resp.status_code == 200

        user = User.objects.get(username="newcomer")
        profile = UserProfile.objects.get(user=user)
        assert profile.email_verified is False
        assert Player.objects.filter(user=user, name="Newcomer Person").exists()

        # A verification email goes out with the token in it.
        assert len(mail.outbox) >= 1
        body = "".join(m.body for m in mail.outbox)
        assert profile.email_verification_token in body

        # Following the link verifies and logs the user straight in.
        resp = Client().get(
            reverse(
                "pingpong:email_verify",
                kwargs={"token": profile.email_verification_token},
            ),
            follow=True,
        )
        assert resp.status_code == 200
        profile.refresh_from_db()
        assert profile.email_verified is True

    def test_verified_user_can_log_in_and_load_the_dashboard(self):
        """base.html dereferences user.player.pk, so this also pins that a
        freshly registered user has a usable profile."""
        client = Client()
        client.post(
            reverse("pingpong:signup"),
            {
                "username": "returner",
                "email": "returner@example.com",
                "password1": "Str0ngP@ssw0rd!",
                "password2": "Str0ngP@ssw0rd!",
                "full_name": "Returner Person",
                "nickname": "",
                "playing_style": "normal",
            },
        )
        profile = UserProfile.objects.get(user__username="returner")
        Client().get(
            reverse(
                "pingpong:email_verify",
                kwargs={"token": profile.email_verification_token},
            )
        )

        fresh = Client()
        resp = fresh.post(
            reverse("pingpong:login"),
            {"username": "returner", "password": "Str0ngP@ssw0rd!"},
            follow=True,
        )
        assert resp.status_code == 200

        # base.html renders {% url 'player_detail' user.player.pk %}
        # unconditionally, so a user without a linked Player crashes the
        # template rather than merely looking odd. Assert the link resolved.
        dashboard = fresh.get(reverse("pingpong:dashboard"))
        assert dashboard.status_code == 200
        player = Player.objects.get(user__username="returner")
        assert (
            reverse("pingpong:player_detail", args=[player.pk]).encode()
            in dashboard.content
        )
        # The nav identifies you by your Player, which is what every other
        # screen shows. The old "Welcome back, <username>" banner is gone.
        assert player.name.encode() in dashboard.content


# ---------------------------------------------------------------------------
# Flow 2: singles match lifecycle, with ratings
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSinglesMatchLifecycle:
    def test_create_score_confirm_and_see_it_on_the_leaderboard(self):
        winner = _player("Aurelio Winner", username="aurelio")
        loser = _player("Bartholomew Loser", username="bartholomew")
        location = LocationFactory()
        client = _login(winner.user)

        # 1. Create the match through the form.
        resp = client.post(
            reverse("pingpong:match_add"),
            {
                "player1": winner.pk,
                "player2": loser.pk,
                "is_double": "False",
                "date_played": "2026-02-02T14:30",
                "location": location.pk,
                "match_type": "casual",
                "best_of": "5",
                "notes": "",
            },
        )
        assert resp.status_code == 302, "valid form should redirect, not redisplay"

        match = Match.all_objects.latest("id")
        assert set(match.side1_players) == {winner}
        assert set(match.side2_players) == {loser}

        # 2. Score it, through the game form, until someone wins.
        mail.outbox.clear()
        for number, (a, b) in enumerate([(11, 5), (11, 7), (11, 9)], start=1):
            resp = client.post(
                reverse("pingpong:game_add", kwargs={"match_pk": match.pk}),
                {"game_number": number, "team1_score": a, "team2_score": b},
            )
            assert resp.status_code == 302

        match.refresh_from_db()
        assert match.winner_side == Side.ONE
        assert match.is_confirmed is False

        # 3. Both players are verified, so confirmation emails go out.
        assert len(mail.outbox) >= 1

        # 4. Ratings hold until every verified player has confirmed.
        assert RatingChange.objects.filter(match=match).count() == 0
        client.post(reverse("pingpong:match_confirm", args=[match.pk]))
        match.refresh_from_db()
        assert match.is_confirmed is False, "one confirmation is not enough"
        assert RatingChange.objects.filter(match=match).count() == 0

        _login(loser.user).post(reverse("pingpong:match_confirm", args=[match.pk]))
        match.refresh_from_db()
        assert match.is_confirmed is True

        # 5. The all-time singles Glicko rating moved, in the right
        # direction, for both players, with one audit row each.
        assert _all_time(winner, "singles") > 1500
        assert _all_time(loser, "singles") < 1500
        changes = RatingChange.objects.filter(match=match)
        assert {c.player_id for c in changes} == {winner.pk, loser.pk}
        assert all(c.rating.season_id is None for c in changes)
        by_player = {c.player_id: c for c in changes}
        assert by_player[winner.pk].glicko_change > 0
        assert by_player[loser.pk].glicko_change < 0

        # 6. And the result surfaces on the leaderboard.
        body = client.get(reverse("pingpong:leaderboard")).content.decode()
        assert "Aurelio Winner" in body
        assert "Bartholomew Loser" in body


# ---------------------------------------------------------------------------
# Flow 3: doubles match lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestDoublesMatchLifecycle:
    def test_four_players_all_confirm_and_all_four_ratings_move(self):
        p1 = _player("Aurelio Home", username="aurelio")
        p2 = _player("Beatrix Home", username="beatrix")
        p3 = _player("Casimir Away", username="casimir")
        p4 = _player("Drusilla Away", username="drusilla")
        client = _login(p1.user)

        resp = client.post(
            reverse("pingpong:match_add"),
            {
                "player1": p1.pk,
                "player2": p2.pk,
                "player3": p3.pk,
                "player4": p4.pk,
                "is_double": "True",
                "date_played": "2026-02-02T14:30",
                "match_type": "casual",
                "best_of": "5",
                "notes": "",
            },
        )
        assert resp.status_code == 302, "valid doubles form should redirect"

        match = Match.all_objects.latest("id")
        assert match.is_double is True
        assert set(match.side1_players) == {p1, p2}
        assert set(match.side2_players) == {p3, p4}

        for number, (a, b) in enumerate([(11, 5), (11, 7), (11, 9)], start=1):
            client.post(
                reverse("pingpong:game_add", kwargs={"match_pk": match.pk}),
                {"game_number": number, "team1_score": a, "team2_score": b},
            )

        match.refresh_from_db()
        assert match.winner_side == Side.ONE

        # Doubles needs all four confirmations, not two.
        for player in (p1, p2, p3):
            _login(player.user).post(
                reverse("pingpong:match_confirm", args=[match.pk])
            )
            match.refresh_from_db()
            assert match.is_confirmed is False, f"still waiting after {player.name}"

        _login(p4.user).post(reverse("pingpong:match_confirm", args=[match.pk]))
        match.refresh_from_db()
        assert match.is_confirmed is True

        assert _all_time(p1, "doubles") > 1500 and _all_time(p2, "doubles") > 1500
        assert _all_time(p3, "doubles") < 1500 and _all_time(p4, "doubles") < 1500
        assert not PlayerRating.all_objects.filter(format="singles").exists()
        changes = RatingChange.objects.filter(match=match)
        assert {c.player_id for c in changes} == {p1.pk, p2.pk, p3.pk, p4.pk}
        assert changes.count() == 4

    def test_match_detail_names_all_four_players(self):
        """The doubles layout is where the removed Team fields were read
        from most heavily."""
        p1 = _player("Aurelio Home", username="aurelio")
        p2 = _player("Beatrix Home", username="beatrix")
        p3 = _player("Casimir Away", username="casimir")
        p4 = _player("Drusilla Away", username="drusilla")
        client = _login(p1.user)

        client.post(
            reverse("pingpong:match_add"),
            {
                "player1": p1.pk, "player2": p2.pk,
                "player3": p3.pk, "player4": p4.pk,
                "is_double": "True",
                "date_played": "2026-02-02T14:30",
                "match_type": "casual",
                "best_of": "5",
                "notes": "",
            },
        )
        match = Match.all_objects.latest("id")

        body = client.get(
            reverse("pingpong:match_detail", args=[match.pk])
        ).content.decode()
        for player in (p1, p2, p3, p4):
            assert player.name in body, f"{player.name} missing from match detail"


@pytest.mark.django_db
class TestFormsShowEveryError:
    """Templates printed `.errors.0` and dropped the rest.

    Django's password validators are the clearest case: a weak password
    fails several of them at once, and the user was told only the first
    reason, fixed it, and was then told the next one.
    """

    def test_signup_lists_all_password_problems_at_once(self):
        resp = Client().post(
            reverse("pingpong:signup"),
            {
                "username": "shorty",
                "email": "shorty@example.com",
                "password1": "1",
                "password2": "1",
                "full_name": "Shorty Person",
                "nickname": "",
                "playing_style": "normal",
            },
        )
        assert resp.status_code == 200
        body = resp.content.decode()

        assert "too short" in body
        assert "too common" in body
        assert "entirely numeric" in body


@pytest.mark.django_db
class TestPagesSurviveADeletedPlayer:
    """MatchParticipant.player cascades on delete.

    So removing a player strips their participant rows and leaves their old
    matches with an empty side. Templates then asked for
    {% url 'player_detail' <empty> %}, which raises NoReverseMatch -- a 500
    on the match list for every user, permanently, caused by an ordinary
    admin deletion. Reproduced live before fixing.
    """

    def _match_then_delete_one_player(self):
        keeper = _player("Aurelio Keeper", username="keeper")
        doomed = _player("Bartholomew Doomed", username="doomed")
        client = _login(keeper.user)

        client.post(
            reverse("pingpong:match_add"),
            {
                "player1": keeper.pk,
                "player2": doomed.pk,
                "is_double": "False",
                "date_played": "2026-02-02T14:30",
                "match_type": "casual",
                "best_of": "5",
                "notes": "",
            },
        )
        match = Match.all_objects.latest("id")
        for number, (a, b) in enumerate([(11, 5), (11, 7), (11, 9)], start=1):
            client.post(
                reverse("pingpong:game_add", kwargs={"match_pk": match.pk}),
                {"game_number": number, "team1_score": a, "team2_score": b},
            )

        doomed.delete()
        match.refresh_from_db()
        assert list(match.side2_players) == [], "cascade should empty the side"
        return client, match

    def test_match_list_still_renders(self):
        client, _ = self._match_then_delete_one_player()
        resp = client.get(reverse("pingpong:match_list"))
        assert resp.status_code == 200

    def test_match_detail_still_renders(self):
        client, match = self._match_then_delete_one_player()
        resp = client.get(reverse("pingpong:match_detail", args=[match.pk]))
        assert resp.status_code == 200

    def test_player_detail_still_renders(self):
        client, _ = self._match_then_delete_one_player()
        keeper = Player.objects.get(name="Aurelio Keeper")
        resp = client.get(reverse("pingpong:player_detail", args=[keeper.pk]))
        assert resp.status_code == 200

    def test_the_match_is_still_listed_with_the_surviving_player(self):
        """Degrading must not cost the players who are still there. The row
        opens the match (KAN-179); that page links to the player."""
        client, match = self._match_then_delete_one_player()
        keeper = Player.objects.get(name="Aurelio Keeper")
        detail = reverse("pingpong:match_detail", args=[match.pk])
        body = client.get(reverse("pingpong:match_list")).content.decode()
        assert detail in body and "Aurelio Keeper" in body
        assert reverse("pingpong:player_detail", args=[keeper.pk]) in client.get(detail).content.decode()


# ---------------------------------------------------------------------------
# The between-games recorder: two friends, one phone, game scores only
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestBetweenGamesIntegration:
    def test_start_record_finish_confirm_rate(self):
        ann, bob = _player("Ann Ace", username="ann"), _player("Bob Block", username="bob")
        for player in (ann, bob):
            player.user.profile.email_verified = True
            player.user.profile.save()
        client = _login(ann.user)

        # 1. Start: the red option on Play, then only an opponent to choose.
        resp = client.post(reverse("pingpong:match_add") + "?mode=games", {
            "player2": bob.pk, "is_double": "False", "date_played": "2026-05-17T18:00",
            "match_type": "casual", "best_of": "3", "start_games": "1",
        })
        match = Match.all_objects.latest("id")
        assert resp.url == reverse("pingpong:match_games", args=[match.pk])
        assert client.get(resp.url).status_code == 200

        # 2. Each game is sent as the whole list on the last confirmed state.
        sync = reverse("pingpong:match_games_sync", args=[match.pk])
        base = {"rev": 0, "games": []}
        for scores in ([(11, 7)], [(11, 7), (9, 11)], [(11, 7), (9, 11), (12, 10)]):
            games = [
                {"number": n, "side1": a, "side2": b} for n, (a, b) in enumerate(scores, start=1)
            ]
            resp = client.post(sync, {
                "user_id": ann.user.pk,
                "base_rev": base["rev"], "base_games": base["games"],
                "games": games, "finish": len(scores) == 3,
            }, content_type="application/json")
            assert resp.status_code == 200
            base = resp.json()
        assert base["finished"] is True

        # 3. Finishing confirmed the recorder; the opponent confirms from theirs.
        assert base["redirect_url"] == reverse("pingpong:match_detail", args=[match.pk])
        assert match.confirmations.filter(pk=ann.pk).exists()
        match.refresh_from_db()
        assert match.winner_side == Side.ONE and not match.is_confirmed
        _login(bob.user).post(reverse("pingpong:match_confirm", args=[match.pk]))
        match.refresh_from_db()
        assert match.is_confirmed

        # 4. Rated once each.
        rated = RatingChange.objects.filter(match=match, rating__season=None)
        assert sorted(rated.values_list("player_id", flat=True)) == sorted([ann.pk, bob.pk])


# ---------------------------------------------------------------------------
# Achievements: earned, told and shown (KAN-181)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.usefixtures("seeded_achievements")
class TestAchievementUnlockedIntegration:
    def test_win_confirm_get_told_and_see_it_on_the_match_page(self):
        ann, bob = _player("Ann Ace", username="ann"), _player("Bob Block", username="bob")
        ann_phone, bob_phone = _login(ann.user), _login(bob.user)
        match = MatchFactory(player1=ann, player2=bob, best_of=3)
        page = reverse("pingpong:match_detail", args=[match.pk])

        with patch("pingpong.push.send_to_user", return_value=1) as send:
            # 1. Ann enters her first win and confirms it: nothing is promised yet.
            for number in (1, 2):
                ann_phone.post(
                    reverse("pingpong:game_add", kwargs={"match_pk": match.pk}),
                    {"game_number": number, "team1_score": 11, "team2_score": 5},
                )
            ann_phone.post(reverse("pingpong:match_confirm", args=[match.pk]))
            assert "Unlocked" not in ann_phone.get(page).content.decode()

            # 2. Bob agrees. One result message each; only Ann's mentions it.
            send.reset_mock()
            bob_phone.post(reverse("pingpong:match_confirm", args=[match.pk]))
        told = {c.args[0]: c.kwargs["body"] for c in send.call_args_list}
        assert send.call_count == 2
        assert "Unlocked: First Blood" in told[ann.user]
        assert "Unlocked" not in told[bob.user]

        # 3. Both see it on the match page, linked to Ann's achievements.
        link = reverse("pingpong:player_detail", args=[ann.pk])
        for phone in (ann_phone, bob_phone):
            body = phone.get(page).content.decode()
            assert "Unlocked" in body and "First Blood" in body
            assert f'href="{link}#achievements"' in body

        # 4. And Today tells Ann once more, not Bob.
        today = reverse("pingpong:dashboard")
        assert "You unlocked First Blood" in ann_phone.get(today).content.decode()
        assert "You unlocked" not in bob_phone.get(today).content.decode()


# ---------------------------------------------------------------------------
# Rematch: the same two players again, scored either way (KAN-120)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRematchIntegration:
    @pytest.fixture
    def pair(self):
        """Two verified players and the match Ann just won 2-0, unconfirmed."""
        ann, bob = _player("Ann Ace", username="ann"), _player("Bob Block", username="bob")
        first = MatchFactory(player1=ann, player2=bob, best_of=3, location=LocationFactory())
        GameFactory(match=first, game_number=1)
        GameFactory(match=first, game_number=2)
        return ann, bob, first

    @staticmethod
    def _record(client, user, match):
        """Bob wins 2-0 in the between-games recorder, sent on Finish."""
        resp = client.post(reverse("pingpong:match_games_sync", args=[match.pk]), {
            "user_id": user.pk, "base_rev": match.live_rev, "base_games": [],
            "games": [{"number": n, "side1": 7, "side2": 11} for n in (1, 2)],
            "finish": True,
        }, content_type="application/json")
        assert resp.status_code == 200

    @staticmethod
    def _score_live(client, user, match):
        """Pick the server, then Bob takes every point of two games."""
        def post(name, body):
            resp = client.post(
                reverse(f"pingpong:{name}", args=[match.pk]), body,
                content_type="application/json",
            )
            assert resp.status_code == 200

        post("live_start", {"initial_server": "team1", "seq": 1})
        for seq in range(2, 24):
            post("live_point", {"side": "team2", "seq": seq})

    @pytest.mark.parametrize("button, page, score", [
        ("games", "match_games", "_record"),
        ("live", "live_scoreboard", "_score_live"),
    ])
    def test_confirm_rematch_score_confirm_rate(self, pair, button, page, score):
        ann, bob, first = pair
        client, bobs = _login(ann.user), _login(bob.user)

        # 1. Both agree on the first match, which rates it.
        for phone in (client, bobs):
            phone.post(reverse("pingpong:match_confirm", args=[first.pk]))
        ann_before, bob_before = _all_time(ann, "singles"), _all_time(bob, "singles")
        assert ann_before > 1500 > bob_before

        # 2. The match page offers the button; pressing it opens the new match.
        url = reverse("pingpong:match_rematch", args=[first.pk])
        body = client.get(reverse("pingpong:match_detail", args=[first.pk])).content.decode()
        assert f'action="{url}"' in body and f'name="{button}"' in body
        resp = client.post(url, {button: "1"})
        match = Match.all_objects.get(rematch_of=first)
        assert resp.url == reverse(f"pingpong:{page}", args=[match.pk])
        assert client.get(resp.url).status_code == 200
        assert match.is_live == (button == "live")
        assert match.sides() == ([ann], [bob])
        assert (match.best_of, match.location) == (3, first.location)

        # 3. Bob wins it. Finishing confirms for Ann, whose phone it is.
        getattr(self, score)(client, ann.user, match)
        match.refresh_from_db()
        assert match.winner_side == Side.TWO and not match.is_live
        assert not match.is_confirmed
        assert not RatingChange.objects.filter(match=match).exists()

        # 4. Bob confirms, and the second match moves both ratings back.
        bobs.post(reverse("pingpong:match_confirm", args=[match.pk]))
        match.refresh_from_db()
        assert match.is_confirmed
        rated = RatingChange.objects.filter(match=match, rating__season=None)
        assert sorted(rated.values_list("player_id", flat=True)) == sorted([ann.pk, bob.pk])
        assert _all_time(ann, "singles") < ann_before
        assert _all_time(bob, "singles") > bob_before

        # 5. Today now offers the newest match, to both of them.
        for phone, theirs in ((client, (0, 2)), (bobs, (2, 0))):
            card = phone.get(reverse("pingpong:dashboard")).context["play_again"]
            assert card["match"] == match
            assert (card["my_score"], card["their_score"]) == theirs


# ---------------------------------------------------------------------------
# Flow 7: a season, from confirmed matches to the frozen archive (KAN-9)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSeasonLifecycleIntegration:
    """Matches confirmed through the views land in the season's ratings and
    leaderboard; the nightly job then freezes the table into the archive and
    the next season is already there."""

    @pytest.fixture(autouse=True)
    def _flags(self, settings):
        settings.FEATURE_FLAGS = {**settings.FEATURE_FLAGS, "clubs": True}

    def _member(self, club, name):
        player = _player(name, username=name.split()[0].lower())
        player.club = club
        player.save()
        ClubMembershipFactory(club=club, user=player.user)
        return player

    def _play_and_confirm(self, winner, loser, day):
        """Create, score and confirm a singles match entirely through the views."""
        client = _login(winner.user)
        resp = client.post(reverse("pingpong:match_add"), {
            "player1": winner.pk, "player2": loser.pk, "is_double": "False",
            "date_played": f"{day.isoformat()}T18:00", "location": "",
            "match_type": "casual", "best_of": "3", "notes": "",
        })
        assert resp.status_code == 302, resp.context and resp.context["form"].errors
        match = Match.all_objects.latest("id")
        for number in (1, 2):
            client.post(
                reverse("pingpong:game_add", kwargs={"match_pk": match.pk}),
                {"game_number": number, "team1_score": 11, "team2_score": 6},
            )
        for player in (winner, loser):
            _login(player.user).post(reverse("pingpong:match_confirm", args=[match.pk]))
        match.refresh_from_db()
        assert match.is_confirmed and match.winner_side == Side.ONE
        return match

    def test_confirm_rank_archive_and_roll_over(self):
        club = ClubFactory()
        season = SeasonFactory(
            club=club, name="Q1 2026", starts_on=date(2026, 1, 1), ends_on=date(2026, 3, 31)
        )
        ann = self._member(club, "Ann Ace")
        bob = self._member(club, "Bob Block")
        cat = self._member(club, "Cat Chop")

        # 1. Three results in the season, through the real pipeline.
        self._play_and_confirm(ann, bob, date(2026, 2, 1))
        self._play_and_confirm(ann, cat, date(2026, 2, 2))
        self._play_and_confirm(cat, bob, date(2026, 2, 3))

        # 2. The season's PlayerRating rows exist, one per player.
        rows = {
            r.player_id: r
            for r in PlayerRating.all_objects.filter(season=season, format="singles")
        }
        assert set(rows) == {ann.pk, bob.pk, cat.pk}
        assert rows[ann.pk].glicko_rating > rows[cat.pk].glicko_rating > rows[bob.pk].glicko_rating
        assert {r.matches for r in rows.values()} == {2}

        # 3. The seasons leaderboard ranks them.
        resp = _login(ann.user).get(
            reverse("pingpong:leaderboard"), {"season": season.pk, "format": "singles"}
        )
        assert resp.context["rating_scope"].season == season
        assert [row["player"].pk for row in resp.context["player_stats"]] == [ann.pk, cat.pk, bob.pk]

        # 4. The nightly job, run past the grace days, freezes and rolls over.
        mail.outbox.clear()
        after_grace = datetime(2026, 4, 10, 3, 15, tzinfo=dt_timezone.utc)
        with patch.object(season_rollover.timezone, "now", return_value=after_grace):
            call_command("run_scheduled_jobs", "--job", "season_rollover", stdout=StringIO())

        assert JobRun.objects.get(name="season_rollover").status == JobRun.Status.SUCCESS
        season.refresh_from_db()
        assert season.archived_at is not None
        standings = SeasonStanding.all_objects.filter(season=season)
        assert standings.count() == 3
        # Frozen from the season's Glicko rows; the RD shown is the stored one
        # grown by the idle days up to the freeze, so never smaller.
        for standing in standings:
            assert standing.rating_system == "glicko2"
            assert standing.rating == round(rows[standing.player_id].glicko_rating)
            assert standing.rd >= rows[standing.player_id].rd
        nxt = Season.all_objects.get(club=club, starts_on=date(2026, 4, 1))
        assert nxt.ends_on == date(2026, 6, 30) and nxt.archived_at is None

        # 5. The archive shows the frozen table.
        resp = _login(bob.user).get(reverse("pingpong:season_archive_detail", args=[season.pk]))
        assert resp.status_code == 200
        assert [(r.player_name, r.rank, r.wins, r.losses) for r in resp.context["standings"]] == [
            ("Ann Ace", 1, 2, 0), ("Cat Chop", 2, 1, 1), ("Bob Block", 3, 0, 2),
        ]
        body = resp.content.decode()
        table = body[body.index("<ol"):body.index("</ol>")]  # not the viewer's nav name
        assert table.index("Ann Ace") < table.index("Cat Chop") < table.index("Bob Block")

        # 6. Everyone verified heard where they finished (no push server: email).
        told = {m.to[0] for m in mail.outbox}
        assert {ann.user.email, bob.user.email, cat.user.email} <= told
