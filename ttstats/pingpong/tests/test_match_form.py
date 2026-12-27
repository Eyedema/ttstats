"""The new-match and edit-match form: what is visible, folded and accepted (KAN-178).

What only a browser can answer (the fold, one tap, JavaScript off) is in
tests/e2e/match-form*.spec.js.
"""
import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from pingpong.models import Match

from .conftest import (
    GameFactory,
    LocationFactory,
    MatchFactory,
    PlayerFactory,
    UserFactory,
)

ADD = "pingpong:match_add"

pytestmark = pytest.mark.django_db


@pytest.fixture
def me():
    return PlayerFactory(with_user=True, name="Me Myself")


@pytest.fixture
def rival():
    return PlayerFactory(with_user=True, name="Rival Rita")


@pytest.fixture
def stranger():
    return PlayerFactory(with_user=True, name="Stranger Sam")


@pytest.fixture
def member(me, auth_client):
    return auth_client(me.user)


@pytest.fixture
def staff_client(auth_client):
    return auth_client(PlayerFactory(user=UserFactory(is_staff=True), name="Boss").user)


def _data(**overrides):
    return {
        "is_double": "False",
        "date_played": "2026-01-02T10:00",
        "location": "",
        "match_type": "casual",
        "best_of": "5",
        "notes": "",
        **overrides,
    }


def _html(client, query="", name=ADD, args=None):
    response = client.get(reverse(name, args=args) + query)
    assert response.status_code == 200
    return response.content.decode()


def _details(html):
    """(opening tag, summary text) of the folded section."""
    tag = re.search(r"<details[^>]*data-match-details[^>]*>", html).group(0)
    text = re.search(r"data-details-summary[^>]*>([^<]*)<", html).group(1)
    return tag, text.strip()


def _is_open(html):
    return bool(re.search(r"\sopen\b", _details(html)[0]))


def _sides(match):
    return [p.pk for p in match.side1_players], [p.pk for p in match.side2_players]


class TestPlayerOneIsMe:
    def test_a_member_sees_their_name_not_a_dropdown(self, member, me):
        html = _html(member)
        assert 'name="player1"' not in html
        you = re.search(r"data-you.*?</div>", html, re.S).group(0)
        assert me.name in you and "You" in you

    def test_staff_keep_the_full_field(self, staff_client, me):
        html = _html(staff_client)
        select = re.search(r'<select[^>]*name="player1".*?</select>', html, re.S).group(0)
        assert me.name in select
        assert "data-you" not in html

    @pytest.mark.parametrize("button", [None, "start_games", "start_live"])
    def test_a_member_cannot_record_a_match_for_others(
        self, member, me, rival, stranger, button
    ):
        """A posted player1 is ignored: the match is always the member's own."""
        data = _data(player1=stranger.pk, player2=rival.pk)
        if button:
            data[button] = "1"
        assert member.post(reverse(ADD), data).status_code == 302
        assert _sides(Match.all_objects.get()) == ([me.pk], [rival.pk])

    def test_nor_a_doubles_match(self, member, me, rival, stranger):
        partner = PlayerFactory()
        data = _data(is_double="True", player1=stranger.pk, player2=partner.pk,
                     player3=rival.pk, player4=PlayerFactory().pk)
        assert member.post(reverse(ADD), data).status_code == 302
        side1, side2 = _sides(Match.all_objects.get())
        assert set(side1) == {me.pk, partner.pk}
        assert stranger.pk not in side1 + side2

    def test_a_member_cannot_be_their_own_opponent(self, member, me, stranger):
        response = member.post(reverse(ADD), _data(player1=stranger.pk, player2=me.pk))
        assert "player2" in response.context["form"].errors
        assert not Match.all_objects.exists()

    def test_staff_can_record_for_others(self, staff_client, rival, stranger):
        staff_client.post(reverse(ADD), _data(player1=stranger.pk, player2=rival.pk))
        assert _sides(Match.all_objects.get()) == ([stranger.pk], [rival.pk])

    def test_live_validation_knows_who_player_one_is(self, member, rival, stranger):
        """The form never sends player1 for a member, so a complete doubles
        match was reported as one player short."""
        response = member.post(reverse("pingpong:match_validate"), _data(
            is_double="True", player2=rival.pk, player3=stranger.pk,
            player4=PlayerFactory().pk,
        ))
        assert 'role="alert"' not in response.content.decode()


