"""The Cups list and the championship page (KAN-180): what each person sees.

`test_championship*.py` own the rules (points, schedule, registration); this
file owns the presentation: order, wording, the one action per role, links
that lead somewhere, and the number of queries.
"""
import re
from datetime import date, timedelta

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from pingpong.models import Championship, Match, MatchConfirmation, ScheduledMatch, Side

from .conftest import (
    ChampionshipFactory,
    GameFactory,
    MatchFactory,
    PlayerFactory,
    UserFactory,
    confirm_match,
)

Status = Championship.Status
LIST = "pingpong:championship_list"

pytestmark = pytest.mark.django_db


def member(**kwargs):
    player = PlayerFactory(with_user=True, **kwargs)
    player.user.profile.email_verified = True
    player.user.profile.save()
    return player


def staff_member():
    player = member()
    player.user.is_staff = True
    player.user.save()
    return player


def cup(entries, status=Status.REGISTRATION, **kwargs):
    championship = ChampionshipFactory(with_entries=entries, status=status, **kwargs)
    if status in (Status.SCHEDULED, Status.IN_PROGRESS, Status.COMPLETED):
        championship.generate_schedule()
    return championship


def fixtures(championship):
    return list(
        ScheduledMatch.all_objects.filter(championship=championship).order_by(
            "scheduled_date", "scheduled_time", "pk"
        )
    )


def play(fixture, winner=Side.ONE, confirm=True):
    """Record a 2-0 for ``winner`` the way converting a fixture does."""
    match = MatchFactory(
        team1_players=list(fixture.side1_players),
        team2_players=list(fixture.side2_players),
        championship=fixture.championship,
        is_double=fixture.side1_players.count() > 1,
        best_of=3,
    )
    for number in (1, 2):
        scores = (11, 5) if winner == Side.ONE else (5, 11)
        GameFactory(match=match, game_number=number, team1_score=scores[0], team2_score=scores[1])
    if confirm:
        confirm_match(match)
    fixture.match = match
    fixture.save()
    match.refresh_from_db()
    return match


def client_for(player):
    client = Client()
    client.force_login(player.user)
    return client


def text(html):
    """The words of the page's <main>, without tags, on one line."""
    main = re.search(r"<main.*?</main>", html, re.S).group(0)
    return " ".join(re.sub(r"<[^>]+>", " ", main).split())


def main_html(html):
    return re.search(r"<main.*?</main>", html, re.S).group(0)


def listed(player, query=""):
    return client_for(player).get(reverse(LIST) + query).content.decode()


def page(player, championship):
    response = client_for(player).get(championship_url(championship))
    assert response.status_code == 200
    return response.content.decode()


def championship_url(championship, name="championship_detail"):
    return reverse(f"pingpong:{name}", args=[championship.pk])


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------

class TestListOrder:
    def test_yours_first_then_open_then_the_rest_then_past(self):
        me, *others = [member() for _ in range(4)]
        entries = [[p] for p in others]
        later = date.today() + timedelta(days=60)
        # Created, and dated, so that the old order (latest start first) is wrong.
        cup(entries, Status.COMPLETED, name="Past Cup", start_date=later)
        cup(entries, Status.CANCELLED, name="Dropped Cup", start_date=later)
        cup(entries, Status.SCHEDULED, name="Upcoming Cup", start_date=later)
        cup(entries, Status.IN_PROGRESS, name="Their Cup", start_date=later)
        cup(entries, name="Open Cup")
        cup([[me], *entries[:2]], Status.IN_PROGRESS, name="My Cup",
            start_date=date.today() - timedelta(days=30))

        html = listed(me)
        words = text(html)

        order = [words.index(n) for n in (
            "My Cup", "Open Cup", "Their Cup", "Upcoming Cup", "Past Cup",
        )]
        assert order == sorted(order)
        assert re.findall(r"<h2[^>]*>(.*?)</h2>", main_html(html)) == [
            "You’re playing", "Open for registration", "Running", "Upcoming", "Past",
        ]

    def test_the_order_holds_across_pages(self):
        me, other = member(), member()
        for _ in range(10):
            cup([[other]], start_date=date.today() + timedelta(days=90))
        cup([[me], [other]], Status.IN_PROGRESS, name="My Cup",
            start_date=date.today() - timedelta(days=90))

        assert "My Cup" in listed(me)
        assert "My Cup" not in listed(me, "?page=2")

    def test_a_deadline_gone_by_is_not_open(self):
        me = member()
        cup([], name="Late Cup", registration_deadline=date.today() - timedelta(days=1))
        words = text(listed(me))
        assert "Open for registration" not in words
        assert "Registration closed" in words

    def test_registration_open_includes_today(self):
        me = member()
        cup([], registration_deadline=date.today())
        assert "Open for registration" in text(listed(me))


