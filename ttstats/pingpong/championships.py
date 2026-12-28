"""What the Cups list and a championship's page show (KAN-180).

Presentation only: points, schedule, registration and completion live on the
model. Nothing here queries per row: the views hand over prefetched rows and
this module arranges them.
"""
from django.db.models import (
    Case, Exists, F, IntegerField, OuterRef, Prefetch, Q, Subquery, Value, When,
)
from django.utils import timezone

from .models import (
    Championship, ChampionshipEntryMember, Match, ScheduledMatchParticipant,
    Side, awaiting_confirmation, format_side_label,
)

Status = Championship.Status

# The list's sections, in the order they are shown.
SECTIONS = ("You’re playing", "Open for registration", "Running", "Upcoming", "Past")
YOURS, OPEN, RUNNING, UPCOMING, PAST = range(len(SECTIONS))

# A schedule with more rounds than this shows one round open, the rest folded:
# twelve entrants play 132 matches in 22 rounds.
MAX_OPEN_ROUNDS = 6


def entries_prefetch():
    """A championship's entries with their players, in two queries."""
    return Prefetch(
        "entries__members",
        queryset=ChampionshipEntryMember.objects.select_related("player").order_by(
            "player__name"
        ),
    )


def dress_entries(championship):
    """The entries as a list, each with `cached_players` and `cached_label`.

    `entry.players` and `str(entry)` ask the database every time. An entry whose
    players were deleted keeps its row and its results.
    """
    entries = list(championship.entries.all())
    for entry in entries:
        entry.cached_players = [m.player for m in entry.members.all()]
        entry.cached_label = (
            entry.display_name or format_side_label(entry.cached_players) or "Unknown player"
        )
    return entries


# The word for each status, on the pages and in the edit form.
STATUS_WORDS = {
    Status.REGISTRATION: "Registration",
    Status.SCHEDULED: "Not started yet",
    Status.IN_PROGRESS: "Running",
    Status.COMPLETED: "Finished",
    Status.CANCELLED: "Cancelled",
}


def status_label(championship):
    if championship.status == Status.REGISTRATION:
        if championship.is_registration_open:
            return "Registration full" if championship.is_full else "Registration open"
        # Private ones never open: their players were picked by the creator.
        return "Registration closed" if championship.is_public else "Not started yet"
    return STATUS_WORDS[championship.status]


def _entry_of(player, entries):
    if player is None:
        return None
    return next((e for e in entries if player in e.cached_players), None)


def _standing_of(entry, standings):
    """1-based position, or None before anything counts."""
    if entry is None or not any(row["played"] for row in standings):
        return None
    return next(i for i, row in enumerate(standings, 1) if row["entry"] == entry)


def _winner(championship, standings):
    if championship.status != Status.COMPLETED or not standings:
        return None
    return standings[0]["entry"] if standings[0]["played"] else None


# --- The list ---------------------------------------------------------------

def for_list(queryset, player):
    """Order by section, newest first inside one, and find `player`'s next match.

    In SQL, because the list is paginated.
    """
    entered = Exists(
        ChampionshipEntryMember.objects.filter(
            championship_id=OuterRef("pk"), player=player
        )
    ) if player else Value(False)
    # Same rule as Championship.is_registration_open.
    is_open = Q(status=Status.REGISTRATION, is_public=True) & (
        Q(registration_deadline__isnull=True)
        | Q(registration_deadline__gte=timezone.now().date())
    )
    queryset = queryset.annotate(entered=entered).annotate(
        section=Case(
            When(entered=True, status__in=[Status.SCHEDULED, Status.IN_PROGRESS], then=YOURS),
            When(is_open, then=OPEN),
            When(status=Status.IN_PROGRESS, then=RUNNING),
            When(status__in=[Status.REGISTRATION, Status.SCHEDULED], then=UPCOMING),
            default=PAST,
            output_field=IntegerField(),
        ),
    )
    if player:
        to_play = ScheduledMatchParticipant.objects.filter(
            player=player,
            scheduled_match__championship_id=OuterRef("pk"),
            scheduled_match__match__winner_side__isnull=True,
        ).order_by(
            "scheduled_match__scheduled_date", "scheduled_match__scheduled_time",
            "scheduled_match_id",
        ).annotate(
            opponent_entry=Case(
                When(side=Side.ONE, then=F("scheduled_match__side2_entry_id")),
                default=F("scheduled_match__side1_entry_id"),
            )
        )
        queryset = queryset.annotate(
            next_date=Subquery(to_play.values("scheduled_match__scheduled_date")[:1]),
            next_opponent_entry=Subquery(to_play.values("opponent_entry")[:1]),
        )
    return queryset.order_by("section", "-start_date", "-created_at")


