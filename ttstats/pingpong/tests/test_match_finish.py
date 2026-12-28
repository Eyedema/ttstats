"""The finish of a match on its page (KAN-182).

What the server decides: who is offered the sequence, that the page it sends is
already the final one, and the sentence about who was the favourite. That it
plays, and plays once, is `match-finish*.spec.js`.
"""
import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from pingpong import ratings
from pingpong.models import Match, RatingChange, Side

from .conftest import GameFactory, MatchFactory, PlayerFactory, confirm_match
from .test_views import _login_client, _verified_user_with_player

AGO = datetime.timedelta


def _verified_player(**kwargs):
    player = PlayerFactory(with_user=True, **kwargs)
    player.user.profile.email_verified = True
    player.user.profile.save()
    return player


def _finished(side1, side2, **kwargs):
    """Side 1 has just won 3-0 and nobody has confirmed."""
    match = MatchFactory(
        team1_players=side1, team2_players=side2, is_double=len(side1) > 1, **kwargs
    )
    for n in (1, 2, 3):
        GameFactory(match=match, game_number=n, team1_score=11, team2_score=5)
    match.refresh_from_db()
    return match


def _get(user, match):
    return _login_client(user).get(reverse("pingpong:match_detail", args=[match.pk]))


def _age(match, **fields):
    """Set timestamps past `auto_now`."""
    Match.all_objects.filter(pk=match.pk).update(**fields)


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


@pytest.mark.django_db
class TestWhoQualifies:
    def test_the_winner_and_the_loser_each_get_their_own(self):
        user, me = _verified_user_with_player()
        them = _verified_player()
        match = _finished([me], [them])

        won, lost = _get(user, match), _get(them.user, match)

        assert won.context["finish"] == "win"
        assert lost.context["finish"] == "loss"
        assert f'data-finish="win" data-match="{match.pk}"' in won.content.decode()
        assert f'data-finish="loss" data-match="{match.pk}"' in lost.content.decode()

    def test_every_player_of_a_doubles_match(self):
        players = [_verified_player() for _ in range(4)]
        match = _finished(players[:2], players[2:])

        assert [_get(p.user, match).context["finish"] for p in players] == [
            "win", "win", "loss", "loss",
        ]

    def test_a_confirmed_match_qualifies_too(self):
        user, me = _verified_user_with_player()
        match = _finished([me], [_verified_player()])
        confirm_match(match)

        assert _get(user, match).context["finish"] == "win"

    def test_staff_who_did_not_play_get_the_normal_page(self):
        umpire = _verified_player()
        umpire.user.is_staff = True
        umpire.user.save()
        match = _finished([_verified_player()], [_verified_player()])

        response = _get(umpire.user, match)

        assert response.status_code == 200
        assert response.context["finish"] is None
        html = response.content.decode()
        assert "data-finish" not in html
        assert "ttstats-finish" not in html
        assert "data-viewer-rating" not in html

    def test_staff_who_played_get_theirs(self):
        me = _verified_player()
        me.user.is_staff = True
        me.user.save()

        assert _get(me.user, _finished([me], [_verified_player()])).context["finish"] == "win"

    def test_somebody_else_does_not_see_the_match(self):
        user, _ = _verified_user_with_player()
        match = _finished([_verified_player()], [_verified_player()])

        assert _get(user, match).status_code == 404

    def test_not_before_somebody_wins(self):
        user, me = _verified_user_with_player()
        match = MatchFactory(player1=me, player2=_verified_player())
        GameFactory(match=match, game_number=1)

        assert _get(user, match).context["finish"] is None

    def test_not_for_a_match_finished_hours_ago(self):
        user, me = _verified_user_with_player()
        match = _finished([me], [_verified_player()])
        _age(match, updated_at=timezone.now() - AGO(hours=3))

        assert _get(user, match).context["finish"] is None

    def test_not_for_an_old_match_somebody_edits_today(self):
        """Saving a note moves `updated_at`; the day it was played does not."""
        user, me = _verified_user_with_player()
        match = _finished(
            [me], [_verified_player()], date_played=timezone.now() - AGO(days=3)
        )
        match.notes = "What a rally."
        match.save()

        assert _get(user, match).context["finish"] is None

    def test_a_match_created_this_morning_and_finished_now_qualifies(self):
        user, me = _verified_user_with_player()
        match = _finished(
            [me], [_verified_player()], date_played=timezone.now() - AGO(hours=9)
        )

        assert _get(user, match).context["finish"] == "win"