class TestListRow:
    def test_your_position_and_next_match(self):
        me, bob, cy = member(), member(name="Bob"), member(name="Cy")
        championship = cup([[me], [bob], [cy]], Status.IN_PROGRESS)
        mine = [f for f in fixtures(championship) if me in f.side1_players or me in f.side2_players]
        play(mine[0], winner=Side.ONE if me in mine[0].side1_players else Side.TWO)
        rival = (set(mine[1].side1_players) | set(mine[1].side2_players)) - {me}

        words = text(listed(me))

        assert "You’re 1st of 3" in words
        assert f"Next vs {rival.pop().name}" in words

    def test_before_the_first_result_there_is_no_position(self):
        me, bob = member(), member(name="Bob")
        cup([[me], [bob]], Status.SCHEDULED)
        words = text(listed(me))
        assert "You’re 1st" not in words
        assert "Next vs Bob" in words

    def test_a_finished_cup_names_its_winner_in_their_hue(self):
        me, bob = member(), member(name="Bob")
        championship = cup([[me], [bob]], Status.COMPLETED)
        for fixture in fixtures(championship):
            play(fixture, winner=Side.ONE if bob in fixture.side1_players else Side.TWO)
        html = main_html(listed(me))
        assert "Won by" in html and "Bob" in html
        assert f"{bob.hue_class} hue-bar" in html

    def test_a_cancelled_cup_says_so_and_has_no_winner(self):
        me, bob = member(), member()
        cup([[me], [bob]], Status.CANCELLED)
        words = text(listed(me))
        assert "Cancelled" in words
        assert "Won by" not in words

    def test_each_cup_is_one_link(self):
        me = member()
        championship = cup([[me]])
        html = main_html(listed(me))
        assert html.count(championship_url(championship)) == 1

    def test_doubles_counts_teams(self):
        me, a, b, c = [member() for _ in range(4)]
        cup([[me, a], [b, c]], Status.SCHEDULED, championship_type="doubles")
        assert "2 teams" in text(listed(me))

    def test_an_open_cup_counts_the_places(self):
        me = member()
        cup([[member()]], max_participants=8, name="Roomy")
        assert "Registration open · 1 of 8 players" in text(listed(me))
        cup([[member()]], max_participants=1, name="Tight")
        assert "Registration full · 1 of 1 players" in text(listed(me))

    def test_one_create_action_even_when_empty(self):
        html = main_html(listed(member()))
        assert "No cups yet" in html
        assert html.count(reverse("pingpong:championship_create")) == 1


