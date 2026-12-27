"""Cache invalidation utilities for TTStats.

**Every key carries the club it was built for.** A correctly-scoped query served
from a cache entry another club warmed is still a leak, and it is the one kind
of leak a test suite running against a cold cache will never see. So the club id
goes in the key *prefix* -- prefix rather than suffix so `cache_control --stats`
can group by club and a future targeted flush is possible.

The generation-counter pattern is kept, because it is the right design: it
*versions* keys rather than deleting every filter variant, which would otherwise
mean enumerating the cross-product of season x format x top_x. It is
now per club, so a match in Club A no longer invalidates Club B's leaderboard.

With the `clubs` flag off, `club_prefix()` returns the empty string and every
key is byte-identical to its pre-tenancy shape.
"""
import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

# Used when there IS a viewer and they belong to no club. It must not collide
# with a real club's namespace -- a club id is an integer, so this never can --
# and it must not collide with the flag-off namespace either, or a clubless
# user could be served the unscoped payload.
NO_CLUB = "noclub"


def club_prefix(club=None):
    """The namespace component for `club`, or for the current request's club.

    Returns "" when the flag is off, so keys keep their pre-tenancy shape and
    hit rates are unchanged.
    """
    from pingpong import flags
    from ttstats.middleware import get_current_club, get_current_user

    if not flags.is_enabled("clubs", get_current_user()):
        return ""

    if club is None:
        club = get_current_club()

    return f"club{club.pk}:" if club is not None else f"{NO_CLUB}:"


def leaderboard_generation_key(club=None):
    """The per-club generation counter.

    Deliberately not `leaderboard_generation` with a suffix: the old global key
    must never be readable by a new-format request. A deploy leaves old keys in
    Redis, and an ambiguous overlap is how one club gets served another's
    payload for the remainder of a TTL.
    """
    prefix = club_prefix(club)
    return f"{prefix}leaderboard_generation" if prefix else "leaderboard_generation"


# Every rating key carries this infix. It dates from when Elo and Glicko-2
# entries coexisted; kept after KAN-73 so an Elo-shaped entry left in a cache
# from before the retirement (an int nav rank, say) can never be read as a
# Glicko payload.
RATING_INFIX = "g2_"

# The leaderboard's `season` parameter for the all-time table (ratings.ALL_TIME).
ALL_TIME_SEASON = "all"


def leaderboard_key(scope, top_x):
    """The table for one scope: `{club}leaderboard_{gen}_g2_season{id|all}_{fmt}_{top}`.

    `scope` is a RatingScope. The generation is read here, so a bump of the
    club's counter retires every entry at once.
    """
    prefix = club_prefix()
    generation = cache.get(leaderboard_generation_key(), 0)
    season = scope.season_id or ALL_TIME_SEASON
    return (
        f'{prefix}leaderboard_{generation}_{RATING_INFIX}season{season}'
        f'_{scope.format}_{top_x}'
    )


def player_rank_key(player):
    """A player's nav reading (rating, RD, rank). Namespaced by the player's club."""
    return f'{club_prefix(player.club)}{RATING_INFIX}player_rank_{player.pk}'


def rating_history_key(player):
    """A player's rating-history chart series."""
    return f'{club_prefix(player.club)}{RATING_INFIX}rating_history_{player.pk}'


# Every player and head-to-head record key carries this infix. Entries written
# before KAN-172 could hold one viewer's slice of the record (or, for a pair,
# the other player's side of it) and survive a deploy in Redis, so they must
# never be readable again. Change it if the meaning of these entries changes.
RECORD_INFIX = "r2_"


def player_stats_key(player):
    """A player's aggregates: played, won, lost, win rate, streaks.

    Namespaced by the player's OWN club, not the viewer's -- these numbers
    summarise that player, so keying on the viewer would mean one entry per
    viewer and a hit rate near zero. The value must therefore be computed from
    the player's whole record in that club, never a viewer-filtered manager.
    """
    return f'{club_prefix(player.club)}{RECORD_INFIX}player_stats_{player.pk}'


def player_point_stats_key(player):
    """A player's folded point-level record (KAN-30). Same rules as
    `player_stats_key`."""
    return f'{club_prefix(player.club)}{RECORD_INFIX}player_point_stats_{player.pk}'


