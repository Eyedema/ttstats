"""The shared page components (KAN-173): one include per part, every edge case.

Rendered on their own, because nine pages build on them: a part that breaks for
a deleted player or a match without a winner breaks all of them at once.
"""

import re
from datetime import datetime, timezone

import pytest
from django.template import Context, Template
from django.template.loader import render_to_string
from django.urls import reverse

from pingpong.models import Achievement, Match, MatchParticipant
from pingpong.player_hues import HUE_COUNT
from pingpong.views import cache_side_players, participants_prefetch

from .conftest import (
    ChampionshipFactory, GameFactory, MatchFactory, PlayerFactory, confirm_match, live_match,
)

LONG_NAME = "Maximiliana Wolfeschlegelsteinhausenbergerdorff-Featherstonehaugh"


def render(name, **context):
    return render_to_string(f"pingpong/{name}.html", context)


def text_of(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def finished_match(side1, side2, *, winner=1, games=3, confirmed=True):
    match = MatchFactory(
        team1_players=side1,
        team2_players=side2,
        is_double=len(side1) > 1,
        date_played=datetime(2026, 12, 5, 19, 30, tzinfo=timezone.utc),
    )
    for number in range(1, games + 1):
        won = (11, 5) if winner == 1 else (5, 11)
        GameFactory(match=match, game_number=number, team1_score=won[0], team2_score=won[1])
    if confirmed and games >= 3:
        confirm_match(match)
    return prepared(match)


def prepared(match):
    """The match as a view hands it over: participants prefetched, sides cached."""
    row = Match.objects.prefetch_related(participants_prefetch()).get(pk=match.pk)
    return cache_side_players(row)


@pytest.mark.django_db
class TestPlayerTile:
    @pytest.mark.parametrize("slot", range(1, HUE_COUNT + 1))
    def test_wears_the_players_own_hue(self, slot):
        html = render("_player_tile", player=PlayerFactory.build(pk=slot, name="ada"))
        assert f"hue-{slot} hue-fill" in html
        assert "style=" not in html
        assert text_of(html) == "A"

    def test_is_decoration_beside_the_name(self):
        assert 'aria-hidden="true"' in render("_player_tile", player=PlayerFactory.build(pk=1))

    def test_a_long_name_is_still_one_letter(self):
        html = render("_player_tile", player=PlayerFactory.build(pk=1, name=LONG_NAME))
        assert text_of(html) == "M"

    @pytest.mark.parametrize("context", [{}, {"player": None}])
    def test_a_missing_player_still_renders(self, context):
        html = render("_player_tile", **context)
        assert text_of(html) == "?"
        assert "hue-1 hue-fill" in html

    def test_header_size_is_larger(self):
        player = PlayerFactory.build(pk=1)
        assert "h-10 w-10" in render("_player_tile", player=player)
        assert "h-16 w-16" in render("_player_tile", player=player, size="lg")


class TestSection:
    def test_label_over_a_rule(self):
        html = render("_section", title="Lately")
        assert re.search(r'<h2 class="label-cap[^"]*">Lately</h2>', html)
        assert 'class="rule' in html
        assert "<a " not in html

    def test_takes_the_heading_level(self):
        html = render("_section", title="Games", level=3)
        assert "<h3 " in html and "</h3>" in html and "h2" not in html

    def test_optional_link(self):
        html = render("_section", title="Lately", link_url="/x/", link_label="All matches")
        assert 'href="/x/"' in html
        assert "All matches" in html

    def test_escapes_the_title(self):
        assert "&lt;b&gt;" in render("_section", title="<b>")


@pytest.mark.django_db
class TestMatchRow:
    def test_neutral_row(self):
        ada, bob = PlayerFactory(name="Ada"), PlayerFactory(name="Bob")
        match = finished_match([ada], [bob])
        html = render("_match_row", match=match)
        assert html.count("<a ") == 1
        assert reverse("pingpong:match_detail", args=[match.pk]) in html
        assert text_of(html) == "Sat 05 Ada vs Bob 3–0 , won by Ada"

    def test_neutral_row_names_side_two_as_the_winner(self):
        match = finished_match([PlayerFactory(name="Ada")], [PlayerFactory(name="Bob")], winner=2)
        assert text_of(render("_match_row", match=match)).endswith("0–3 , won by Bob")

    def test_from_the_winners_point_of_view(self):
        ada, bob = PlayerFactory(name="Ada"), PlayerFactory(name="Bob")
        html = render("_match_row", match=finished_match([ada], [bob]), pov=ada)
        assert text_of(html) == "Sat 05 vs Bob 3–0 Won"
        assert f"{bob.hue_class} hue-bar" in html

    def test_from_the_losers_point_of_view_the_score_turns_round(self):
        ada, bob = PlayerFactory(name="Ada"), PlayerFactory(name="Bob")
        html = render("_match_row", match=finished_match([ada], [bob]), pov=bob)
        assert text_of(html) == "Sat 05 vs Ada 0–3 Lost"
        assert f"{ada.hue_class} hue-bar" in html

    def test_a_win_is_green_only_once_both_sides_agree(self):
        """Green means confirmed by both sides, so an open claim must not wear it."""
        ada = PlayerFactory(with_user=True)
        match = finished_match([ada], [PlayerFactory()])
        assert match.is_confirmed
        assert "text-confirmed" in render("_match_row", match=match, pov=ada)
        match.is_confirmed = False
        html = render("_match_row", match=match, pov=ada)
        assert "text-confirmed" not in html
        assert "Won" in html

    def test_doubles_names_the_whole_other_side(self):
        a, b, c, d = (PlayerFactory(name=n) for n in ("Ada", "Bob", "Cat", "Dan"))
        match = finished_match([a, b], [c, d])
        assert "vs Cat and Dan" in text_of(render("_match_row", match=match, pov=b))
        assert "vs Ada and Bob" in text_of(render("_match_row", match=match, pov=d))
        assert "Ada and Bob vs Cat and Dan" in text_of(render("_match_row", match=match))

    def test_doubles_can_name_the_partner(self):
        a, b, c, d = (PlayerFactory(name=n) for n in ("Ada", "Bob", "Cat", "Dan"))
        match = finished_match([a, b], [c, d])
        html = render("_match_row", match=match, pov=a, partner=b)
        assert text_of(html) == "Sat 05 vs Cat and Dan with Bob 3–0 Won"
        assert " with " not in text_of(render("_match_row", match=match, pov=a))

    def test_a_long_name_wraps_and_is_never_cut(self):
        match = finished_match([PlayerFactory(name=LONG_NAME)], [PlayerFactory(name="Bob")])
        html = render("_match_row", match=match)
        assert LONG_NAME in html
        assert "break-words" in html and "truncate" not in html

    def test_a_deleted_player(self):
        ada, bob = PlayerFactory(name="Ada"), PlayerFactory(name="Bob")
        match = finished_match([ada], [bob])
        MatchParticipant.objects.filter(match=match, player=bob).delete()
        match = prepared(match)
        assert "Ada vs Side 2" in text_of(render("_match_row", match=match))
        html = render("_match_row", match=match, pov=ada)
        assert "vs Side 2" in text_of(html)
        assert "hue-1 hue-bar" in html

    def test_a_match_without_a_winner(self):
        ada = PlayerFactory(name="Ada")
        match = finished_match([ada], [PlayerFactory(name="Bob")], games=1)
        assert match.winner_side is None
        assert text_of(render("_match_row", match=match)).endswith("1–0 , no winner yet")
        html = render("_match_row", match=match, pov=ada)
        assert text_of(html).endswith("1–0 Unfinished")
        assert "Lost" not in html

    def test_a_player_who_did_not_play_gets_the_neutral_row(self):
        match = finished_match([PlayerFactory(name="Ada")], [PlayerFactory(name="Bob")])
        html = render("_match_row", match=match, pov=PlayerFactory(name="Zoe"))
        assert "Ada vs Bob" in text_of(html)

    def test_a_page_about_a_player_does_not_switch_the_row_by_accident(self):
        """The player page has `player` in its context; the point of view is asked for."""
        ada = PlayerFactory(name="Ada")
        match = finished_match([ada], [PlayerFactory(name="Bob")])
        assert "Ada vs Bob" in text_of(render("_match_row", match=match, player=ada))

    def test_date_format(self):
        match = finished_match([PlayerFactory()], [PlayerFactory()])
        assert "5 Dec" in render("_match_row", match=match, date_format="j M")

    def test_details_leaves_the_plain_row_alone(self):
        """`details` is asked for: Today and the player pages keep one line."""
        cup = ChampionshipFactory(name="Winter Cup")
        match = finished_match([PlayerFactory(name="Ada")], [PlayerFactory(name="Bob")])
        Match.objects.filter(pk=match.pk).update(championship=cup, is_confirmed=False)
        match = prepared(match)
        assert text_of(render("_match_row", match=match)) == "Sat 05 Ada vs Bob 3–0 , won by Ada"
        assert text_of(render("_match_row", match=match, details=True)) == (
            "Sat 05 Ada beat Bob Waiting for confirmation · Winter Cup 3–0"
        )

    def test_details_of_a_match_being_scored_now(self):
        """The one amber row. No score: the caches stay at 0-0 while it is live."""
        match = live_match(PlayerFactory(name="Ada"), PlayerFactory(name="Bob"))
        match = cache_side_players(
            Match.live_objects.prefetch_related(participants_prefetch()).get(pk=match.pk)
        )
        html = render("_match_row", match=match, details=True, date_format="j M")
        assert text_of(html).endswith("Ada vs Bob Live now")
        assert "label-live" in html

    def test_details_is_not_amber_otherwise(self):
        match = finished_match([PlayerFactory()], [PlayerFactory()], games=1)
        assert not re.search(r"live|ball|warning", render("_match_row", match=match, details=True))

    def test_no_queries_however_long_the_list(self, django_assert_num_queries):
        ada = PlayerFactory(name="Ada")
        for _ in range(6):
            finished_match([ada, PlayerFactory()], [PlayerFactory(), PlayerFactory()])
        # The matches and one participants prefetch (joined to the players).
        with django_assert_num_queries(2):
            rows = [
                cache_side_players(m)
                for m in Match.objects.prefetch_related(participants_prefetch())
            ]
            assert len(rows) == 6
            for match in rows:
                render("_match_row", match=match)
                render("_match_row", match=match, pov=ada)
                render("_match_row", match=match, details=True)


class TestEmpty:
    def test_a_line_and_one_action(self):
        html = render("_empty", title="All square", text="Nobody owes you.",
                      action_url="/play/", action_label="Go start something")
        assert text_of(html) == "All square Nobody owes you. Go start something"
        assert html.count("<a ") == 1 and "btn-paddle" in html

    def test_without_an_action_or_text(self):
        html = render("_empty", title="Nothing here")
        assert text_of(html) == "Nothing here"
        assert "<a " not in html


class TestStat:
    def test_label_figure_note(self):
        html = render("_stat", label="Win rate", value="62%", note="13 of 21")
        assert text_of(html) == "Win rate 62% 13 of 21"
        assert 'class="n ' in html

    def test_zero_is_a_figure(self):
        assert text_of(render("_stat", label="Streak", value=0)) == "Streak 0"

    @pytest.mark.parametrize("context", [{}, {"value": None}, {"value": ""}])
    def test_no_figure_renders_nothing(self, context):
        """No "N/A" boxes: a stat with nothing to say is absent."""
        assert text_of(render("_stat", label="Streak", note="x", **context)) == ""


class TestPlayerUrl:
    @staticmethod
    def url(player, anchor=""):
        return Template("{% load player_tags %}{% player_url player anchor %}").render(
            Context({"player": player, "anchor": anchor})
        )

    @pytest.mark.django_db
    def test_points_at_a_section_of_the_page(self):
        player = PlayerFactory()
        page = reverse("pingpong:player_detail", args=[player.pk])
        assert self.url(player) == page
        assert self.url(player, "achievements") == f"{page}#achievements"

    def test_a_deleted_player_has_none(self):
        assert self.url(None, "achievements") == ""


def achievement(tier, threshold=10):
    return Achievement(name="Win Streak", tier=tier, icon="flame", threshold=threshold)


class TestAchievementBadge:
    @pytest.mark.parametrize("tier,pips", [("bronze", 1), ("silver", 2), ("gold", 3)])
    def test_the_tier_is_a_word_and_a_count(self, tier, pips):
        html = render("_achievement_badge", achievement=achievement(tier), earned=True)
        assert text_of(html) == f"Win Streak {tier.title()} Earned"
        assert html.count("data-tier-pip") == pips
        assert 'href="#i-flame"' in html

    def test_each_tier_has_its_own_box(self):
        boxes = {
            re.search(r'<span class="([^"]*)" data-badge-icon', render(
                "_achievement_badge", achievement=achievement(tier), earned=True)).group(1)
            for tier in ("none", "bronze", "silver", "gold")
        }
        assert len(boxes) == 4

    @pytest.mark.parametrize("tier", ["none", "bronze", "silver", "gold"])
    @pytest.mark.parametrize("earned", [True, False])
    def test_never_amber(self, tier, earned):
        html = render("_achievement_badge", achievement=achievement(tier), earned=earned, progress=1)
        assert not re.search(r"warning|ball|amber|yellow", html)

    def test_an_untiered_achievement_names_no_tier(self):
        html = render("_achievement_badge", achievement=achievement("none"), earned=True)
        assert text_of(html) == "Win Streak Earned"
        assert "data-tier-pip" not in html

    def test_in_progress_says_how_far(self):
        html = render("_achievement_badge", achievement=achievement("silver"), progress=6)
        assert text_of(html) == "Win Streak Silver 6 of 10"
        assert "border-dashed" in html

    def test_not_started_counts_from_zero(self):
        html = render("_achievement_badge", achievement=achievement("silver"), progress=0)
        assert "0 of 10" in text_of(html)

    def test_no_progress_figure_when_it_would_say_nothing(self):
        """'0 of 1' is filler, and a caller may have no figure at all."""
        for item, extra in ((achievement("none", threshold=1), {"progress": 0}),
                            (achievement("gold"), {})):
            assert "Not earned yet" in text_of(render("_achievement_badge", achievement=item, **extra))

    def test_compact_leaves_out_what_the_section_already_says(self):
        """Under an "Achievements" heading "Earned" twelve times over is noise,
        but a screen reader still hears it."""
        html = render("_achievement_badge", achievement=achievement("gold"), earned=True, compact=True)
        assert text_of(html) == "Win Streak Gold Earned"
        assert '<span class="sr-only">Earned</span>' in html
        html = render("_achievement_badge", achievement=achievement("none"), earned=True, compact=True)
        assert text_of(html) == "Win Streak Earned"
        assert "mt-1" not in html

    def test_described_says_what_it_takes_and_how_much_is_left(self):
        item = achievement("silver", threshold=50)
        item.description = "Play 50 matches"
        html = render("_achievement_badge", achievement=item, describe=True, to_go=17)
        assert text_of(html) == "Win Streak Silver Play 50 matches · 17 to go"
        assert "border-dashed" in html
        html = render("_achievement_badge", achievement=item, describe=True)
        assert text_of(html) == "Win Streak Silver Play 50 matches"


class TestVersus:
    ROWS = [
        {"label": "Games won", "one": 0, "two": 3},
        {"label": "Serving", "one": "62%", "two": "–", "one_note": "45/72", "two_note": ""},
    ]

    def _render(self, one="Ada", two="Bob"):
        return render(
            "_versus",
            player1=PlayerFactory.build(pk=1, name=one),
            player2=PlayerFactory.build(pk=9, name=two),
            rows=self.ROWS,
        )

    def test_reads_left_label_right_with_the_counts_behind_a_rate(self):
        text = text_of(self._render())
        assert text == "Ada Bob 0 Games won 3 62% (45/72) Serving –"

    def test_is_a_table_whose_headers_name_the_players(self):
        html = self._render()
        assert html.count('scope="col"') == 2
        assert html.count('scope="row"') == len(self.ROWS)

    def test_a_name_is_escaped_and_never_truncated(self):
        html = self._render(one="<b>Ada</b>", two=LONG_NAME)
        assert "<b>Ada" not in html
        assert LONG_NAME in html
        assert "truncate" not in html