class TestListFilters:
    def _names(self, me, query):
        words = text(listed(me, query))
        return {n for n in ("Open Cup", "Set Cup", "Live Cup", "Done Cup", "Off Cup") if n in words}

    @pytest.fixture
    def me(self):
        me, bob = member(), member()
        cup([[bob]], name="Open Cup")
        cup([[me], [bob]], Status.SCHEDULED, name="Set Cup")
        cup([[me], [bob]], Status.IN_PROGRESS, name="Live Cup", is_public=False)
        cup([[bob]], Status.COMPLETED, name="Done Cup")
        cup([[bob]], Status.CANCELLED, name="Off Cup")
        return me

    @pytest.mark.parametrize("query, names", [
        ("", {"Open Cup", "Set Cup", "Live Cup", "Done Cup", "Off Cup"}),
        ("?status=all&participation=all", {"Open Cup", "Set Cup", "Live Cup", "Done Cup", "Off Cup"}),
        ("?status=upcoming", {"Open Cup", "Set Cup"}),
        ("?status=in_progress", {"Live Cup"}),
        ("?status=past", {"Done Cup", "Off Cup"}),
        ("?status=registration", {"Open Cup"}),
        ("?status=scheduled", {"Set Cup"}),
        ("?status=completed", {"Done Cup"}),
        ("?status=cancelled", {"Off Cup"}),
        ("?participation=my_championships", {"Set Cup", "Live Cup"}),
        ("?status=upcoming&participation=my_championships", {"Set Cup"}),
        ("?participation=public", {"Open Cup", "Set Cup", "Done Cup", "Off Cup"}),
    ])
    def test_existing_links_keep_working(self, me, query, names):
        assert self._names(me, query) == names

    @pytest.mark.parametrize("status", ["all", "upcoming", "past", "registration", "cancelled"])
    def test_the_form_shows_the_filter_in_use(self, me, status):
        form = client_for(me).get(
            reverse(LIST), {"status": status, "participation": "public"}
        ).content.decode()
        assert re.search(rf'<option value="{status}" selected>', form)
        assert '<option value="public" selected>' in form

    def test_an_unknown_value_falls_back_to_all(self, me):
        html = listed(me, "?status=%22%3E%3Cb%3E&participation=nope")
        assert "Live Cup" in html
        assert '<option value="all" selected>' in html
        assert '"><b>' not in html

    def test_it_submits_without_javascript(self, me):
        html = main_html(listed(me))
        assert 'method="get"' in html
        assert re.search(r"<noscript>.*?type=\"submit\".*?</noscript>", html, re.S)
        assert "onchange" not in html

    def test_nothing_matching_says_so(self, me):
        words = text(listed(me, "?status=cancelled&participation=my_championships"))
        assert "No cups here" in words

    def test_paging_keeps_the_filters(self):
        me = member()
        for _ in range(11):
            cup([[me]])
        html = main_html(listed(me, "?status=upcoming&participation=my_championships"))
        assert "status=upcoming&amp;participation=my_championships&amp;page=2" in html
        assert "Page 1 of 2" in text(listed(me))


# ---------------------------------------------------------------------------
# The championship page: what you can do
# ---------------------------------------------------------------------------

def actions(player, championship):
    html = main_html(page(player, championship))
    return {
        name
        for name, url in (
            ("register", championship_url(championship, "championship_register")),
            ("leave", championship_url(championship, "championship_unregister")),
            ("start", championship_url(championship, "championship_start")),
            ("edit", championship_url(championship, "championship_edit")),
        )
        if f'"{url}"' in html
    }