class TestQueryStringOpponent:
    def test_it_beats_the_last_opponent(self, member, me, rival, stranger):
        MatchFactory(player1=me, player2=rival, best_of=7)
        form = member.get(
            reverse(ADD) + f"?mode=games&player2={stranger.pk}"
        ).context["form"]
        assert f'<option value="{stranger.pk}" selected>' in str(form["player2"])
        assert form["best_of"].value() == 7

    def test_after_doubles_it_opens_on_singles(self, member, me, rival, stranger):
        """In doubles player 2 is the partner; the link names an opponent."""
        MatchFactory(is_double=True, team1_players=[me, PlayerFactory()],
                     team2_players=[rival, PlayerFactory()])
        form = member.get(reverse(ADD) + f"?player2={stranger.pk}").context["form"]
        assert not form["is_double"].value()
        assert not form["player3"].value() and not form["player4"].value()

    def test_someone_not_on_offer_leaves_the_field_empty(self, member, me, rival):
        MatchFactory(player1=me, player2=rival)
        html = _html(member, f"?player2={me.pk}")
        select = re.search(r'<select[^>]*name="player2".*?</select>', html, re.S).group(0)
        assert not re.search(r'value="\d+" selected', select)

    @pytest.mark.parametrize("junk", ["x", "", "²", "-1"])
    def test_junk_is_ignored(self, member, me, rival, junk):
        MatchFactory(player1=me, player2=rival)
        form = member.get(
            reverse(ADD), {"player2": junk, "location": junk or "x"}
        ).context["form"]
        assert form["player2"].value() == rival.pk


class TestFoldedDetails:
    def test_the_summary_says_what_is_folded(self, member, me, rival):
        MatchFactory(player1=me, player2=rival, match_type="practice",
                     location=LocationFactory(name="The Garage"))
        html = _html(member, "?mode=games")
        assert not _is_open(html)
        assert re.fullmatch(r"Practice · today \d\d:\d\d · The Garage", _details(html)[1])

    def test_live_starts_now_too(self, member):
        """Play sends live scoring here: nobody types a date courtside."""
        response = member.get(reverse(ADD) + "?live=1")
        played = response.context["form"].initial["date_played"]
        assert abs(timezone.now() - played) < datetime.timedelta(minutes=2)
        assert not _is_open(response.content.decode())

    def test_a_missing_date_keeps_it_open(self, member):
        """Required and empty: folded, it would block the save unseen."""
        html = _html(member)
        assert _is_open(html)
        assert _details(html)[1] == "Casual · no date yet"

    @pytest.mark.parametrize("bad", [
        {"date_played": "nonsense"}, {"date_played": ""},
        {"match_type": "??"}, {"location": "99999"},
    ])
    def test_an_error_inside_opens_it(self, member, rival, bad):
        response = member.post(
            reverse(ADD) + "?mode=games", _data(player2=rival.pk, **bad)
        )
        html = response.content.decode()
        (field,) = bad
        assert field in response.context["form"].errors
        assert _is_open(html)
        for error in response.context["form"].errors[field]:
            assert error in html.replace("&#x27;", "'")

    def test_an_error_outside_leaves_it_folded(self, member):
        response = member.post(reverse(ADD) + "?mode=games", _data(player2=""))
        html = response.content.decode()
        assert not _is_open(html)
        year = "" if timezone.localdate().year == 2026 else " 2026"
        assert _details(html)[1] == f"Casual · Fri 2 Jan{year} 10:00"

    def test_the_server_judges_until_the_script_runs(self, member):
        """A browser cannot focus a field in closed <details>, so its own
        validation would refuse the save and show nothing. The script turns it
        back on together with the code that opens the section."""
        html = _html(member)
        form = re.search(r'<form method="post"[^>]*matches/validate[^>]*>', html).group(0)
        assert "novalidate" in form


class TestActions:
    @pytest.mark.parametrize("query, main", [
        ("?mode=games", "games"), ("?live=1", "live"), ("", "create"),
    ])
    def test_the_way_chosen_on_play_is_the_main_button(self, member, query, main):
        html = _html(member, query)
        keys = re.findall(r'aria-describedby="action-help-(\w+)"', html)
        assert keys[0] == main
        assert sorted(keys) == sorted({*keys})
        assert {"create", "games", "live"} <= set(keys)

    def test_the_main_button_survives_a_rejected_form(self, member):
        html = member.post(
            reverse(ADD) + "?live=1", _data(start_live="1", player2="")
        ).content.decode()
        assert re.search(r'aria-describedby="action-help-(\w+)"', html).group(1) == "live"


