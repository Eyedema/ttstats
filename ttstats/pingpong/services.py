"""Write-side helpers shared by the match/scheduled-match views."""
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Case, Q, Value, When
from django.utils import timezone

from . import live_scoring
from .cache_utils import invalidate_match_caches
from .models import (
    ChampionshipEntry,
    Game,
    LiveLobby,
    LiveScorer,
    Match,
    MatchConfirmation,
    MatchParticipant,
    ScheduledMatchParticipant,
    Side,
)


logger = logging.getLogger(__name__)

# A second "Rematch" on the same match within this window is a double tap.
REMATCH_WINDOW = timedelta(minutes=2)


def confirm_as_participant(match, player) -> bool:
    """Record ``player``'s agreement with the result; False if not in the match."""
    if not match.participants.filter(player=player).exists():
        return False
    with transaction.atomic():
        # Two people confirming at the same moment: without the lock neither
        # transaction sees the other's row, so neither finds the match
        # confirmed and it stays unconfirmed. Taken before the insert, whose
        # foreign keys lock rows the ratings step needs. all_objects, keyed on
        # a match the caller already authorized.
        Match.all_objects.select_for_update().get(pk=match.pk)
        # get_or_create: confirming twice is a no-op, never a second row.
        MatchConfirmation.objects.get_or_create(match=match, player=player)
    return True


def confirm_finisher(match, player):
    """Whoever sends the request that finishes a match attests its score.

    Call it inside that request's POST (CSRF-checked): the GET of
    match_confirm writes nothing. Its own savepoint, and failures are logged:
    like the point log, scoring wins over recording, and the player can still
    tap Confirm on the match page.
    """
    try:
        with transaction.atomic():
            confirm_as_participant(match, player)
    except Exception:
        logger.exception("Could not confirm match %s for its finisher", match.pk)


def set_match_sides(match, side1_players, side2_players):
    """Replace a match's participants with the given players."""
    _set_sides(match, MatchParticipant, "match", side1_players, side2_players)


def replace_games(match, games):
    """Make ``games`` the match's whole list of games, in one step.

    ``games`` is ``[{"number", "side1", "side2"}]``, already validated by the
    caller, which must also hold the match's row lock.

    Never do this as a loop over ``Game.save()``: each of those saves the
    match, so replacing several games passes through states nobody entered.
    Correcting A, B to B, A in a best of 3 holds B, B for a moment, which
    declares a winner and asks for confirmations, and ``recompute()`` never
    clears a winner again. Hence bulk writes, then exactly one
    ``match.save()`` that sees the finished list.

    Kept rows keep their pk and ``duration_minutes``.
    """
    with transaction.atomic():
        # all_objects, keyed on a match the caller has already authorized.
        stored = {g.game_number: g for g in Game.all_objects.filter(match=match)}
        wanted = {g["number"]: (g["side1"], g["side2"]) for g in games}

        removed = [g.pk for number, g in stored.items() if number not in wanted]
        if removed:
            Game.all_objects.filter(pk__in=removed).delete()

        added, changed = [], []
        for number, scores in wanted.items():
            game = stored.get(number)
            if game is None:
                game = Game(match=match, game_number=number)
                added.append(game)
            elif (game.team1_score, game.team2_score) != scores:
                changed.append(game)
            else:
                continue
            game.team1_score, game.team2_score = scores
            game.set_winner_from_scores()
        Game.all_objects.bulk_create(added)
        Game.all_objects.bulk_update(
            changed, ["team1_score", "team2_score", "winner_side"]
        )

        match.live_rev += 1
        match.save()
        # Bulk writes send no Game post_save, which is what usually does this.
        invalidate_match_caches(match)


def create_live_match(
    match, *, scorekeeper, side1_players, side2_players, can_score_both=True
):
    """Save an unsaved ``Match`` as a live match, with its host scorer row.

    The one way a live match comes into existence (KAN-149): the "Score live"
    branch of ``MatchCreateView`` and the join flow (KAN-152) both call it.
    The caller builds ``match`` with its own fields (best of, location, an
    explicit ``club`` when the viewer's active club may differ); this sets the
    live fields, writes the sides, recomputes, and creates the host
    ``LiveScorer`` on the scorekeeper's side (side 1 for a scorekeeper who is
    not playing). ``can_score_both`` is True for a solo scorer; a shared match
    passes False and adds the guest row itself.
    """
    with transaction.atomic():
        match.is_live = True
        match.scorekeeper = scorekeeper
        match.live_state = live_scoring.initial_state(match.best_of)
        match.save()
        set_match_sides(match, side1_players, side2_players)
        match.save()  # recompute now that the sides exist
        side = (
            Side.TWO
            if any(p.pk == scorekeeper.pk for p in side2_players)
            else Side.ONE
        )
        LiveScorer.objects.create(
            match=match,
            player=scorekeeper,
            side=side,
            role=LiveScorer.Role.HOST,
            can_score_both=can_score_both,
            last_seen_at=timezone.now(),
        )
    return match