@pytest.mark.parametrize("kind, size", [("singles", 1), ("doubles", 2)])
class TestActionsPerRole:
    """Every status, for the creator, an entrant, a visitor and staff."""

    @pytest.fixture
    def people(self, size):
        def side():
            return [member() for _ in range(size)]
        entrant = side()
        return {
            "creator": member(), "entrant": entrant[0], "visitor": member(),
            "staff": staff_member(), "entries": [entrant, side()],
        }

    def _cup(self, people, kind, status, **kwargs):
        return cup(people["entries"], status, created_by=people["creator"],
                   championship_type=kind, **kwargs)

    def test_registration_open(self, people, kind, size):
        championship = self._cup(people, kind, Status.REGISTRATION)
        assert actions(people["creator"], championship) == {"register", "start", "edit"}
        assert actions(people["entrant"], championship) == {"leave"}
        assert actions(people["visitor"], championship) == {"register"}
        assert actions(people["staff"], championship) == {"register", "start", "edit"}

    def test_full(self, people, kind, size):
        championship = self._cup(people, kind, Status.REGISTRATION, max_participants=2)
        assert actions(people["visitor"], championship) == set()
        assert "This cup is full" in text(page(people["visitor"], championship))
        assert actions(people["entrant"], championship) == {"leave"}
        assert "This cup is full" not in text(page(people["entrant"], championship))
        assert actions(people["creator"], championship) == {"start", "edit"}

    def test_registration_closed_by_its_deadline(self, people, kind, size):
        championship = self._cup(
            people, kind, Status.REGISTRATION,
            registration_deadline=date.today() - timedelta(days=1),
        )
        assert actions(people["visitor"], championship) == set()
        assert "Registration closed" in text(page(people["visitor"], championship))
        assert actions(people["entrant"], championship) == {"leave"}

    @pytest.mark.parametrize("status, words", [
        (Status.SCHEDULED, "Not started yet"),
        (Status.IN_PROGRESS, "Running"),
        (Status.COMPLETED, "Finished"),
        (Status.CANCELLED, "Cancelled"),
    ])
    @pytest.mark.parametrize("public", [True, False])
    def test_after_registration_only_edit_is_left(self, people, kind, size, status, words, public):
        championship = self._cup(people, kind, status, is_public=public)
        assert actions(people["creator"], championship) == {"edit"}
        assert actions(people["staff"], championship) == {"edit"}
        assert actions(people["entrant"], championship) == set()
        assert words in text(page(people["entrant"], championship))
        visitor = client_for(people["visitor"]).get(championship_url(championship))
        assert visitor.status_code == (200 if public else 404)

    def test_every_action_is_a_post_with_a_token(self, people, kind, size):
        championship = self._cup(people, kind, Status.REGISTRATION)
        for role in ("creator", "entrant"):
            forms = re.findall(r"<form.*?</form>", main_html(page(people[role], championship)), re.S)
            assert forms
            for form in forms:
                assert 'method="post"' in form
                assert "csrfmiddlewaretoken" in form


class TestRegistration:
    def test_start_needs_two_entries(self):
        creator = member()
        championship = cup([[member()]], created_by=creator)
        assert "start" not in actions(creator, championship)

    def test_the_register_anchor_is_there_while_registration_is_open(self):
        assert 'id="register"' in page(member(), cup([]))
        assert 'id="register"' not in page(member(), cup([], Status.CANCELLED))

    def test_doubles_picks_a_partner_from_a_rendered_field(self):
        me, taken, taken_too, free = member(), member(name="Taken"), member(), member(name="Free")
        championship = cup([[taken, taken_too]], championship_type="doubles")
        html = main_html(page(me, championship))
        select = re.search(r"<select.*?</select>", html, re.S).group(0)
        assert 'name="partner"' in select and "required" in select
        assert f'<option value="{free.pk}">' in select
        assert f'value="{taken.pk}"' not in select
        assert f'value="{me.pk}"' not in select

    def test_an_htmx_answer_carries_the_message_inside_the_swapped_part(self):
        """base.html prints the messages outside #cup, which htmx throws away."""
        me = member()
        championship = cup([])
        client = client_for(me)
        response = client.post(
            championship_url(championship, "championship_register"),
            follow=True, headers={"HX-Request": "true"},
        )
        html = response.content.decode()
        swapped = html[html.index('id="cup"'):]
        assert "Successfully registered" in swapped
        assert championship_url(championship, "championship_unregister") in swapped
        assert not list(get_messages(client.get(championship_url(championship)).wsgi_request))

    def test_messages_do_not_pile_up_from_one_swap_to_the_next(self):
        me = member()
        championship = cup([])
        client = client_for(me)
        for name, said in 2 * [
            ("championship_register", "Successfully registered"),
            ("championship_unregister", "Successfully unregistered"),
        ]:
            html = client.post(
                championship_url(championship, name), follow=True,
                headers={"HX-Request": "true"},
            ).content.decode()
            swapped = html[html.index('id="cup"'):]
            assert swapped.count("Successfully") == 1 and said in swapped

    def test_a_full_page_shows_the_message_once(self):
        me = member()
        championship = cup([])
        html = client_for(me).post(
            championship_url(championship, "championship_register"), follow=True
        ).content.decode()
        assert html.count("Successfully registered") == 1