def job_lock_key(name):
    """The overlap lock for one scheduled job (KAN-37).

    Deliberately carries no club: a job runs once for the whole deployment,
    and a lock per club would let two runs overlap.
    """
    return f'job_lock:{name}'


def notification_count_key(user_id, scope, day):
    """A user's push count for one UTC day: per kind, or ``all`` (KAN-38).

    Deliberately carries no club: the limit protects a person, and a player
    in two clubs must not get two daily budgets. The date is in the key, so a
    new day is a new counter regardless of the TTL.
    """
    return f'notif_count:{day:%Y%m%d}:u{user_id}:{scope}'


# --- Shared live scoring: the long-poll (KAN-168) ----------------------------

# How long a published rev outlives its last op. A key that expired reads
# None, which the waiter treats as "don't know" (and the view re-seeds it), so
# this only bounds how long a finished match's key lingers.
LIVE_REV_TTL = 6 * 60 * 60

# Backends whose entries live in one process. On these an op committed by
# another worker never reaches this worker's key, so the long-poll falls back
# to re-reading the database.
_PER_PROCESS_BACKENDS = (
    "django.core.cache.backends.locmem.LocMemCache",
    "django.core.cache.backends.dummy.DummyCache",
)


def live_rev_key(match_pk):
    """The last committed ``Match.live_rev`` of a live match.

    Written by ``live_ops`` on commit, read by held ``/live/state/``
    requests every tick. A match pk is unique, but every key carries its
    club; the writer and the reader are both requests scoped to the
    match's club, so the viewer's prefix is the match's.
    """
    return f"{club_prefix()}live_rev_{match_pk}"


def live_poll_key(match_pk, user_pk):
    """Marker held while one user's long-poll on one match waits: a second
    concurrent one is answered 204 at once instead of taking a thread."""
    return f"{club_prefix()}live_poll_{match_pk}_{user_pk}"


def cache_is_shared():
    """True when every worker reads the same cache (Redis)."""
    from django.conf import settings

    backend = settings.CACHES.get("default", {}).get("BACKEND", "")
    return backend not in _PER_PROCESS_BACKENDS


def h2h_key(player1, player2):
    """The head-to-head page's figures, **as seen from player1's side**.

    Order matters: A-B and B-A are two entries, because the blob holds
    "player1 wins", margins and scores already turned towards player1.
    `h2h_keys` lists both for invalidation.

    Read and written only for viewers who see every match of the pair (see
    `HeadToHeadStatsView`); anyone else's figures are never cached.
    """
    return f'{club_prefix(player1.club)}{RECORD_INFIX}h2h_{player1.pk}_{player2.pk}'


def h2h_keys(player1, player2):
    """Every head-to-head entry a match between these two makes stale."""
    return [
        h2h_key(player1, player2),
        h2h_key(player2, player1),
        h2h_point_stats_key(player1, player2),
    ]


def h2h_point_stats_key(player1, player2):
    """The point-level head-to-head fold for a pair, order-independent (the
    value is keyed by player pk). Same viewers as `h2h_key`."""
    low, high = sorted([player1.pk, player2.pk])
    return f'{club_prefix(player1.club)}{RECORD_INFIX}h2h_point_stats_{low}_{high}'


def invalidate_match_caches(match):
    """
    Invalidate all caches related to a match.
    Call from signals when matches are created/updated/confirmed.
    """
    side1, side2 = match.sides()

    # A player's stats key is namespaced by the club whose data it summarises,
    # which for a player is their own club -- not the club of whoever is
    # looking. Otherwise the same player has one cache entry per viewer.
    keys_to_delete = []
    for player in side1 + side2:
        prefix = club_prefix(player.club)
        keys_to_delete.append(player_stats_key(player))
        keys_to_delete.append(f'{prefix}pending_matches_{player.pk}')
        keys_to_delete.extend(_rating_keys(player))
        keys_to_delete.append(player_point_stats_key(player))

    # Invalidate head-to-head cache (singles only)
    if len(side1) == 1 and len(side2) == 1:
        keys_to_delete.extend(h2h_keys(side1[0], side2[0]))

    # Invalidate the club-wide dashboard caches.
    for club in _clubs_touched_by(match, side1 + side2):
        prefix = club_prefix(club)
        keys_to_delete.extend([
            f'{prefix}dashboard_total_players',
            f'{prefix}dashboard_total_matches',
            f'{prefix}live_championships_count',
        ])
        invalidate_leaderboard(club=club)

    cache.delete_many(keys_to_delete)
    logger.debug('Invalidated %d cache keys for match %s', len(keys_to_delete), match.pk)


