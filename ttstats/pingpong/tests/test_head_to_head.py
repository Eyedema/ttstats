"""The head-to-head page (KAN-176): which pair it opens on, and what it says.

Who may see and share which figures is `test_cache.py` (KAN-172); the
point-level comparison is `test_views.TestHeadToHeadPointComparison`.
"""

import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from pingpong.models import Match
from pingpong.player_hues import HUE_COUNT
from pingpong.views import recent_opponents

from .conftest import (
    ChampionshipFactory,
    ClubFactory,
    ClubMembershipFactory,
    GameFactory,
    MatchFactory,
    PlayerFactory,
    UserFactory,
    confirm_match,
)

URL = reverse("pingpong:head_to_head")
WIN = ((11, 5), (11, 9), (11, 7))


def member(name, **kwargs):
    player = PlayerFactory(with_user=True, name=name, **kwargs)
    player.user.profile.email_verified = True
    player.user.profile.save()
    return player


def play(side1, side2, *, days_ago=0, scores=WIN, **kwargs):
    """A finished, confirmed match; `scores` are side 1's games."""
    side1, side2 = ([s] if not isinstance(s, list) else s for s in (side1, side2))
    match = MatchFactory(
        team1_players=side1, team2_players=side2, is_double=len(side1) > 1,
        date_played=timezone.now() - timedelta(days=days_ago), **kwargs,
    )
    for number, (one, two) in enumerate(scores, start=1):
        GameFactory(match=match, game_number=number, team1_score=one, team2_score=two)
    confirm_match(match)
    match.refresh_from_db()
    assert match.is_confirmed and match.winner_side
    return match


def lost(scores=WIN):
    return [(two, one) for one, two in scores]