def create_rematch(source, *, by, live):
    """Start the same match again: same sides, format and location, played now.

    The caller has checked that ``by`` played in ``source`` and that
    ``source.is_rematchable``. ``live`` is ignored for doubles, which cannot
    be scored live. The club is stamped from the viewer by ``ClubStampedMixin``.

    Tapping twice returns the first rematch while it has no games. Another
    player's *live* rematch is not reused, because only its scorer can open
    the scoreboard; a non-live one is, because either player can record it.

    Asking for the other way of scoring switches that rematch over, unless its
    live scoring has started: the buttons sit side by side, and a wrong tap
    must not send the right one back to the wrong screen.
    """
    live = live and not source.is_double
    with transaction.atomic():
        # Serializes concurrent taps: the second one waits here, then finds
        # the first one's match. all_objects throughout, keyed on a match the
        # caller already authorized: the default manager hides live matches.
        Match.all_objects.select_for_update().get(pk=source.pk)
        recent = (
            Match.all_objects.filter(
                Q(scorekeeper=by) | Q(scorekeeper__isnull=True),
                rematch_of=source,
                created_at__gte=timezone.now() - REMATCH_WINDOW,
                games__isnull=True,
            )
            .order_by("-created_at")
            .first()
        )
        if recent is not None:
            return _switch_scoring(recent, by=by, live=live)

        match = Match(
            rematch_of=source,
            is_double=source.is_double,
            match_type=source.match_type,
            best_of=source.best_of,
            location=source.location,
        )
        # sides(), not side1_players: that one goes through the club-scoped
        # Player manager and would silently drop a player who changed club.
        side1, side2 = source.sides()
        if live:
            return create_live_match(
                match, scorekeeper=by, side1_players=side1, side2_players=side2
            )
        match.save()
        set_match_sides(match, side1, side2)
        match.save()  # recompute now that the sides exist
        return match


def _switch_scoring(match, *, by, live):
    """Make a rematch without games live or not live, as last asked for."""
    # The scoreboard writes under this lock too, so "not started" stays true.
    match = Match.all_objects.select_for_update().get(pk=match.pk)
    if match.is_live == live or (match.live_state or {}).get("started"):
        return match
    side1, side2 = match.sides()
    if live:
        return create_live_match(
            match, scorekeeper=by, side1_players=side1, side2_players=side2
        )
    match.live_scorers.all().delete()
    match.is_live = False
    match.live_state = None
    match.scorekeeper = None
    match.save()
    return match


def open_lobby(host, *, best_of, location=None, open_to_club=True):
    """Open a shared-scoring lobby for ``host`` (KAN-151), closing any other.

    At most one open lobby per host: an earlier open one is cancelled (or
    marked expired, if it already was) in the same transaction, and a partial
    unique constraint backs that up. Two simultaneous creates for one host
    can still collide on the constraint; the loser retries once and wins.
    The club is stamped from the viewer by ``ClubStampedMixin``.
    """
    for attempt in (1, 2):
        try:
            with transaction.atomic():
                now = timezone.now()
                # all_objects, keyed on the host: a lobby the host left open
                # while viewing another club must close too (KAN-24 audit).
                LiveLobby.all_objects.filter(
                    host=host, status=LiveLobby.Status.OPEN
                ).update(
                    status=Case(
                        When(expires_at__lte=now, then=Value(LiveLobby.Status.EXPIRED)),
                        default=Value(LiveLobby.Status.CANCELLED),
                    )
                )
                lobby = LiveLobby(
                    host=host,
                    best_of=best_of,
                    location=location,
                    open_to_club=open_to_club,
                    created_at=now,
                )
                lobby.save()
                return lobby
        except IntegrityError:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")  # pragma: no cover


