---
paths:
  - "ttstats/pingpong/models.py"
  - "ttstats/pingpong/signals.py"
  - "ttstats/pingpong/services.py"
  - "ttstats/pingpong/achievements.py"
  - "ttstats/pingpong/rating_pipeline.py"
  - "ttstats/pingpong/rating_replay.py"
  - "ttstats/pingpong/management/commands/recalculate_ratings.py"
  - "ttstats/pingpong/match_state.py"
  - "ttstats/pingpong/notifications.py"
  - "ttstats/pingpong/tests/test_match_save_performance.py"
---

# The match-completion write path

Saving the winning Game fans out through three `post_save` receivers, the rating
pipeline and eleven achievement checkers. Its query count must stay **flat in
the players' match history**: `tests/test_match_save_performance.py` pins both
a ceiling and the slope, and the slope is the one that matters.

## Memos, and their invalidation contract

- **`Match.sides()`** returns both sides as lists from one memoized query (or
  the `participants` prefetch). `players_on()` is still a queryset and costs a
  round trip per call. **`all_players` is a list.**
- **`Match._confirmation_state()`** answers verified-side-1, verified-side-2 and
  confirmed-ids in one annotated query. The
  `player__user__profile__email_verified` LEFT JOIN yields NULL for a player with
  no account, which must keep reading as "not verified".
- **Anything that rewrites participant or confirmation rows must invalidate**:
  `services.set_match_sides` calls `invalidate_participant_cache()`, the
  `MatchConfirmation` signal calls `invalidate_confirmation_state()`, and
  `refresh_from_db()` drops both. A stale memo is worse than the queries saved.
- **`Match.from_db` records the persisted `winner_side`**, so
  `track_match_winner_change` does not re-read the row (a re-read through the
  scoped manager raises `DoesNotExist` for a match the viewer can't see and
  skips the pipeline). `save()` updates the recorded value afterwards.

## Rematch (KAN-127)

- **`services.create_rematch` is the only way to replay a match**, and
  `Match.is_rematchable` the only statement of which matches allow it (winner,
  no championship, both sides complete). The buttons (`_rematch_button.html`)
  ask `Match.can_rematch(player)`; never re-derive it.
- It is idempotent for two minutes, under a row lock on the source. **Query
  rematches with `Match.all_objects.filter(rematch_of=...)`**: the `rematches`
  accessor uses the default manager and hides live ones.
- The endpoint takes `live=1` (scoreboard, singles) or `games=1` (between-games
  recorder, doubles too); with neither it opens match detail. Asking for the
  other one switches an unstarted rematch over instead of making a second.

## Ratings, achievements, notification: in that order (KAN-181)

- **`signals._settle_if_confirmed` is the only caller of the three steps**, and
  every handler that can find a match confirmed goes through it: winner set
  (auto-confirm), a later Match save, a new `MatchConfirmation`. The push is
  claimed once per match, so claiming it before the awards exist would leave
  them out of the message for good.
- `award_match_achievements` never raises and does nothing once
  `result_notified_at` is set. One savepoint per player; the insert ignores
  conflicts, because two confirmations can award at the same moment.
- **`services.confirm_as_participant` locks the match row before it inserts.**
  Without it two simultaneous transactions each see only their own row, and
  the match stays unconfirmed.
- **`achievements.match_unlocks(match)` is the one reader of "what did this
  match earn"** (match page, push, Today; result cards later): one query, `[]`
  until confirmed, highest tier per group, best first. `unlock_summary` words it.

## Achievements

- **`achievements.PlayerContext` is built once per player** and passed to every
  checker. Checkers take `(player, match, ctx=None)` and build their own when
  called directly.
- `match.games.count()` and `.order_by()` bypass the prefetch cache. Use
  `len(match.games.all())` and rely on `Game.Meta.ordering`.

## Result notification

- `match_state.py` holds the pure decisions: `winner_side()`,
  `side_confirmed()`, `confirmation_complete()`, `should_auto_confirm()`.
- **`Match.result_notified_at` makes the result push exactly-once**:
  `notify_match_confirmed` claims the match with a conditional `.update()`.
  Never set the field by hand.

## Replay

- **`rating_replay.py` is the only history traversal**: confirmed (`is_confirmed`)
  matches with a winner, not live, ordered `date_played, created_at, pk`,
  streamed in chunks. `recalculate_ratings` uses it; a second ordering is how
  two honest rebuilds disagree.
