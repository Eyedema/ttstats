"""The between-games recorder: game scores only, two taps per game.

The page (``MatchGamesView``) holds the whole list of games on the phone;
``MatchGamesSyncView`` applies that list only if the state it was based on is
still current. The match is an ordinary non-live one, so completion,
confirmation and ratings are the existing pipeline, run once by
``services.replace_games``. Why it is shaped this way:
``docs/decisions/between-games.md``.
"""

import json
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, render, resolve_url
from django.urls import reverse
from django.views import View

from . import live_scoring, match_state, offline
from .models import Game, Match, Side
from .services import replace_games

# Shape limits on what a phone may post, not rules of the game: they keep an
# oversized integer from reaching the database.
MAX_GAME_NUMBER = 99
MAX_SCORE = 99

# The second pad ends here (32-30). Interface choice; anything higher goes
# through the old form.
LONG_PAD_MAX = 30


def _editable_match_or_404(request, pk):
    """A non-live match of the active club that this user may record.

    The default manager gives 404 to outsiders, other clubs (staff included)
    and live matches. A championship entrant can see matches they do not play
    in, hence the second check.
    """
    match = get_object_or_404(Match, pk=pk)
    if not match.user_can_edit(request.user):
        raise PermissionDenied
    return match


def _stored_games(match):
    # all_objects: the games of a match already authorized by pk.
    rows = Game.all_objects.filter(match_id=match.pk).order_by("game_number")
    return [
        {"number": g.game_number, "side1": g.team1_score, "side2": g.team2_score}
        for g in rows
    ]


def _state(request, match, games, redirect_url=None):
    """What both verbs answer, and what the page boots from."""
    finished = match.winner_side is not None
    if finished and redirect_url is None:
        redirect_url = reverse("pingpong:match_detail", args=[match.pk])
    return {
        # Whose session this is: not always the one the page was opened with.
        "user_id": request.user.pk,
        "rev": match.live_rev,
        "games": games,
        "best_of": match.best_of,
        "games_to_win": match_state.games_to_win(match.best_of),
        "finished": finished,
        "redirect_url": redirect_url,
        # A page the service worker served from its cache can carry a token
        # from an older secret (fetchTransport keeps this one).
        "csrf_token": get_token(request),
    }


def _finish_url(match, user):
    """Where the person who finished the match goes. ``match_confirm`` confirms
    on GET, so only a participant who agreed to this score is sent there."""
    if match.participants.filter(player__user_id=user.pk).exists():
        return reverse("pingpong:match_confirm", args=[match.pk])
    return reverse("pingpong:match_detail", args=[match.pk])


# --- parsing ------------------------------------------------------------------


def _is_int(value, low, high=None):
    # bool is an int subclass: ``true`` must not pass as 1.
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= low
        and (high is None or value <= high)
    )


def _parse_games(value):
    """``[{number, side1, side2}]`` sorted by number, or None if malformed."""
    if not isinstance(value, list):
        return None
    games = {}
    for row in value:
        if not isinstance(row, dict):
            return None
        number, side1, side2 = row.get("number"), row.get("side1"), row.get("side2")
        if (
            not _is_int(number, 1, MAX_GAME_NUMBER)
            or not _is_int(side1, 0, MAX_SCORE)
            or not _is_int(side2, 0, MAX_SCORE)
            or number in games
        ):
            return None
        games[number] = {"number": number, "side1": side1, "side2": side2}
    return [games[number] for number in sorted(games)]


def _parse_body(request):
    """``(user_id, base_rev, base_games, games, finish)``, or None if malformed."""
    try:
        body = json.loads(request.body)
    except (ValueError, RecursionError):  # bad JSON, bad UTF-8, a huge integer
        return None
    if not isinstance(body, dict):
        return None
    user_id, base_rev, finish = (
        body.get(key) for key in ("user_id", "base_rev", "finish")
    )
    base_games = _parse_games(body.get("base_games"))
    games = _parse_games(body.get("games"))
    if (
        not _is_int(user_id, 1)
        or not _is_int(base_rev, 0)
        or not isinstance(finish, bool)
        or base_games is None
        or games is None
    ):
        return None
    return user_id, base_rev, base_games, games, finish


def _is_decided(games, best_of):
    side1 = sum(g["side1"] > g["side2"] for g in games)
    side2 = sum(g["side2"] > g["side1"] for g in games)
    return match_state.winner_side(side1, side2, best_of) is not None


# --- views --------------------------------------------------------------------