def _rating_keys(player):
    """Every per-player rating key."""
    return [player_rank_key(player), rating_history_key(player)]


def _clubs_touched_by(match, players):
    """Every club with a stake in this match.

    A cross-club match invalidates **both** clubs. The UI forbids building one,
    but they are representable at the DB level by design (KAN-12), and a
    half-invalidated cross-club match leaves one side reading a stale table.

    Returns [None] when nothing has a club, which yields the flag-off /
    no-club namespace and keeps the pre-tenancy behaviour intact.
    """
    clubs = {p.club for p in players if p.club_id}
    if match.club_id:
        clubs.add(match.club)
    return list(clubs) or [None]


def invalidate_player_caches(player):
    """
    Invalidate all caches related to a player.
    Call when player is created/updated/deleted.
    """
    prefix = club_prefix(player.club)
    keys_to_delete = [
        player_stats_key(player),
        f'{prefix}pending_matches_{player.pk}',
        f'{prefix}dashboard_total_players',
        player_point_stats_key(player),
        *_rating_keys(player),
    ]

    invalidate_leaderboard(club=player.club)

    cache.delete_many(keys_to_delete)
    logger.debug('Invalidated caches for player %s', player.pk)


def invalidate_leaderboard(club=None):
    """Invalidate one club's leaderboard variants by bumping its generation.

    `club=None` with the flag on means the current request's club; with the
    flag off it means the single global counter, exactly as before.
    """
    key = leaderboard_generation_key(club)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=None)


def invalidate_all_leaderboards():
    """Bump the leaderboard generation of every club (and the club-less namespace).

    Used by `cache_control --bump-leaderboard` after an environment flag flip.
    Returns how many counters were bumped.
    """
    from .models import Club

    invalidate_leaderboard(club=None)
    count = 1
    for club in Club.objects.all():
        invalidate_leaderboard(club=club)
        count += 1
    return count


def invalidate_all_caches():
    """Clear all TTStats caches. Use for testing or major data migrations."""
    cache.clear()


def get_cache_stats():
    """Get cache statistics for debugging. Requires django-redis backend."""
    try:
        from django_redis import get_redis_connection
        con = get_redis_connection("default")
        info = con.info()
        hits = info.get('keyspace_hits', 0)
        misses = info.get('keyspace_misses', 0)
        total = hits + misses
        return {
            'keys': con.dbsize(),
            'memory': info.get('used_memory_human', 'Unknown'),
            'hits': hits,
            'misses': misses,
            'hit_rate': (hits / total * 100) if total > 0 else 0,
        }
    except ImportError:
        return {'error': 'django-redis not available (using LocMemCache)'}
    except Exception as e:
        return {'error': str(e)}


def get_cache_stats_by_club():
    """Key counts grouped by club namespace. Requires django-redis.

    This is why the club id is a prefix rather than a suffix: `club7:*` is a
    scannable pattern, and `*:club7` is not.
    """
    try:
        from django_redis import get_redis_connection

        con = get_redis_connection("default")
        counts = {}
        for raw in con.scan_iter(match="*", count=500):
            key = raw.decode(errors="ignore") if isinstance(raw, bytes) else raw
            # django-redis prefixes with "<KEY_PREFIX>:<version>:"
            tail = key.split(":", 2)[-1]
            namespace = tail.split(":", 1)[0] if ":" in tail else "(global)"
            if not (namespace.startswith("club") or namespace == NO_CLUB):
                namespace = "(global)"
            counts[namespace] = counts.get(namespace, 0) + 1
        return counts
    except ImportError:
        return {'error': 'django-redis not available (using LocMemCache)'}
    except Exception as e:
        return {'error': str(e)}
