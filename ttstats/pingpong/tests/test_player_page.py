"""The player page (KAN-174): what each kind of player and viewer is shown."""

import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from pingpong import cache_utils
from pingpong.models import Achievement, PlayerAchievement, Season
from pingpong.views import PlayerDetailView

from .conftest import (
    ClubFactory, ClubMembershipFactory, GameFactory, MatchFactory, PlayerFactory,
    PlayerRatingFactory, SeasonFactory, confirm_match,
)

pytestmark = pytest.mark.usefixtures("seeded_achievements")

LONG_NAME = "Maximiliana Wolfeschlegelsteinhausenbergerdorff-Featherstonehaugh"


def member(**kwargs):
    player = PlayerFactory(with_user=True, **kwargs)
    player.user.profile.email_verified = True
    player.user.profile.save()
    return player


def play(winners, losers, *, days_ago=0):
    match = MatchFactory(
        team1_players=winners, team2_players=losers, is_double=len(winners) > 1,
        date_played=timezone.now() - timedelta(days=days_ago),
    )
    for number in (1, 2, 3):
        GameFactory(match=match, game_number=number, team1_score=11, team2_score=5)
    confirm_match(match)
    return match


def text_of(html):
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


class Page:
    """The page as `viewer` sees it: `main`'s HTML and text, and the context."""

    def __init__(self, client, viewer, player, query=""):
        client.force_login(viewer.user)
        response = client.get(reverse("pingpong:player_detail", args=[player.pk]) + query)
        assert response.status_code == 200
        body = response.content.decode()
        self.context = response.context
        self.html = body[body.index("<main"):body.index("</main>")]
        self.text = text_of(self.html)

    @property
    def header(self):
        return text_of(self.html[self.html.index("<header"):self.html.index("</header>")])

    def section(self, title):
        """The text from the heading `title` to the next section."""
        found = re.search(rf"<h2[^>]*>{re.escape(title)}</h2>(.*?)</section>", self.html, re.S)
        assert found, f"no section {title!r}"
        return text_of(found.group(1))


@pytest.fixture
def page(client):
    def get(viewer, player=None, query=""):
        return Page(client, viewer, player or viewer, query)
    return get


def play_url(player):
    return f'{reverse("pingpong:match_add")}?mode=games&amp;player2={player.pk}'


def h2h_url(viewer, player):
    return f'{reverse("pingpong:head_to_head")}?player1={viewer.pk}&amp;player2={player.pk}'


def edit_url(player):
    return f'href="{reverse("pingpong:player_edit", args=[player.pk])}"'


@pytest.mark.django_db
class TestActionsPerViewer:
    def test_my_own_page_offers_edit_only(self, page):
        me = member()
        shown = page(me)
        html = shown.html
        assert edit_url(me) in html
        assert "Play " not in shown.header
        assert h2h_url(me, me) not in html

    def test_a_rival_offers_play_and_head_to_head(self, page):
        me, rival = member(), member(name="Milo Petrov")
        shown = page(me, rival)
        assert f'href="{play_url(rival)}"' in shown.html
        assert "Play Milo Petrov" in shown.text
        assert f'href="{h2h_url(me, rival)}"' in shown.html
        assert edit_url(rival) not in shown.html

    def test_staff_on_someone_elses_page_get_all_three(self, page):
        staff, rival = member(), member()
        staff.user.is_staff = True
        staff.user.save()
        html = page(staff, rival).html
        assert play_url(rival) in html
        assert h2h_url(staff, rival) in html
        assert edit_url(rival) in html

    def test_a_player_without_an_account_can_be_played(self, page):
        """Neither player nor viewer has to be guessed at: no user is not 'me'."""
        me, guest = member(), PlayerFactory(name="Guest")
        shown = page(me, guest)
        assert play_url(guest) in shown.html
        assert edit_url(guest) not in shown.html
        assert "Linked" not in shown.text