class MatchGamesView(LoginRequiredMixin, View):
    """The recorder page."""

    template_name = "pingpong/match_games.html"

    def get(self, request, pk):
        match = _editable_match_or_404(request, pk)
        players = match.sides()
        sides = [
            {
                "number": int(side),
                "label": " & ".join(p.name for p in on_side) or f"Side {int(side)}",
                "hue": on_side[0].hue_class if on_side else f"hue-{int(side)}",
            }
            for side, on_side in zip((Side.ONE, Side.TWO), players)
        ]
        labels = [side["label"] for side in sides]
        losers = range(LONG_PAD_MAX + 1)
        pad = [(points, live_scoring.winner_points_for(points)) for points in losers]
        short_pad_size = live_scoring.DEUCE_AT + 1
        state = _state(request, match, _stored_games(match))
        response = render(
            request,
            self.template_name,
            {
                "match": match,
                "sides": sides,
                "short_pad": pad[:short_pad_size],
                "long_pad": pad[short_pad_size:],
                "bootstrap": state,
                "config": {
                    "match_pk": match.pk,
                    # Two accounts on one phone never share a record.
                    "user_id": request.user.pk,
                    "label": " vs ".join(labels),
                    "labels": labels,
                    "sync_url": reverse("pingpong:match_games_sync", args=[match.pk]),
                    "detail_url": reverse("pingpong:match_detail", args=[match.pk]),
                    "login_url": "{}?{}".format(
                        resolve_url(settings.LOGIN_URL),
                        urlencode({"next": request.get_full_path()}),
                    ),
                },
            },
        )
        # A finished match still answers 200, never a redirect: the phone may
        # hold a Finish whose answer was lost, or scores that differ, and only
        # this page can settle them. It is not kept for offline use, though:
        # without the identity header the service worker stores nothing.
        if not state["finished"]:
            response[offline.IDENTITY_HEADER] = offline.request_identity(request)
        return response


class MatchGamesSyncView(LoginRequiredMixin, View):
    """``GET``: the current state. ``POST``: replace the whole list of games.

    ``{user_id, base_rev, base_games, games, finish}``. The revision catches a delayed
    repeat; the contents catch the writers that do not bump it (the old game
    form, the admin). The order of the checks below is the contract.
    """

    def get(self, request, pk):
        match = _editable_match_or_404(request, pk)
        return JsonResponse(_state(request, match, _stored_games(match)))

    def post(self, request, pk):
        parsed = _parse_body(request)
        if parsed is None:
            return JsonResponse({"error": "malformed"}, status=400)
        user_id, *change = parsed
        # Another account signed in on this phone while the recorder was open.
        # Applying this would record, and on Finish confirm, in their name.
        # 401: the phone keeps the scores and asks to sign in.
        if user_id != request.user.pk:
            return JsonResponse({"error": "user"}, status=401)
        with transaction.atomic():
            return self._apply(request, pk, *change)

    def _apply(self, request, pk, base_rev, base_games, games, finish):
        match = _editable_match_or_404(request, pk)
        # Same order as the live endpoints: authorize, lock, refresh.
        get_object_or_404(Match.all_objects.select_for_update(), pk=match.pk)
        match.refresh_from_db()
        if match.is_live:
            raise Http404
        stored = _stored_games(match)

        def answer(status=200, error=None, redirect_url=None):
            state = _state(request, match, stored, redirect_url)
            if error:
                state["error"] = error
            return JsonResponse(state, status=status)

        if match.winner_side is not None:
            if finish and games == stored:  # a repeated Finish
                return answer(redirect_url=_finish_url(match, request.user))
            return answer(409, "finished")
        if games == stored and not finish:  # a repeat
            return answer()
        if base_rev != match.live_rev or base_games != stored:
            return answer(409, "conflict")

        # Only what this request adds or changes is judged: the admin, or an
        # older rule, may have left a scoreline today's rule refuses, and that
        # must not block the rest of the match.
        for game in games:
            if game not in stored and not live_scoring.is_valid_final_score(
                game["side1"], game["side2"]
            ):
                return JsonResponse({"error": "invalid score"}, status=400)
        if _is_decided(games[:-1], match.best_of):
            # With the state, so that a phone that missed a shorter "best of"
            # learns of it and can tell the user which game is one too many.
            return answer(409, "conflict")
        # Never complete a match on a request that did not say so (and the
        # other way round): "best of" may have been edited meanwhile.
        if _is_decided(games, match.best_of) != finish:
            return answer(409, "conflict")

        replace_games(match, games)
        stored = games
        return answer(redirect_url=_finish_url(match, request.user) if finish else None)