# ---------------------------------------------------------------------------
# The championship page: running and finished
# ---------------------------------------------------------------------------

class TestRunning:
    def test_progress_counts_matches_with_a_winner(self):
        me, bob, cy = member(), member(), member()
        championship = cup([[me], [bob], [cy]], Status.IN_PROGRESS)
        first, second, third, *_ = fixtures(championship)
        play(first)
        play(second, confirm=False)
        started = MatchFactory(
            team1_players=list(third.side1_players), team2_players=list(third.side2_players),
            championship=championship,
        )
        third.match = started
        third.save()

        words = text(page(me, championship))

        assert "2 of 6 played" in words
        assert "1 result is waiting to be confirmed" in words

    def test_your_next_match_comes_with_record_result(self):
        me, bob = member(), member(name="Bob")
        championship = cup([[me], [bob]], Status.SCHEDULED)
        first, second = fixtures(championship)
        play(first)
        html = main_html(page(me, championship))
        card = re.search(r"<section[^>]*data-next-match.*?</section>", html, re.S).group(0)
        assert "vs Bob" in card
        assert reverse("pingpong:scheduled_match_convert", args=[second.pk]) in card

    def test_record_result_only_for_who_may_record_it(self):
        """The convert page sends everyone else away with an error."""
        me, bob, visitor, creator = member(), member(), member(), member()
        championship = cup([[me], [bob]], Status.SCHEDULED, created_by=creator)
        fixture = fixtures(championship)[0]
        record = reverse("pingpong:scheduled_match_convert", args=[fixture.pk])
        edit = reverse("pingpong:scheduled_match_edit", args=[fixture.pk])
        for player, may_record, may_edit in (
            (me, True, False), (visitor, False, False),
            (creator, False, True), (staff_member(), True, True),
        ):
            html = page(player, championship)
            assert (record in html, edit in html) == (may_record, may_edit)

    def test_standings_keep_the_given_order_and_show_numbers(self):
        players = [member(name=n) for n in ("Ann", "Ben", "Col")]
        championship = cup([[p] for p in players], Status.IN_PROGRESS)
        for fixture in fixtures(championship)[:4]:
            play(fixture)
        table = re.search(
            r"<table[^>]*data-standings.*?</table>", main_html(page(players[0], championship)), re.S
        ).group(0)
        expected = [str(row["entry"]) for row in championship.get_standings()]
        assert re.findall(r"Ann|Ben|Col", re.sub(r"<[^>]+>", " ", table)) == expected
        assert "hue-bar" in table

    def test_no_standings_before_anything_counts(self):
        me, bob = member(), member()
        assert "data-standings" not in page(me, cup([[me], [bob]], Status.SCHEDULED))

    def test_results_are_grouped_by_round_and_link_to_the_match(self):
        me, bob, cy = member(), member(), member()
        championship = cup([[me], [bob], [cy]], Status.IN_PROGRESS)
        match = play(fixtures(championship)[0])
        html = main_html(page(me, championship))
        assert html.count("data-round=") == 6
        assert "data-match-row" in html
        assert reverse("pingpong:match_detail", args=[match.pk]) in html

    def test_an_unconfirmed_result_is_in_the_matrix_and_the_schedule(self):
        me, bob = member(), member()
        championship = cup([[me], [bob]], Status.IN_PROGRESS)
        play(fixtures(championship)[0], confirm=False)
        html = main_html(page(me, championship))
        assert "data-matrix" in html and "data-match-row" in html
        assert "Not confirmed yet" in html

    def test_a_visitor_gets_the_scores_but_no_link_to_a_404(self):
        me, bob, visitor = member(), member(), member()
        championship = cup([[me], [bob]], Status.IN_PROGRESS)
        match = play(fixtures(championship)[0])
        url = reverse("pingpong:match_detail", args=[match.pk])
        assert client_for(visitor).get(url).status_code == 404
        html = main_html(page(visitor, championship))
        assert url not in html
        assert "2–0" in html
        assert url in page(me, championship)

    def test_a_long_schedule_opens_on_the_current_round(self):
        players = [member() for _ in range(5)]
        championship = cup([[p] for p in players], Status.IN_PROGRESS)
        for fixture in fixtures(championship)[:3]:
            play(fixture)
        rounds = re.findall(r'<details[^>]*data-round="(\d+)"([^>]*)>', page(players[0], championship))
        assert len(rounds) == 10
        assert [number for number, rest in rounds if "open" in rest] == ["2"]

    def test_a_match_without_a_fixture_is_still_listed(self):
        me, bob = member(), member()
        championship = cup([[me], [bob]], Status.IN_PROGRESS)
        match = MatchFactory(player1=me, player2=bob, championship=championship)
        html = page(me, championship)
        assert "Other matches" in html
        assert reverse("pingpong:match_detail", args=[match.pk]) in html