class TestDoublesWithoutJavaScript:
    def test_singles_hides_the_other_side(self, member):
        html = _html(member)
        assert re.search(r'class="[^"]*doubles-only hidden[^"]*"[^>]*data-doubles-players', html)

    @pytest.mark.parametrize("is_double", ["True", "False"])
    def test_a_rejected_form_shows_the_players_it_is_about(
        self, member, rival, stranger, is_double
    ):
        """Doubles one player short, or singles with one too many."""
        html = member.post(reverse(ADD), _data(
            is_double=is_double, player2=rival.pk, player3=stranger.pk,
        )).content.decode()
        assert 'role="alert"' in html
        block = re.search(r'class="([^"]*)"[^>]*data-doubles-players', html).group(1)
        assert "hidden" not in block.split()


class TestEditingAnUnfinishedMatch:
    @pytest.fixture
    def match(self, me, rival):
        return MatchFactory(player1=me, player2=rival, best_of=5,
                            location=LocationFactory(name="The Garage"))

    def test_players_are_shown_not_asked_again(self, member, match, me, rival):
        """The four pickers opened empty and whatever was chosen was dropped."""
        html = _html(member, name="pingpong:match_edit", args=[match.pk])
        assert me.name in html and rival.name in html
        for name in ("player1", "player2", "player3", "player4", "is_double"):
            assert f'name="{name}"' not in html
        assert _details(html)[1].endswith("· The Garage") and not _is_open(html)

    def test_it_saves_without_naming_the_players(self, member, match, me, rival):
        response = member.post(
            reverse("pingpong:match_edit", args=[match.pk]),
            {"best_of": "7", "match_type": "practice", "location": "",
             "date_played": "2026-01-02T10:00", "notes": "moved"},
        )
        assert response.status_code == 302
        saved = Match.all_objects.get(pk=match.pk)
        assert (saved.best_of, saved.match_type, saved.notes) == (7, "practice", "moved")
        assert _sides(saved) == ([me.pk], [rival.pk])

    def test_posted_players_change_nothing(self, member, match, me, rival, stranger):
        response = member.post(
            reverse("pingpong:match_edit", args=[match.pk]),
            _data(is_double="True", player1=stranger.pk, player2=rival.pk,
                  player3=PlayerFactory().pk, player4=PlayerFactory().pk),
        )
        assert response.status_code == 302
        saved = Match.all_objects.get(pk=match.pk)
        assert _sides(saved) == ([me.pk], [rival.pk]) and saved.is_double is False

    def test_an_invalid_date_opens_the_details(self, member, match):
        response = member.post(
            reverse("pingpong:match_edit", args=[match.pk]), _data(date_played="x")
        )
        assert response.status_code == 200
        assert _is_open(response.content.decode())

    def test_doubles_names_both_sides(self, member, me, rival, stranger):
        partner = PlayerFactory(name="Partner Pia")
        match = MatchFactory(is_double=True, team1_players=[me, partner],
                             team2_players=[rival, stranger])
        html = _html(member, name="pingpong:match_edit", args=[match.pk])
        assert match.side1_label in html and match.side2_label in html
        assert "Doubles" in html


class TestEditingAFinishedMatch:
    def test_only_place_and_notes_can_change(self, member, me, rival):
        match = MatchFactory(player1=me, player2=rival, best_of=3)
        for number in (1, 2):
            GameFactory(match=match, game_number=number, team1_score=11, team2_score=5)
        url = reverse("pingpong:match_edit", args=[match.pk])
        html = member.get(url).content.decode()
        names = set(re.findall(r'<(?:select|input|textarea)[^>]*name="(\w+)"', html))
        assert {"location", "notes"} <= names
        assert not names & {"best_of", "date_played", "match_type", "is_double", "player1"}

        member.post(url, {"location": "", "notes": "great", "best_of": "9"})
        saved = Match.all_objects.get(pk=match.pk)
        assert (saved.notes, saved.best_of) == ("great", 3)


def test_from_play_to_a_match_in_one_post(member, me, rival):
    """The happy path: what the opened form holds is enough to start."""
    MatchFactory(player1=me, player2=rival, best_of=7, match_type="practice")
    url = reverse(ADD) + "?mode=games"
    form = member.get(url).context["form"]
    data = {
        name: field.value() if field.value() is not None else ""
        for name, field in ((n, form[n]) for n in form.fields) if name != "player1"
    }
    data["date_played"] = form["date_played"].value().strftime("%Y-%m-%dT%H:%M")
    response = member.post(url, {**data, "start_games": "1"})
    match = Match.all_objects.latest("pk")
    assert response.url == reverse("pingpong:match_games", args=[match.pk])
    assert _sides(match) == ([me.pk], [rival.pk]) and match.best_of == 7