@pytest.mark.django_db
class TestHeader:
    def test_name_nickname_and_a_style_worth_naming(self, page):
        me = member(name="Milo", nickname="The Wall", playing_style="hard_rubber")
        shown = page(me)
        assert re.search(r"<h1[^>]*>Milo</h1>", shown.html)
        assert "“The Wall” · Hard rubber" in shown.text

    @pytest.mark.parametrize("style", ["normal", "unknown"])
    def test_an_ordinary_style_is_not_mentioned(self, page, style):
        assert "style" not in page(member(playing_style=style)).text.lower()

    def test_a_nickname_equal_to_the_name_is_not_repeated(self, page):
        assert "“" not in page(member(name="Bo", nickname="Bo")).text

    def test_the_name_is_in_the_heading_and_nowhere_else(self, page):
        me = member(name="Zebedee")
        play([me], [member()])
        assert page(me).text.count("Zebedee") == 1

    def test_a_very_long_name_wraps_and_the_button_truncates(self, page):
        me, rival = member(), member(name=LONG_NAME)
        html = page(me, rival).html
        assert re.search(rf'<h1 class="[^"]*break-words[^"]*">{LONG_NAME}', html)
        assert re.search(rf'<span class="[^"]*truncate[^"]*">Play {LONG_NAME}', html)

    def test_notes_are_shown_above_the_matches_only_when_there_are_any(self, page):
        me = member(notes="Weak backhand.")
        play([me], [member()])
        shown = page(me)
        assert shown.section("Notes") == "Weak backhand."
        assert shown.html.index(">Notes<") < shown.html.index(">Matches<")
        assert ">Notes<" not in page(member()).html


@pytest.mark.django_db
class TestRecord:
    def test_a_new_player(self, page):
        me = member()
        shown = page(me)
        assert "No matches yet" in shown.header
        assert "Unrated" in shown.header
        assert "in a row" not in shown.header
        for absent in ("0–0", "Last ten", "Results so far", "N/A", "Rating history", "Serving"):
            assert absent not in shown.text
        assert f'href="{reverse("pingpong:match_add")}?mode=games"' in shown.html

    def test_one_match(self, page):
        me = member()
        play([me], [member()])
        shown = page(me)
        assert "1 played · 1–0 Won the last one Edit" in shown.header

    @pytest.mark.parametrize("newest_first, words", [
        ("WWWL", "3 wins in a row, the longest yet"),
        ("WWLWWW", "2 wins in a row · longest winning run 3"),
        ("WLWW", "Won the last one · longest winning run 2"),
        ("LWW", "Lost the last one · longest winning run 2"),
        ("LLW", "2 losses in a row"),
        ("L", "Lost the last one"),
    ])
    def test_the_streak_in_words(self, page, newest_first, words):
        me, rival = member(), member()
        for days, result in enumerate(newest_first):
            play(*(([me], [rival]) if result == "W" else ([rival], [me])), days_ago=days)
        assert f"{words} Edit" in page(me).header

    def test_the_last_ten_results_oldest_first(self, page):
        me, rival = member(), member()
        for days, result in enumerate("LWWWWWWWWLW" + "L"):
            play(*(([me], [rival]) if result == "W" else ([rival], [me])), days_ago=days)
        shown = page(me)
        assert shown.context["recent_results"] == [False] + [True] * 8 + [False]
        strip = shown.section("Last ten results")
        assert strip == "L Lost " + "W Won " * 8 + "L Lost Oldest Latest"

    def test_a_short_record_is_not_called_ten(self, page):
        me, rival = member(), member()
        play([me], [rival], days_ago=1)
        play([rival], [me])
        assert page(me).section("Results so far") == "W Won L Lost Oldest first"

    def test_the_strip_covers_the_whole_record_and_links_nowhere(self, page):
        """The viewer may not open the rival's other matches, so nothing links."""
        me, rival, third = member(), member(), member()
        play([rival], [third], days_ago=1)
        play([me], [rival])
        shown = page(me, rival)
        assert shown.context["recent_results"] == [True, False]
        strip = re.search(r"<ol.*?</ol>", shown.html, re.S).group(0)
        assert "href" not in strip

    def test_an_entry_cached_before_this_field_existed(self, page):
        me = member()
        cache.set(cache_utils.player_stats_key(me), {
            "total_matches": 5, "wins": 4, "losses": 1, "win_rate": 80.0,
            "current_streak": 2, "streak_type": "win",
            "longest_win_streak": 2, "longest_loss_streak": 1,
        }, 600)
        shown = page(me)
        assert "5 played · 4–1" in shown.text
        assert "Last ten" not in shown.text