class TestFinished:
    def test_the_winner_leads(self):
        me, bob = member(), member(name="Bob")
        championship = cup([[me], [bob]], Status.COMPLETED)
        for fixture in fixtures(championship):
            play(fixture, winner=Side.ONE if bob in fixture.side1_players else Side.TWO)
        html = main_html(page(me, championship))
        winner = re.search(r"<section[^>]*data-winner.*?</section>", html, re.S).group(0)
        assert "Bob" in winner and bob.hue_class in winner
        assert "data-next-match" not in html

    def test_nobody_won_a_cup_without_results(self):
        me, bob = member(), member()
        assert "data-winner" not in page(me, cup([[me], [bob]], Status.COMPLETED))


class TestEntrants:
    def test_a_deleted_player_leaves_a_page_that_works(self):
        me, bob, gone = member(), member(), member()
        championship = cup([[me], [bob], [gone]], Status.IN_PROGRESS)
        for fixture in fixtures(championship):
            play(fixture)
        gone.delete()
        assert "Unknown player" in page(me, championship)
        assert client_for(me).get(reverse(LIST)).status_code == 200

    def test_guests_without_an_account_can_enter(self):
        me, guest = member(), PlayerFactory(name="Guest")
        championship = cup([[me], [guest]], Status.IN_PROGRESS)
        play(fixtures(championship)[0])
        assert "Guest" in page(me, championship)

    def test_a_team_shows_its_name_and_both_players(self):
        a, b, c, d = [member(name=n) for n in ("Ann", "Ben", "Col", "Dee")]
        championship = cup([[a, b], [c, d]], Status.SCHEDULED, championship_type="doubles")
        championship.entries.filter(members__player=a).update(display_name="The Aces")
        html = main_html(page(a, championship))
        assert "The Aces" in html
        for player in (a, b, c, d):
            assert reverse("pingpong:player_detail", args=[player.pk]) in html

    def test_an_account_without_a_player_can_look(self):
        user = UserFactory()
        client = Client()
        client.force_login(user)
        championship = cup([[member()]])
        assert client.get(reverse(LIST)).status_code == 200
        response = client.get(championship_url(championship))
        assert response.status_code == 200
        assert "championships/%d/register/" % championship.pk not in response.content.decode()


