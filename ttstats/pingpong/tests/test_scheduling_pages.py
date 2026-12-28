"""Scheduling a match, turning it into a played one, and typing a score (KAN-184).

What only a browser can answer (the fold, the theme, JavaScript off) is in
tests/e2e/scheduling*.spec.js.
"""
import re
from datetime import time, timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from pingpong.forms import GameForm, ScheduledMatchForm
from pingpong.models import Match, ScheduledMatch

from .conftest import (
    ChampionshipFactory,
    GameFactory,
    LocationFactory,
    MatchFactory,
    PlayerFactory,
    ScheduledMatchFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def me():
    return PlayerFactory(with_user=True, name="Me Myself")


@pytest.fixture
def rival():
    return PlayerFactory(with_user=True, name="Rival Rita")


@pytest.fixture
def member(me, auth_client):
    return auth_client(me.user)


@pytest.fixture
def staff(auth_client):
    return auth_client(PlayerFactory(user=UserFactory(is_staff=True), name="Boss").user)


@pytest.fixture
def planned(me, rival):
    return ScheduledMatchFactory(
        player1=rival, player2=me, scheduled_time=time(20, 30),
        location=LocationFactory(name="The Garage"),
    )


def _url(name, *args):
    return reverse(f"pingpong:{name}", args=args)


def _main(response):
    assert response.status_code == 200
    html = response.content.decode()
    return html[html.index("<main"):html.index("</main>")]


def _text(html):
    html = re.sub(r"<(script|style).*?</\1>", "", html, flags=re.S)
    return " ".join(strip_tags(html).split())


def _wrapper(html, field):
    """From a field's label to the end of its messages."""
    start = html.index(f'for="id_{field}"')
    end = html.find("<label", start)
    return html[start:end if end > 0 else None]


def _open(html):
    return bool(re.search(r"<details[^>]*\sopen\b", html))


class TestEveryPage:
    """The redesign's rules, on all five pages at once."""

    @pytest.fixture
    def pages(self, me, rival, planned):
        match = MatchFactory(player1=me, player2=rival)
        return {
            "schedule": _url("match_schedule"),
            "edit": _url("scheduled_match_edit", planned.pk),
            "convert": _url("scheduled_match_convert", planned.pk),
            "detail": _url("scheduled_match_detail", planned.pk),
            "game": _url("game_add", match.pk),
        }

    @pytest.mark.parametrize("name", ["schedule", "edit", "convert", "detail", "game"])
    def test_design_rules(self, member, pages, name):
        response = member.get(pages[name])
        main = _main(response)
        html = response.content.decode()
        assert re.search(r"<title>[^<]+ - TTStats</title>", html)
        assert "Table Tennis Tracker" not in html
        title = re.search(r'vt-title[^>]*>([^<]*)<', html).group(1)
        assert title != "TTStats"
        # The top bar says it; a heading repeating it is a second title.
        headings = [_text(h) for h in re.findall(r"<h\d.*?</h\d>", main, re.S)]
        assert title not in headings
        for old in ("rounded", "gradient", "shadow", "bg-muted", "bg-card"):
            assert not re.search(rf'class="[^"]*\b{old}', main), old
        assert len(re.findall(r'class="[^"]*\bbtn-paddle\b', main)) == 1

    def test_no_template_writes_its_own_options(self):
        from django.template.loader import get_template

        for name in ("form", "edit", "convert"):
            source = get_template(f"pingpong/scheduled_match_{name}.html").template.source
            assert "<option" not in source and "<select" not in source


class TestScheduling:
    def _post(self, client, rival, **overrides):
        return client.post(_url("match_schedule"), {
            "player2": rival.pk, "location": "", "notes": "",
            "scheduled_date": (timezone.localdate() + timedelta(days=3)).isoformat(),
            "scheduled_time": "20:30", **overrides,
        })

    def test_i_am_named_not_asked(self, member, me, rival):
        main = _main(member.get(_url("match_schedule")))
        assert 'name="player1"' not in main
        assert "Me Myself" in _text(main)
        assert 'name="player2"' in main

    def test_staff_choose_both(self, staff):
        main = _main(staff.get(_url("match_schedule")))
        assert 'name="player1"' in main and 'name="player2"' in main

    def test_opponent_date_time_and_place_come_before_the_button_and_notes_are_folded(
        self, member
    ):
        main = _main(member.get(_url("match_schedule")))
        order = [main.index(s) for s in (
            'name="player2"', 'name="scheduled_date"', 'name="scheduled_time"',
            'name="location"', "<details", 'name="notes"', 'type="submit"',
        )]
        assert order == sorted(order)
        assert not _open(main)

    def test_it_saves(self, member, me, rival):
        response = self._post(member, rival, notes="Bring balls")
        assert response.status_code == 302
        saved = ScheduledMatch.all_objects.get()
        assert [list(saved.side1_players), list(saved.side2_players)] == [[me], [rival]]

    def test_a_past_date_is_said_beside_the_date(self, member, rival):
        main = _main(self._post(member, rival, scheduled_date="2020-01-01", notes="Keep me"))
        assert "Scheduled date must be today or in the future!" in _wrapper(main, "scheduled_date")
        # Nothing typed is lost, and typed notes are not hidden.
        assert 'value="2020-01-01"' in main and 'value="20:30"' in main
        assert _open(main) and "Keep me" in main
        assert not ScheduledMatch.all_objects.exists()

    def test_the_same_player_twice_is_said_beside_the_opponent(self, rival):
        form = ScheduledMatchForm({
            "player1": rival.pk, "player2": rival.pk,
            "scheduled_date": timezone.localdate(), "scheduled_time": "10:00",
        })
        assert form.errors == {"player2": ["Player 1 and Player 2 must be different!"]}

    def test_a_missing_field_is_said_beside_it(self, member, rival):
        main = _main(self._post(member, rival, scheduled_time=""))
        assert "This field is required." in _wrapper(main, "scheduled_time")


class TestEditing:
    def test_it_names_the_match_and_keeps_its_time(self, member, planned):
        main = _main(member.get(_url("scheduled_match_edit", planned.pk)))
        assert "Rival Rita vs Me Myself" in _text(main)
        assert 'value="20:30"' in main

    def test_a_cup_match_goes_back_to_its_cup(self, member, me, rival):
        cup = ChampionshipFactory(created_by=me, name="Winter Cup")
        planned = ScheduledMatchFactory(
            player1=me, player2=rival, championship=cup, round_number=3
        )
        main = _main(member.get(_url("scheduled_match_edit", planned.pk)))
        assert "Round 3" in _text(main)
        assert main.count(f'href="{_url("championship_detail", cup.pk)}"') == 2

    def test_an_error_is_beside_its_field(self, member, planned):
        main = _main(member.post(
            _url("scheduled_match_edit", planned.pk),
            {"scheduled_date": "", "scheduled_time": "20:30", "location": ""},
        ))
        assert "This field is required." in _wrapper(main, "scheduled_date")


class TestDetail:
    def _get(self, client, planned, chance=(70, 30)):
        with patch("pingpong.ratings.win_probability", return_value=chance):
            return _main(client.get(_url("scheduled_match_detail", planned.pk)))

    def test_opponent_date_place_and_chance_from_my_side(self, member, me, rival, planned):
        main = self._get(member, planned)
        text = _text(main)
        when = planned.scheduled_date
        assert f"{when:%a} {when.day} {when:%b} {when.year}" in text
        assert "20:30" in text and "The Garage" in text
        assert "tomorrow" not in text.lower()
        assert text.index("Me Myself") < text.index("Rival Rita")
        assert text.index("30%") < text.index("70%")
        assert main.index(f"{me.hue_class} hue-bar") < main.rindex(f"{rival.hue_class} hue-fill")

    def test_no_chance_is_no_bar(self, member, planned):
        assert "data-win-chance" not in self._get(member, planned, (None, None))

    def test_the_one_action_is_the_result(self, member, planned):
        main = self._get(member, planned)
        assert _url("scheduled_match_convert", planned.pk) in main

    def test_doubles_links_all_four(self, member, me, rival):
        ann, bob = PlayerFactory(name="Ann"), PlayerFactory(name="Bob")
        planned = ScheduledMatchFactory(team1_players=[ann, rival], team2_players=[me, bob])
        main = self._get(member, planned)
        for player in (me, rival, ann, bob):
            assert main.count(f'href="{_url("player_detail", player.pk)}"') == 1

    def test_a_deleted_player_does_not_break_it(self, member, me, rival, planned):
        rival.delete()
        assert "Unknown player" in _text(self._get(member, planned))

    @pytest.mark.parametrize("confirmed, words", [
        (False, "Waiting for both sides to agree"), (True, "Agreed by both sides"),
    ])
    def test_once_played_it_leads_to_the_match(self, member, me, rival, planned, confirmed, words):
        for player in (me, rival):
            player.user.profile.email_verified = True
            player.user.profile.save()
        planned.match = MatchFactory(player1=me, player2=rival, confirmed=confirmed)
        planned.save()
        main = self._get(member, planned)
        assert words in _text(main)
        assert _url("match_detail", planned.match.pk) in main
        assert _url("scheduled_match_convert", planned.pk) not in main
        assert "data-win-chance" not in main

    def test_the_cup_it_belongs_to(self, member, me, rival):
        cup = ChampionshipFactory(created_by=me, name="Winter Cup")
        planned = ScheduledMatchFactory(
            player1=me, player2=rival, championship=cup, round_number=3
        )
        main = self._get(member, planned)
        assert "Winter Cup" in main and "Round 3" in main


class TestConverting:
    def _data(self, **overrides):
        return {
            "date_played": "2026-01-02T10:00", "location": "",
            "match_type": "casual", "best_of": "5", "notes": "", **overrides,
        }

    def test_players_are_shown_not_asked_again(self, member, planned):
        main = _main(member.get(_url("scheduled_match_convert", planned.pk)))
        assert "Rival Rita vs Me Myself" in _text(main) and "Singles" in _text(main)
        assert 'name="player' not in main and 'name="is_double"' not in main

    def test_a_member_saves_without_naming_the_players(self, member, me, rival, planned):
        response = member.post(_url("scheduled_match_convert", planned.pk), self._data())
        match = Match.all_objects.get()
        assert response.url == _url("match_detail", match.pk)
        assert [list(match.side1_players), list(match.side2_players)] == [[rival], [me]]

    def test_doubles_keeps_its_pairs(self, member, me, rival):
        ann, bob = PlayerFactory(name="Ann"), PlayerFactory(name="Bob")
        planned = ScheduledMatchFactory(team1_players=[me, ann], team2_players=[rival, bob])
        url = _url("scheduled_match_convert", planned.pk)
        assert "Doubles" in _text(_main(member.get(url)))
        assert member.post(url, self._data()).status_code == 302
        match = Match.all_objects.get()
        assert match.is_double
        assert set(match.side1_players) == {me, ann} and set(match.side2_players) == {rival, bob}

    def test_length_first_the_rest_folded_into_what_it_says(self, member, planned):
        response = member.get(_url("scheduled_match_convert", planned.pk))
        main = _main(response)
        assert main.index('name="best_of"') < main.index("<details") < main.index('name="date_played"')
        assert not _open(main)
        summary = re.search(r"data-details-summary[^>]*>([^<]*)<", main).group(1)
        assert re.fullmatch(r"Casual · .+ 20:30 · The Garage", summary)
        # Without the script a closed section must not block the save unseen.
        assert "novalidate" in re.search(r'<form method="post"[^>]*>', main).group(0)

    @pytest.mark.parametrize("bad", [{"date_played": ""}, {"match_type": "??"}])
    def test_an_error_inside_opens_it(self, member, planned, bad):
        response = member.post(_url("scheduled_match_convert", planned.pk), self._data(**bad))
        main = _main(response)
        (field,) = bad
        assert _open(main)
        (error,) = response.context["form"].errors[field]
        assert error in _wrapper(main, field)

    def test_a_player_who_is_gone_is_said_not_swallowed(self, member, rival, planned):
        """A member does not see the player fields, so neither their errors."""
        rival.delete()
        main = _main(member.post(_url("scheduled_match_convert", planned.pk), self._data()))
        assert "one of its players is no longer in the club" in main
        assert not Match.all_objects.exists()

    def test_staff_can_change_the_players(self, staff, planned):
        main = _main(staff.get(_url("scheduled_match_convert", planned.pk)))
        for name in ("player1", "player2", "player3", "player4", "is_double"):
            assert f'name="{name}"' in main

    def test_staff_see_what_doubles_still_needs(self, staff, me, rival, planned):
        main = _main(staff.post(
            _url("scheduled_match_convert", planned.pk),
            self._data(is_double="True", player1=rival.pk, player2=me.pk),
        ))
        assert "Four players are required for a doubles match!" in main
        for block in re.findall(r'class="([^"]*\bdoubles-only\b[^"]*)"', main):
            assert "hidden" not in block.split()


class TestTypingAScore:
    @pytest.fixture
    def match(self, me, rival):
        match = MatchFactory(player1=me, player2=rival, best_of=5)
        GameFactory(match=match, game_number=1, team1_score=11, team2_score=7)
        return match

    def _post(self, client, match, one, two, **extra):
        return client.post(_url("game_add", match.pk), {
            "game_number": 2, "team1_score": one, "team2_score": two, **extra,
        })

    def test_number_pads_named_after_the_players(self, member, match):
        main = _main(member.get(_url("game_add", match.pk)))
        for name, label in (("team1_score", "Me Myself"), ("team2_score", "Rival Rita")):
            field = re.search(rf'<input[^>]*name="{name}"[^>]*>', main).group(0)
            assert 'inputmode="numeric"' in field
            # An empty box: typing into a prefilled 0 could make 110.
            assert "value=" not in field
            assert label in _text(_wrapper(main, name)[:400])
        assert "Game 2" in _text(main) and "1–0" in _text(main)

    def test_an_impossible_score_stays_and_says_why(self, member, match):
        main = _main(self._post(member, match, 11, 10))
        assert "you must win by 2 points" in main
        assert 'value="11"' in main and 'value="10"' in main

    def test_a_zero_survives_an_error(self, member, match):
        main = _main(self._post(member, match, 5, 0))
        assert 'value="0"' in re.search(r'<input[^>]*name="team2_score"[^>]*>', main).group(0)

    def test_a_missing_score_is_said_beside_it(self, member, match):
        main = _main(self._post(member, match, 11, ""))
        assert "This field is required." in _wrapper(main, "team2_score")

    def test_a_game_already_recorded_is_said(self, member, match):
        """It is an error of the hidden game number, so it had nowhere to show."""
        GameFactory(match=match, game_number=2, team1_score=11, team2_score=7)
        assert "Game 2 is already recorded." in _main(self._post(member, match, 11, 5))

    def test_the_next_game_is_the_main_action(self, member, match):
        main = _main(member.get(_url("game_add", match.pk)))
        (button,) = re.findall(r"<button[^>]*btn-paddle[^>]*>", main)
        assert 'name="add_another"' in button

    def test_the_rules_are_unchanged(self):
        assert GameForm({"game_number": 1, "team1_score": 11, "team2_score": 0}).is_valid()
        assert not GameForm({"game_number": 1, "team1_score": "", "team2_score": 11}).is_valid()


def test_from_a_plan_to_a_first_score(member, me, rival):
    """The happy path across the pages."""
    member.post(_url("match_schedule"), {
        "player2": rival.pk, "scheduled_time": "20:30",
        "scheduled_date": timezone.localdate().isoformat(),
    })
    planned = ScheduledMatch.all_objects.get()
    member.post(_url("scheduled_match_convert", planned.pk), {
        "date_played": "2026-01-02T10:00", "match_type": "casual", "best_of": "3",
    })
    planned.refresh_from_db()
    member.post(_url("game_add", planned.match.pk), {
        "game_number": 1, "team1_score": 11, "team2_score": 4, "add_another": "1",
    })
    assert [(g.team1_score, g.team2_score) for g in planned.match.games.all()] == [(11, 4)]