def cancel_lobby(lobby):
    """Cancel ``lobby`` if it is still open. True if this call cancelled it.

    Conditional, like the join's claim, so a cancel racing a join cannot
    un-join a lobby that already has a match.
    """
    cancelled = LiveLobby.all_objects.filter(
        pk=lobby.pk, status=LiveLobby.Status.OPEN
    ).update(status=LiveLobby.Status.CANCELLED)
    if cancelled:
        lobby.status = LiveLobby.Status.CANCELLED
    return bool(cancelled)


def start_shared_match(lobby, joiner_player, request):
    """Claim ``lobby`` for ``joiner_player`` and create the shared live match.

    Returns the match, or None when the lobby was no longer open (another
    joiner won, the host cancelled, it expired). The caller has already
    checked that the joiner may join (a member of the lobby's club, not the
    host).

    The claim is a conditional ``.update()``: two simultaneous joins cannot
    both win, because only one UPDATE matches ``status=open``. The match is
    created through ``create_live_match`` like any live match, with
    ``club=lobby.club`` **explicitly** (the joiner's active club may be
    another of theirs): host on side 1 (role host), joiner on side 2 (role
    guest), both ``can_score_both=False``. The joiner's active club becomes
    the lobby's, so the scoreboard's scoped lookup finds the match.
    """
    from ttstats.middleware import set_active_club

    host = lobby.host
    with transaction.atomic():
        claimed = LiveLobby.all_objects.filter(
            pk=lobby.pk,
            status=LiveLobby.Status.OPEN,
            expires_at__gt=timezone.now(),
        ).update(status=LiveLobby.Status.JOINED)
        if not claimed:
            return None
        match = create_live_match(
            Match(best_of=lobby.best_of, location=lobby.location, club=lobby.club),
            scorekeeper=host,
            side1_players=[host],
            side2_players=[joiner_player],
            can_score_both=False,
        )
        LiveScorer.objects.create(
            match=match,
            player=joiner_player,
            side=Side.TWO,
            role=LiveScorer.Role.GUEST,
            can_score_both=False,
            last_seen_at=timezone.now(),
        )
        LiveLobby.all_objects.filter(pk=lobby.pk).update(match=match)
    lobby.status = LiveLobby.Status.JOINED
    lobby.match = match
    if lobby.club is not None:
        set_active_club(request, lobby.club)
    return match


def set_scheduled_match_sides(scheduled_match, side1_players, side2_players):
    _set_sides(
        scheduled_match,
        ScheduledMatchParticipant,
        "scheduled_match",
        side1_players,
        side2_players,
    )


def _set_sides(parent, participant_model, parent_field, side1_players, side2_players):
    participant_model.objects.filter(**{parent_field: parent}).delete()
    participant_model.objects.bulk_create([
        participant_model(**{parent_field: parent}, player=player, side=side)
        for side, players in (
            (Side.ONE, side1_players),
            (Side.TWO, side2_players),
        )
        for player in players
    ])
    # `Match.sides()` memoizes these rows. Rewriting them without saying so
    # leaves the caller holding the previous line-up -- and this is the one
    # path in the app that rewrites them.
    if hasattr(parent, "invalidate_participant_cache"):
        parent.invalidate_participant_cache()


def link_championship_entries(obj):
    """Point side1_entry / side2_entry at the entries matching each side.

    Runs on save for anything in a championship whose entry links are not set
    yet, so converting a scheduled match, using the admin or building one in a
    factory all end up linked without each remembering to. Already-set links
    are left alone.
    """
    if not obj.championship_id:
        return
    if obj.side1_entry_id and obj.side2_entry_id:
        return

    entries = ChampionshipEntry.objects.filter(
        championship_id=obj.championship_id
    ).prefetch_related("members")
    by_members = {
        frozenset(m.player_id for m in entry.members.all()): entry
        for entry in entries
    }

    updates = {}
    for attr, side in (("side1_entry", Side.ONE), ("side2_entry", Side.TWO)):
        if getattr(obj, f"{attr}_id"):
            continue
        key = frozenset(
            p.player_id for p in obj.participants.all() if p.side == side
        )
        entry = by_members.get(key)
        if entry is not None:
            updates[attr] = entry

    if not updates:
        return

    type(obj).all_objects.filter(pk=obj.pk).update(
        **{f"{attr}_id": entry.pk for attr, entry in updates.items()}
    )
    for attr, entry in updates.items():
        setattr(obj, attr, entry)