@pytest.mark.django_db
class TestRatings:
    @pytest.fixture
    def club(self):
        club = ClubFactory()
        today = timezone.now().date()
        SeasonFactory(club=club, name="Winter", starts_on=today - timedelta(days=9),
                      ends_on=today + timedelta(days=9))
        return club

    def _member(self, club):
        me = member(club=club)
        ClubMembershipFactory(club=club, user=me.user)
        return me

    def _rate(self, me, rating, *, rd=50, fmt="singles", season=None, matches=30):
        PlayerRatingFactory(
            player=me, club=me.club, season=season, format=fmt, matches=matches,
            glicko_rating=rating, rd=rd, volatility=0.06,
            last_rated_on=timezone.now().date(),
        )

    def _headline(self, shown):
        return text_of(shown.html[shown.html.index("data-rating-card"):].split("</div>")[0])

    def test_all_time_singles_is_the_big_one_and_is_not_repeated(self, page, club):
        me = self._member(club)
        season = Season.all_objects.get(club=club)
        self._rate(me, 1640)
        self._rate(me, 1580, season=season)
        self._rate(me, 1701, fmt="doubles")
        shown = page(me)
        assert "Singles rating · all-time 1640" in self._headline(shown)
        others = shown.section("Other ratings")
        assert "Singles Winter 1580" in others
        assert "Doubles Winter Unrated" in others
        assert "Doubles All-time 1701" in others
        assert "1640" not in others

    def test_a_provisional_rating_says_so_and_links_to_why(self, page, club):
        me = self._member(club)
        self._rate(me, 1512, rd=240, matches=2)
        shown = page(me)
        assert "Provisional" in self._headline(shown)
        assert 'href="#rating-help"' in shown.html
        assert 'id="rating-help"' in shown.html

    def test_a_doubles_only_player_leads_with_doubles(self, page):
        me, partner = member(), member()
        play([me, partner], [member(), member()])
        shown = page(me)
        assert "Doubles rating · all-time" in self._headline(shown)
        assert "Rating history" not in shown.text
        assert "Singles No rated match yet Unrated" in shown.section("Other ratings")
        assert "1 played · 1–0" in shown.text

    def test_a_format_nobody_rated_is_one_line_not_two(self, page, club):
        me = self._member(club)
        self._rate(me, 1640)
        others = page(me).section("Other ratings")
        assert others.count("Doubles") == 1

    def test_without_a_season_no_season_is_mentioned(self, page):
        me = member()
        play([me], [member()])
        shown = page(me)
        assert [r["scope"] for r in shown.context["other_ratings"]] == ["No rated match yet"]

    def test_the_peak_is_not_printed_when_it_is_the_rating_above(self, page):
        me, rival = member(), member()
        play([me], [rival], days_ago=2)
        at_peak = page(me)
        rating = at_peak.context["headline_rating"]["cell"]["rating"]
        assert "peak" not in at_peak.section("Rating history").lower()
        assert at_peak.text.count(str(rating)) == 1
        play([rival], [me])
        cache.clear()
        below = page(me)
        peak = below.context["headline_rating"]["cell"]["peak"]
        assert f"Peak {peak}" in below.section("Rating history")