def text_of(response):
    main = re.search(r"<main.*?</main>", response.content.decode(), re.S).group()
    main = re.sub(r"<script.*?</script>", " ", main, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", main).split())


@pytest.fixture
def people(db):
    return tuple(member(name) for name in ("Ada", "Bob", "Cy", "Di"))


@pytest.fixture
def get(auth_client):
    def _get(viewer, one=None, two=None, **params):
        if one is not None:
            params["player1"] = getattr(one, "pk", one)
        if two is not None:
            params["player2"] = getattr(two, "pk", two)
        return auth_client(getattr(viewer, "user", viewer)).get(URL, params)

    return _get


class TestDefaultPair:
    def test_opens_on_the_most_recent_opponent_not_the_most_frequent(self, people, get):
        ada, bob, cy, _ = people
        for days in (9, 8, 7):
            play(ada, bob, days_ago=days)
        play(cy, ada, days_ago=1)

        response = get(ada)

        # Rendered at the plain address: a redirect is never saved offline.
        assert response.status_code == 200
        assert (response.context["player1"], response.context["player2"]) == (ada, cy)
        assert "Cy leads by 1" in text_of(response)

    def test_a_singles_opponent_beats_a_more_recent_doubles_one(self, people, get):
        ada, bob, cy, di = people
        play(ada, bob, days_ago=90)
        play([ada, bob], [cy, di], days_ago=1)

        assert get(ada).context["player2"] == bob

    def test_a_singles_opponent_is_found_behind_many_doubles(self, people, get):
        ada, bob, cy, di = people
        play(ada, bob, days_ago=90)
        for _ in range(41):
            play([ada, bob], [cy, di], days_ago=1)

        assert get(ada).context["player2"] == bob

    def test_a_doubles_opponent_when_there_is_no_singles_one(self, people, get):
        ada, bob, cy, di = people
        play([ada, bob], [cy, di])

        response = get(ada)

        assert response.context["player2"] in (cy, di)
        assert "No singles between you yet" in text_of(response)
        assert "doubles" in text_of(response)

    def test_an_unconfirmed_result_is_not_a_rivalry_yet(self, people, get):
        ada, bob, *_ = people
        match = MatchFactory(player1=ada, player2=bob)
        for number in (1, 2, 3):
            GameFactory(match=match, game_number=number)

        assert "No rival yet" in text_of(get(ada))

    def test_without_matches_an_empty_state_with_one_action_and_no_form(self, people, get):
        response = get(people[0])

        main = re.search(r"<main.*?</main>", response.content.decode(), re.S).group()
        assert "No rival yet" in main
        assert "<select" not in main
        assert re.findall(r'<a href="([^"]+)"', main) == [reverse("pingpong:play")]

    def test_staff_without_a_player_get_the_form_open(self, get, people):
        # base.html needs `user.player.pk` for a regular page; this is the
        # account that has none.
        staff = UserFactory(is_staff=True)
        staff.profile.email_verified = True
        staff.profile.save()

        response = get(staff)

        assert response.status_code == 200
        assert "<details open" in response.content.decode()
        assert "No rival yet" not in response.content.decode()

        ada, bob, *_ = people
        play(ada, bob)
        response = get(staff, ada, bob)
        assert "Ada leads by 1" in text_of(response)
        assert 'data-testid="rematch"' not in response.content.decode()

    def test_the_default_page_is_the_same_page_as_the_link_to_the_pair(self, people, get):
        ada, bob, *_ = people
        play(ada, bob)
        assert text_of(get(ada)) == text_of(get(ada, ada, bob))


class TestRecentOpponents:
    """The definition Today and this page share."""

    def test_todays_rivalries_still_count_doubles_and_stop_at_three(self, people, auth_client):
        ada, bob, cy, di = people
        play(ada, bob, days_ago=3)
        play([ada, bob], [cy, di], days_ago=2)
        play(ada, cy, days_ago=1, scores=lost())
        extra = member("Eve")
        play(ada, extra, days_ago=0)

        rows = auth_client(ada.user).get(reverse("pingpong:dashboard")).context["rivalries"]

        assert [r["player"].name for r in rows][:2] == ["Eve", "Cy"]
        assert len(rows) == 3
        cy_row = rows[1]
        assert (cy_row["wins"], cy_row["losses"], cy_row["played"]) == (1, 1, 2)
        assert cy_row["leading"] is False

    def test_singles_only_skips_doubles(self, people):
        ada, bob, cy, di = people
        play([ada, bob], [cy, di])
        play(ada, bob, days_ago=5)
        assert [r["player"] for r in recent_opponents(ada, singles_only=True)] == [bob]


class TestTheScore:
    def test_names_score_and_leader(self, people, get):
        ada, bob, *_ = people
        for days in (5, 4, 3):
            play(ada, bob, days_ago=days)
        play(bob, ada, days_ago=1)

        response = get(ada)
        text = text_of(response)

        assert re.search(r"A 3 – 1 B Ada Bob You lead by 2 4 singles", text)
        assert "doubles not counted" not in text

    @pytest.mark.parametrize("viewer,expected", [("bob", "Ada leads by 1"), ("ada", "You lead by 1")])
    def test_the_leader_is_named_for_the_reader(self, people, get, viewer, expected):
        ada, bob, *_ = people
        play(ada, bob)
        assert expected in text_of(get({"ada": ada, "bob": bob}[viewer], ada, bob))

    def test_a_level_record(self, people, get):
        ada, bob, *_ = people
        play(ada, bob, days_ago=2)
        play(bob, ada, days_ago=1)
        assert "Dead level" in text_of(get(ada))

    def test_one_match_does_not_repeat_its_score_as_a_fact(self, people, get):
        ada, bob, *_ = people
        play(ada, bob)
        response = get(ada)
        text = text_of(response)
        assert "1 singles match" in text
        assert "Last meeting" in text
        assert "Games won " not in text.replace("Games won by 2 points", "")
        assert "Biggest win" in text

    def test_says_when_doubles_are_left_out(self, people, get):
        ada, bob, cy, di = people
        play(ada, bob, days_ago=1)
        play([ada, cy], [bob, di])
        assert "1 singles match · doubles not counted" in text_of(get(ada))

    def test_a_match_nobody_has_won_is_not_counted(self, people, get):
        ada, bob, *_ = people
        play(ada, bob, days_ago=1)
        open_match = MatchFactory(player1=ada, player2=bob)
        Match.all_objects.filter(pk=open_match.pk).update(is_confirmed=True)
        assert get(ada).context["total_matches"] == 1


class TestMirror:
    def test_swapping_the_players_mirrors_every_fact(self, people, get):
        ada, bob, *_ = people
        play(ada, bob, days_ago=3, scores=((11, 1), (9, 11), (12, 10), (11, 6)))
        play(bob, ada, days_ago=2, scores=((11, 9), (11, 2), (11, 8)))
        play(ada, bob, days_ago=1)

        one, two = get(ada, ada, bob).context, get(ada, bob, ada).context

        assert len(one["facts"]) == 4
        assert [(f["label"], f["one"], f["two"]) for f in one["facts"]] == [
            (f["label"], f["two"], f["one"]) for f in two["facts"]
        ]
        assert [m.pk for m in one["recent"]] == [m.pk for m in two["recent"]]
        assert [m.player1_won for m in one["recent"]] == [
            not m.player1_won for m in two["recent"]
        ]
        assert one["lead"] == two["lead"] == 1
        assert one["leader"] == two["leader"] == ada
        assert [(b, a) for a, b in one["chart_data"]["games"]] == two["chart_data"]["games"]

    def test_the_facts_are_right(self, people, get):
        ada, bob, *_ = people
        play(ada, bob, days_ago=2, scores=((11, 1), (9, 11), (12, 10), (11, 6)))
        play(ada, bob, days_ago=1, scores=((11, 8), (11, 8), (11, 8)))

        facts = {f["label"]: (f["one"], f["two"]) for f in get(ada).context["facts"]}

        assert facts == {
            "Games won": (6, 1),
            "Games won by 2 points": (1, 1),
            "Biggest win": ("11–1", "11–9"),
            "Average points a game": ("10.9", "7.4"),
        }

    def test_a_fact_with_nothing_to_say_is_left_out(self, people, get):
        ada, bob, *_ = people
        for days in (1, 2):
            play(ada, bob, days_ago=days, scores=((11, 5),) * 3)
        facts = {f["label"]: (f["one"], f["two"]) for f in get(ada).context["facts"]}
        assert "Games won by 2 points" not in facts
        assert facts["Biggest win"] == ("11–5", "–")


class TestRecentForm:
    def test_the_last_ten_oldest_first(self, people, get):
        ada, bob, *_ = people
        played = [play(ada, bob, days_ago=days) for days in range(12, 0, -1)]
        response = get(ada)
        assert [m.pk for m in response.context["recent"]] == [m.pk for m in played[-10:]]
        assert "Last 10 meetings" in text_of(response)

    def test_each_meeting_says_who_won_in_words(self, people, get):
        ada, bob, *_ = people
        play(ada, bob, days_ago=3)
        play(ada, bob, days_ago=2, scores=lost())
        play(bob, ada, days_ago=1, scores=(*WIN[:2], (5, 11), WIN[2]))
        text = text_of(get(ada))
        assert "Ada won 3–0" in text
        assert "Bob won 3–0" in text
        assert "Bob won 3–1" in text
        assert "Bob won the last 2." in text

    def test_players_sharing_a_hue_are_told_apart_by_name(self, people, get):
        ada = people[0]
        twin = member("Twin", pk=ada.pk + HUE_COUNT)
        assert twin.hue_class == ada.hue_class
        play(twin, ada)
        text = text_of(get(ada))
        assert "Twin leads by 1" in text
        assert "Twin won 3–0" in text


class TestNoSharedSingles:
    def test_your_own_pair(self, people, get):
        ada, bob, *_ = people
        response = get(ada, ada, bob)
        text = text_of(response)
        assert "No singles between you yet" in text
        assert "data-prediction" in response.content.decode()
        assert "pointDiffChart" not in response.content.decode()
        assert "chart.umd" not in response.content.decode()
        assert "0 – 0" not in text

    def test_two_other_people_may_have_played_without_you_seeing_it(self, people, get):
        ada, bob, cy, _ = people
        play(ada, bob)
        text = text_of(get(cy, ada, bob))
        assert "No singles between them that you can see" in text
        assert "played each other yet" not in text

    def test_staff_who_see_everything_are_told_plainly(self, people, get):
        ada, bob, cy, _ = people
        cy.user.is_staff = True
        cy.user.save()
        assert "No singles between them yet" in text_of(get(cy, ada, bob))

    def test_a_partial_view_says_so(self, people, get):
        """An outsider sees a cup match but not the rest of the record."""
        ada, bob, cy, _ = people
        cup = ChampionshipFactory(with_entries=[[ada], [bob], [cy]])
        play(ada, bob, days_ago=2)
        visible = play(ada, bob, days_ago=1)
        Match.all_objects.filter(pk=visible.pk).update(championship=cup)
        assert "1 singles match you can see" in text_of(get(cy, ada, bob))
        assert "you can see" not in text_of(get(ada, ada, bob))


class TestRematch:
    def test_offered_for_the_newest_match_that_can_be_replayed(self, people, get):
        ada, bob, *_ = people
        older = play(ada, bob, days_ago=2)
        cup = play(ada, bob, days_ago=1)
        Match.all_objects.filter(pk=cup.pk).update(
            championship=ChampionshipFactory(with_entries=[[ada], [bob]])
        )
        body = get(ada).content.decode()
        assert reverse("pingpong:match_rematch", args=[older.pk]) in body
        assert body.count('data-testid="rematch"') == 1

    def test_not_offered_to_somebody_else(self, people, get):
        ada, bob, cy, _ = people
        cy.user.is_staff = True
        cy.user.save()
        play(ada, bob)
        response = get(cy, ada, bob)
        assert response.context["total_matches"] == 1
        assert 'data-testid="rematch"' not in response.content.decode()


class TestMatches:
    def test_ten_rows_and_the_rest_behind_a_disclosure(self, people, get):
        ada, bob, *_ = people
        for days in range(12):
            play(ada, bob, days_ago=days)
        body = get(ada).content.decode()
        assert "Show 2 older matches" in body
        assert body.count("data-match-row") == 12

    def test_the_rows_are_from_the_readers_side_or_nobodys(self, people, get):
        ada, bob, cy, _ = people
        play(ada, bob)
        assert "vs Ada" in text_of(get(bob, ada, bob))
        cy.user.is_staff = True
        cy.user.save()
        assert "Ada vs Bob" in text_of(get(cy, ada, bob))


class TestChangingPlayers:
    def test_my_other_opponents_are_one_tap_away_without_a_score(self, people, get):
        ada, bob, cy, di = people
        play(ada, cy, days_ago=5)
        play(ada, bob, days_ago=1)
        play([ada, bob], [cy, di])
        response = get(ada)
        assert [r["player"] for r in response.context["others"]] == [cy]
        body = response.content.decode()
        assert f'href="{URL}?player1={ada.pk}&amp;player2={cy.pk}"' in body
        assert re.search(r"Your other opponents Cy last played \d+ \w+", text_of(response))

    def test_the_form_is_a_get_form_with_the_pair_chosen(self, people, get):
        ada, bob, *_ = people
        play(ada, bob)
        body = get(ada).content.decode()
        form = re.search(r'<form method="get".*?</form>', body, re.S).group()
        assert f'action="{URL}"' in form
        for name, player in (("player1", ada), ("player2", bob)):
            select = re.search(rf'<select name="{name}".*?</select>', form, re.S).group()
            assert re.search(rf'<option value="{player.pk}" selected', select)
        assert "<details open" not in body

    def test_the_same_player_twice(self, people, get):
        ada, bob, *_ = people
        play(ada, bob)
        response = get(ada, ada, ada)
        text = text_of(response)
        assert response.status_code == 200
        assert "Pick two different players" in text
        assert "<details open" in response.content.decode()
        assert "total_matches" not in response.context

    def test_only_one_player_chosen(self, people, get):
        ada, bob, *_ = people
        response = get(ada, player1=str(bob.pk), player2="")
        assert response.status_code == 200
        assert "Pick two players" in text_of(response)
        assert re.search(rf'<option value="{bob.pk}" selected', response.content.decode())


    def test_a_date_from_another_year_says_which(self, people, get):
        ada, bob, cy, _ = people
        play(ada, cy, days_ago=800)
        play(ada, bob, days_ago=800 - 366)
        year = (timezone.now() - timedelta(days=800)).strftime("%y")
        text = text_of(get(ada))
        assert re.search(rf"last played \d+ \w+ {year}", text)
        assert re.search(r"\d+ \w+ \d\d vs Bob", text)


class TestWhoMayBeAsked:
    @pytest.mark.parametrize("bad", ["abc", "1.5", "-1", "999999", "9" * 40])
    @pytest.mark.parametrize("slot", ["player1", "player2"])
    def test_an_unknown_or_malformed_id_is_a_404(self, people, get, bad, slot):
        ada = people[0]
        params = {"player1": ada.pk, "player2": ada.pk, slot: bad}
        assert get(ada, **params).status_code == 404

    def test_another_clubs_player_is_a_404_and_never_an_option(self, settings, get):
        settings.FEATURE_FLAGS = {"clubs": True}
        mine, theirs = ClubFactory(), ClubFactory()
        ada, bob = member("Ada", club=mine), member("Bob", club=mine)
        stranger = member("Zz Stranger", club=theirs)
        for player, club in ((ada, mine), (bob, mine), (stranger, theirs)):
            ClubMembershipFactory(club=club, user=player.user)
        play(ada, bob, club=mine)
        # The same two met in the other club, more recently.
        Match.all_objects.filter(pk=play(ada, bob).pk).update(club=theirs)
        cache.clear()

        response = get(ada)
        assert response.context["player2"] == bob
        assert response.context["total_matches"] == 1
        assert "Zz Stranger" not in response.content.decode()
        assert get(ada, ada, stranger).status_code == 404


class TestQueries:
    @pytest.mark.parametrize("explicit", [False, True])
    def test_the_count_does_not_grow_with_meetings_or_opponents(self, people, get, explicit):
        ada, bob, cy, di = people

        def queries():
            cache.clear()
            with CaptureQueriesContext(connection) as context:
                response = get(ada, *((ada, bob) if explicit else ()))
            assert response.context["player2"] == bob
            return len(context.captured_queries)

        play(ada, cy, days_ago=30)
        play(ada, bob, days_ago=1)
        before = queries()
        for _ in range(14):
            play(ada, bob)
        play(ada, di, days_ago=20)
        assert queries() <= before

    def test_an_entry_cached_by_the_previous_version_is_recomputed(self, people, get):
        """A deploy meets blobs without the new figures, for up to 30 minutes."""
        from pingpong import cache_utils

        ada, bob, *_ = people
        play(ada, bob)
        cache.set(cache_utils.h2h_key(ada, bob), {
            "player1": ada, "player2": bob, "has_data": True,
            "has_2v2_matches": False, "total_matches": 7, "matches": [],
        }, 1800)
        assert get(ada).context["total_matches"] == 1