@pytest.mark.django_db
class TestTheFinalStateIsInTheHtml:
    def test_the_rating_is_the_new_one(self):
        user, me = _verified_user_with_player()
        match = _finished([me], [_verified_player()])
        confirm_match(match)
        change = RatingChange.objects.get(match=match, player=me)

        html = _get(user, match).content.decode()

        new = round(change.glicko_new_rating)
        old = new - change.glicko_change
        assert f'<span aria-hidden="true" data-rating-count data-from="{old}">{new}</span>' in html
        assert f'<span class="sr-only">{new}</span>' in html
        assert "Your rating" in html
        assert "Your rating if agreed" not in html

    def test_a_waiting_match_never_calls_the_rating_final(self):
        user, me = _verified_user_with_player()
        match = _finished([me], [_verified_player()])

        response = _get(user, match)

        assert "Your rating if agreed" in response.content.decode()
        assert "Ratings have been updated" not in response.content.decode()

    def test_the_waiting_rating_is_the_one_confirming_writes(self):
        user, me = _verified_user_with_player()
        match = _finished([me], [_verified_player()])

        before = _get(user, match).context["viewer_rating"]
        confirm_match(match)
        after = _get(user, match).context["viewer_rating"]

        assert (before["old"], before["new"]) == (after["old"], after["new"])
        assert (before["pending"], after["pending"]) == (True, False)
        assert before["new"] > before["old"]

    def test_the_figures_on_the_page_add_up(self):
        user, me = _verified_user_with_player()
        response = _get(user, _finished([me], [_verified_player()]))

        rating = response.context["viewer_rating"]
        assert rating["new"] - rating["old"] == response.context["side1_delta"]

    def test_nothing_is_hidden_and_the_class_is_not_there(self):
        user, me = _verified_user_with_player()
        html = _get(user, _finished([me], [_verified_player()])).content.decode()
        page = html[html.index('data-finish="win"'):html.index("Edit this match")]
        markup = re.sub(r"<(script|style)\b.*?</\1>", "", page, flags=re.S)

        assert "is-finishing" not in markup
        assert "opacity" not in markup
        assert " hidden" not in markup

    def test_an_old_match_keeps_the_rating_line_without_the_script(self):
        user, me = _verified_user_with_player()
        match = _finished([me], [_verified_player()])
        _age(match, updated_at=timezone.now() - AGO(days=1))

        html = _get(user, match).content.decode()

        assert "data-viewer-rating" in html
        assert "is-finishing" not in html


class TestFavouriteSentence:
    @pytest.mark.parametrize("pct, plural, sentence", [
        (75, False, "The winner was a 75% favourite."),
        (75, True, "The winners were 75% favourites."),
        (25, False, "An upset: they had a 25% chance."),
        (25, True, "An upset: they had a 25% chance."),
        (50, False, "It was an even match going in."),
        (50, True, "It was an even match going in."),
        (51, False, "The winner was a 51% favourite."),
        (49, False, "An upset: they had a 49% chance."),
        # "an" before a vowel sound.
        (80, False, "The winner was an 80% favourite."),
        (8, False, "An upset: they had an 8% chance."),
        (11, True, "An upset: they had an 11% chance."),
        (18, False, "An upset: they had an 18% chance."),
        # Whoever won had a chance, and nobody is certain.
        (0, False, "An upset: they had a 1% chance."),
        (100, False, "The winner was a 99% favourite."),
        (None, False, ""),
    ])
    def test_wording(self, pct, plural, sentence):
        assert ratings.favourite_sentence(pct, plural=plural) == sentence


@pytest.mark.django_db
class TestFavouriteOnThePage:
    @pytest.mark.parametrize("double", [False, True])
    @pytest.mark.parametrize("winner", [Side.ONE, Side.TWO])
    @pytest.mark.parametrize("winner_pct", [25, 50, 75])
    @pytest.mark.parametrize("confirmed", [False, True])
    def test_it_is_about_the_side_that_won(
        self, monkeypatch, double, winner, winner_pct, confirmed
    ):
        user, me = _verified_user_with_player()
        size = 2 if double else 1
        side1 = [me, *(_verified_player() for _ in range(size - 1))]
        side2 = [_verified_player() for _ in range(size)]
        match = MatchFactory(team1_players=side1, team2_players=side2, is_double=double)
        for n in (1, 2, 3):
            one, two = (11, 5) if winner == Side.ONE else (5, 11)
            GameFactory(match=match, game_number=n, team1_score=one, team2_score=two)
        if confirmed:
            confirm_match(match)
        pcts = (winner_pct, 100 - winner_pct)
        monkeypatch.setattr(
            ratings, "win_probability",
            lambda *a, **k: pcts if winner == Side.ONE else pcts[::-1],
        )

        text = _text(_get(user, match).content.decode())

        assert ratings.favourite_sentence(winner_pct, plural=double) in text
        assert "telling people" not in text

    def test_side_one_at_zero_percent_is_still_a_figure(self, monkeypatch):
        user, me = _verified_user_with_player()
        match = _finished([me], [_verified_player()])
        monkeypatch.setattr(ratings, "win_probability", lambda *a, **k: (0, 100))

        assert "An upset: they had a 1% chance." in _text(_get(user, match).content.decode())