class TestDesignRules:
    def _pages(self):
        me, bob, cy = member(), member(), member()
        running = cup([[me], [bob], [cy]], Status.IN_PROGRESS, created_by=me)
        for fixture in fixtures(running)[:3]:
            play(fixture)
        done = cup([[me], [bob]], Status.COMPLETED)
        for fixture in fixtures(done):
            play(fixture)
        opened = cup([[bob]], created_by=me)
        yield main_html(listed(me))
        for championship in (running, done, opened):
            yield main_html(page(me, championship))

    def test_no_emoji_filters_shadows_or_misused_colours(self):
        for html in self._pages():
            assert not re.search("[\U0001F300-\U0001FAFF]", html)
            assert "filter:" not in html
            for banned in ("text-success", "bg-success", "text-confirmed", "bg-confirmed",
                           "btn-confirm", "warning", "text-ball", "shadow", "gradient", "rounded"):
                assert banned not in html, banned


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

def queries(client, url):
    client.get(url)  # flags, nav and session settle
    with CaptureQueriesContext(connection) as captured:
        assert client.get(url).status_code == 200
    return len(captured)


class TestQueries:
    """Before KAN-180 the list cost 4 on top of an empty one, and the page 99 for
    four entrants with five results (568 for twelve with sixty)."""

    def test_the_list_costs_no_more_than_it_did(self):
        me, bob, cy = member(), member(), member()
        client = client_for(me)
        empty = queries(client, reverse(LIST))
        championship = cup([[me], [bob], [cy]], Status.IN_PROGRESS)
        play(fixtures(championship)[0])
        one = queries(client, reverse(LIST))
        assert one - empty <= 4
        for _ in range(3):
            championship = cup([[me], [bob], [cy]], Status.IN_PROGRESS)
            for fixture in fixtures(championship)[:3]:
                play(fixture)
            finished = cup([[bob], [cy]], Status.COMPLETED)
            for fixture in fixtures(finished):
                play(fixture)
        assert queries(client, reverse(LIST)) == one

    def test_the_page_costs_the_same_whatever_its_size(self):
        me = member()
        client = client_for(me)
        small = cup([[me], [member()]], Status.IN_PROGRESS)
        play(fixtures(small)[0])
        big = cup([[me], *([member()] for _ in range(5))], Status.IN_PROGRESS)
        for fixture in fixtures(big)[:10]:
            play(fixture)
        cost = queries(client, championship_url(small))
        assert cost <= 20
        assert queries(client, championship_url(big)) == cost

    def test_registration_costs_less_than_it_did(self):
        me = member()
        client = client_for(me)
        assert queries(client, championship_url(cup([[member()]]))) <= 28
        doubles = cup([[member(), member()]], championship_type="doubles")
        assert queries(client, championship_url(doubles)) <= 29
        assert queries(client, championship_url(cup([]))) <= 15


class TestStandingsConfirmation:
    """The standings ask SQL who has confirmed; it must agree with the model."""

    @pytest.mark.parametrize("verified1, verified2, confirm1, confirm2", [
        (a, b, c, d)
        for a in (True, False) for b in (True, False)
        for c in (True, False) for d in (True, False)
    ])
    def test_the_same_answer_as_match_confirmed(self, verified1, verified2, confirm1, confirm2):
        from pingpong.models import awaiting_confirmation

        one, two = member(), member()
        for player, verified in ((one, verified1), (two, verified2)):
            player.user.profile.email_verified = verified
            player.user.profile.save()
        match = MatchFactory(player1=one, player2=two)
        for player, confirms in ((one, confirm1), (two, confirm2)):
            if confirms:
                MatchConfirmation.objects.create(match=match, player=player)
        match = Match.all_objects.annotate(waiting=awaiting_confirmation()).get(pk=match.pk)
        assert match.waiting is not match.match_confirmed