def dress_list(championships, player):
    """Attach what a row prints: status, position, next opponent, winner."""
    championships = list(championships)
    played = [c for c in championships if c.status in (Status.IN_PROGRESS, Status.COMPLETED)]
    matches = {c.pk: [] for c in played}
    if played:
        for match in Match.all_objects.filter(championship__in=played).annotate(
            waiting=awaiting_confirmation()
        ):
            matches[match.championship_id].append(match)

    for championship in championships:
        entries = dress_entries(championship)
        championship.section_title = SECTIONS[championship.section]
        championship.status_text = status_label(championship)
        championship.entry_count = len(entries)
        championship.is_mine = _entry_of(player, entries) is not None
        standings = (
            championship.get_standings(entries, matches[championship.pk])
            if championship.pk in matches else []
        )
        championship.winner = _winner(championship, standings)
        championship.position = championship.next_opponent = None
        if championship.section == YOURS:
            championship.position = _standing_of(_entry_of(player, entries), standings)
            if championship.next_date:
                championship.next_opponent = next(
                    (e.cached_label for e in entries if e.pk == championship.next_opponent_entry),
                    "Unknown player",
                )
    return championships


# --- One championship -------------------------------------------------------

def page_context(championship, player, *, matches, fixtures, sees_all):
    """Everything the page prints. `matches` carry `waiting`, and both lists
    have been through `views.cache_side_players`."""
    entries = dress_entries(championship)
    my_entry = _entry_of(player, entries)
    standings = championship.get_standings(entries, matches)
    # A winner is enough: a result may not be confirmed yet (championships.md).
    results = [m for m in matches if m.winner_side is not None]
    # Someone outside the championship gets a 404 on its matches (MatchManager).
    can_open = sees_all or my_entry is not None

    by_pk = {m.pk: m for m in matches}
    for fixture in fixtures:
        fixture.result = by_pk.pop(fixture.match_id, None)
        fixture.is_played = bool(fixture.result and fixture.result.winner_side)
        plays = player is not None and (
            player in fixture.cached_team1_players or player in fixture.cached_team2_players
        )
        fixture.is_mine = plays
        # Same rule as ScheduledMatchConvertView, which turns others away.
        fixture.can_record = fixture.match_id is None and (sees_all or plays)

    my_next = None
    if championship.status in (Status.SCHEDULED, Status.IN_PROGRESS):
        my_next = min(
            (f for f in fixtures if f.is_mine and not f.is_played),
            key=lambda f: (f.scheduled_date, f.scheduled_time, f.pk),
            default=None,
        )
    if my_next:
        mine_is_one = player in my_next.cached_team1_players
        my_next.opponents = (
            my_next.cached_team2_players if mine_is_one else my_next.cached_team1_players
        )
        my_next.opponent_label = (
            format_side_label(my_next.opponents) or "Unknown player"
        )

    return {
        "status_text": status_label(championship),
        "entries": entries,
        "participants_count": len(entries),
        "my_entry": my_entry,
        "my_position": _standing_of(my_entry, standings),
        "standings": standings,
        "has_standings": any(row["played"] for row in standings),
        "winner": _winner(championship, standings),
        "my_next": my_next,
        "total_scheduled": len(fixtures),
        "played_count": sum(f.is_played for f in fixtures),
        "waiting_count": sum(m.waiting for m in results),
        "rounds": _rounds(fixtures),
        "other_matches": list(by_pk.values()),
        "can_open_matches": can_open,
        "matrix_rows": _matrix(standings, results),
        "has_results": bool(results),
    }


def _rounds(fixtures):
    numbers = {}
    for fixture in fixtures:
        numbers.setdefault(fixture.round_number or 0, []).append(fixture)
    rounds = []
    for number, rows in sorted(numbers.items()):
        dates = {row.scheduled_date for row in rows}
        rounds.append({
            "number": number,
            "fixtures": rows,
            "played": sum(row.is_played for row in rows),
            "date": min(dates),
            "many_dates": len(dates) > 1,
        })
    if rounds:
        current = next((r for r in rounds if r["played"] < len(r["fixtures"])), rounds[-1])
        for item in rounds:
            item["is_open"] = len(rounds) <= MAX_OPEN_ROUNDS or item is current
    return rounds


def _matrix(standings, results):
    """One row per entry, in standings order; a cell is the row's match as
    side 1, so the return leg is in the opponent's row."""
    scores = {
        (m.side1_entry_id, m.side2_entry_id): {
            "score": f"{m.team1_score_cache}-{m.team2_score_cache}",
            "own": m.team1_score_cache,
            "theirs": m.team2_score_cache,
            "won": m.winner_side == Side.ONE,
            "match_pk": m.pk,
        }
        for m in results
    }
    entries = [row["entry"] for row in standings]
    return [
        {
            "team": entry,
            "entry": entry,
            "display_name": entry.cached_label,
            "cells": [
                {"self": True} if other.pk == entry.pk
                else scores.get((entry.pk, other.pk)) or {"pending": True}
                for other in entries
            ],
        }
        for entry in entries
    ]