@pytest.mark.django_db
class TestAchievements:
    def _award(self, player, **filters):
        for item in Achievement.objects.filter(**filters):
            PlayerAchievement.objects.get_or_create(player=player, achievement=item)

    def test_the_section_can_be_linked_to(self, page):
        assert 'id="achievements"' in page(member()).html

    def test_earned_then_the_closest_then_the_rest(self, page):
        me, rival = member(), member()
        for days in range(4):
            play([me], [rival], days_ago=days)
        shown = page(me)
        groups = [i["achievement"].group for i in shown.context["closest_achievements"]]
        # 4 of 5 against the same opponent, then 4 of 10 played and won.
        assert groups[0] == "rivalry" and set(groups[1:]) == {"matches_played", "matches_won"}
        text = shown.section("Achievements")
        assert "Play the same opponent 5 times · 1 to go" in text
        assert text.index("First Blood") < text.index("Closest next") < text.index("Show all")

    def test_a_best_ever_figure_is_never_called_close(self, page):
        """'1 to go' would be wrong for a streak that has since been broken."""
        me, rival = member(), member()
        play([rival], [me])
        for days in (1, 2):
            play([me], [rival], days_ago=days)
        groups = {i["achievement"].group for i in page(me).context["closest_achievements"]}
        assert not groups & {"win_streak", "giant_slayer"}

    def test_a_new_player_gets_no_closest(self, page):
        shown = page(member())
        assert shown.context["closest_achievements"] == []
        assert "Closest next" not in shown.text
        assert "Show all 12" in shown.text

    def test_every_achievement(self, page):
        me = member()
        play([me], [member()])
        self._award(me)
        shown = page(me)
        assert len(shown.context["earned_achievements"]) == 12
        for absent in ("Closest next", "Show all", "to go", "Not earned"):
            assert absent not in shown.section("Achievements")

    def test_nothing_is_lost_between_the_three_lists(self, page):
        me = member()
        play([me], [member()])
        ctx = page(me).context
        lists = (ctx["earned_achievements"] + ctx["closest_achievements"]
                 + ctx["other_achievements"])
        assert len(lists) == len(ctx["achievement_progress"])

    def test_progress_already_past_the_mark_is_not_minus_something_to_go(self):
        item = {"achievement": Achievement(group="rivalry"), "earned": False,
                "progress": 7, "threshold": 5}
        lists = PlayerDetailView._achievement_lists([item])
        assert lists["closest_achievements"] == []
        assert lists["other_achievements"] == [item]


@pytest.mark.django_db
class TestMatches:
    def test_each_match_is_one_row(self, page):
        me, rival = member(), member(name="Rival Rita")
        match = play([me], [rival])
        shown = page(me)
        url = reverse("pingpong:match_detail", args=[match.pk])
        assert shown.html.count(f'href="{url}"') == 1
        assert "vs Rival Rita 3–0 Won" in shown.section("Matches")

    def test_a_rivals_list_says_it_is_only_the_ones_you_played(self, page):
        me, rival, third = member(), member(), member(name="Third Tess")
        play([me], [rival])
        play([rival], [third])
        text = page(me, rival).section("Matches with you")
        assert "Third Tess" not in text and "Lost" in text

    def test_staff_see_every_match_so_the_title_does_not_narrow_it(self, page):
        staff, rival, third = member(), member(), member(name="Third Tess")
        staff.user.is_staff = True
        staff.user.save()
        play([rival], [third])
        shown = page(staff, rival)
        assert "Third Tess" in shown.section("Matches")
        assert "Matches with you" not in shown.text

    def test_a_rival_you_never_played(self, page):
        me, rival = member(), member()
        play([rival], [member()])
        shown = page(me, rival)
        assert "1 played" in shown.text
        assert "not played each other yet" in shown.section("Matches with you")

    def test_pages(self, page):
        me, rival = member(), member()
        for days in range(21):
            play([me], [rival], days_ago=days)
        first, middle, last = (page(me, query=f"?page={n}") for n in (1, 2, 3))
        assert "Page 1 of 3" in first.text
        assert "Newer" not in first.text and "?page=2#matches" in first.html
        assert "?page=1#matches" in middle.html and "?page=3#matches" in middle.html
        assert "Older" not in last.text

    def test_a_longer_record_costs_no_more_queries(self, client):
        me, rival = member(), member()
        client.force_login(me.user)
        url = reverse("pingpong:player_detail", args=[me.pk])

        def cost():
            cache.clear()
            with CaptureQueriesContext(connection) as queries:
                assert client.get(url).status_code == 200
            return len(queries)

        for days in range(2):
            play([me], [rival], days_ago=days)
        before = cost()
        for days in range(2, 12):
            play([me], [rival], days_ago=days)
        # The eleventh match starts a second page; that is not a query either.
        assert cost() <= before


@pytest.mark.django_db
def test_no_verdicts_boxes_or_emoji(page):
    me = member()
    play([me], [member()])
    shown = page(me)
    for gone in ("Linked Account", "Rough patch", "Excellent", "Win Rate", "Total Matches",
                 "Performance Overview"):
        assert gone not in shown.text
    assert not re.search("[\U0001F300-\U0001FAFF]", shown.html)
    assert "gradient" not in shown.html and "shadow-" not in shown.html
