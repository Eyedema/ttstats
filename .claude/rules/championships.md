---
paths:
  - "ttstats/pingpong/championship_scheduling.py"
  - "ttstats/pingpong/championships.py"
  - "ttstats/pingpong/models.py"
  - "ttstats/pingpong/views.py"
  - "ttstats/pingpong/templates/pingpong/championship*.html"
  - "ttstats/pingpong/templates/pingpong/_championship*.html"
  - "ttstats/pingpong/tests/test_championship*.py"
  - "ttstats/pingpong/tests/test_cups.py"
  - "ttstats/pingpong/tests/test_cup_player_forms.py"
---

# Championships

- Championship views use `Match.all_objects` / `ScheduledMatch.all_objects` --
  participants see every championship match. Transitively club-safe because the
  championship came through the scoped manager.
- `ScheduledMatchConvertView.form_valid()` sets `match.championship` when
  converting a championship scheduled match.
- `check_completion()` moves to `completed` when all scheduled matches are
  converted, won and confirmed. The winner is checked on its own: a match
  nobody verified plays in counts as confirmed before it is played. **Two
  callers, both needed**: the `MatchConfirmation` post_save, and
  `handle_match_completion` for a match confirmed as it finishes (the
  auto-confirm `bulk_create`, or no verified player at all), which fires no
  confirmation signal.
- **Starting is claimed with a conditional `.update()`** (registration ->
  scheduled) inside one transaction with `generate_schedule()`; a failed
  schedule rolls the claim back. Never decide on the in-memory status: a
  double tap would build the schedule twice.
- Round-robin pairing is pure (`round_robin_rounds`, `round_robin_double_rounds`
  in `championship_scheduling.py`): circle method, home + away.
- Entrants are `ChampionshipEntry` + `ChampionshipEntryMember`. The denormalized
  `championship` FK on the member row enforces one entry per player. Register
  via `championship.register_entry(players)`.
- **`generate_schedule()` uses `bulk_create`, which bypasses `post_save`**, so it
  builds `ScheduledMatchParticipant` rows explicitly. Any new bulk path must too.

## The Cups list and page (KAN-180)

- `championships.py` arranges both pages from prefetched rows, so the number of
  queries does not grow with entrants or matches (`test_cups.py`). Print
  `entry.cached_label` / `cached_players`; `str(entry)` and `entry.players` query.
- **Standings count confirmed results, everything else counts winners**
  (`winner_side`: progress, matrix, schedule). `awaiting_confirmation()` is
  `not match_confirmed` as SQL; annotate it instead of asking per match.
- List sections (yours, open, running, upcoming, past) are sorted in SQL
  (`for_list`) because the list is paginated.
- Someone outside a public championship gets a 404 on its matches, so they see
  scores without links. "Record" shows only to who may convert the match.
- Register and leave are POST forms that htmx swaps as `#cup` out of the page
  they redirect to. Flash messages are printed inside `#cup` for htmx only.
- `_championship_participants.html` is the *create form's* picker, not the
  page's list of entrants.
- **The create form has no script** (KAN-184): a `:has()` rule on the "Open to
  the whole club" checkbox hides `data-when="public"` (the deadline) or
  `"private"` (the picker). A part with an error drops its `data-when`. Only
  optional fields are folded, and `ChampionshipCreateForm.clean()` puts each
  rule on a field. `test_cup_player_forms.py`, `cup-player-forms*.spec.js`.
- E2E: `e2e-cups` (`cups.json`), alone in its own club. `cups*.spec.js`.
