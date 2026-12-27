# CLAUDE.md - TTStats Project Documentation

## Quick Reference

- **Project:** TTStats (Table Tennis Stats Tracker)
- **Stack:** Django 6.0, PostgreSQL 16, Redis 7, Tailwind CSS (v3, compiled), Docker
- **Python Version:** 3.12
- **Main App:** `ttstats/pingpong/`
- **Test Framework:** pytest + pytest-django + factory-boy
- **Virtual environment folder to use for python:** `.venv/`

## Common Commands

```bash
npm run build                                      # Vendor JS + fonts, compile CSS (needed for a styled page)
npm run test:e2e -- --project=iphone-safari        # WebKit e2e; omit --project for all
docker compose -f compose.dev.yml up --build       # Dev environment (includes the assets watcher)
cd ttstats && python -m pytest --tb=short -q       # Full suite (never manage.py test)
cd ttstats && python -m pytest pingpong/tests/test_models.py  # Single file
```

Everything else (management commands, icons, perf, coverage, production): `README.md`.

---

## Testing Strategy & Rules

**This section is mandatory. Follow these rules for ALL test-related work.**

- **Framework:** pytest (`pytest.ini` at project root), `DJANGO_SETTINGS_MODULE = ttstats.settings.test`, `pythonpath = ttstats`.
- **NEVER** use Django's `TestCase` or `manage.py test`.
- When adding source code, **always create or update the corresponding test file** (`test_<module>.py`).
- Write the failing test first, then the code. Run the full suite before calling work done.
- Create data with the `conftest.py` factories, never raw `Model.objects.create()` (except when testing the ORM itself).
- Pure decision modules (`match_state.py`, `live_scoring.py`, `point_stats.py`, `championship_scheduling.py`, `player_hues.py`, `seasons.py`, `glicko2.py`) have no Django imports. Test them without a DB.

Factories, fixtures and helpers (`confirm_match`, `create_match`, `live_match`) are
in `pingpong/tests/conftest.py`. In `MatchFactory`, `team1_players`/`team2_players` are
historical names for side 1 / side 2.

### Known Gotchas

1. **Participant-based architecture.** A match's players are `MatchParticipant(match, player, side)` rows; `side` is `Side.ONE`/`Side.TWO`. There is no Team model. Read them via `match.side1_players` / `match.side2_players` / `match.players_on(side)` / `match.all_players`, and write them via `services.set_match_sides(match, side1_players, side2_players)` -- never by touching participant rows directly. `Match.winner_side` and `Game.winner_side` are ints, not FKs; compare with `Side.ONE`. `ScheduledMatch` mirrors all of this via `ScheduledMatchParticipant`.
2. **MatchManager filters by current user.** In view tests, `Match.objects.get(pk=...)` only returns matches the logged-in user can see. A regular user can't see matches they're not in — `get_object_or_404` returns 404, not 403.
3. **Signals fire on User creation.** Every `UserFactory()` creates a `UserProfile` with a verification token. Don't create profiles manually.
4. **Game.save() triggers Match.save().** Creating enough games sets the match winner. Tests that check "no winner yet" must not create too many games.
5. **Match confirmations use a junction table.** Singles need 2 confirmations, doubles 4 -- but only *verified* players count. Use `confirmed=True` in MatchFactory or `confirm_match()`.
6. **Ratings update on confirmation only** (`confirm_match()` / `confirm_match_silent()`).
7. **Manager tests need thread-locals.** Set/clear `ttstats.middleware._thread_locals.user`; clean up in an `autouse` fixture.
8. **`base.html` requires `user.player.pk`.** Every logged-in user in a view test needs a linked Player or rendering raises `NoReverseMatch`. Use `_staff_with_player()` for staff.

### Integration tests

When adding a feature, also add an integration test for its happy path.

---

## Core rules

### Row-level security: two boundaries

1. **The club** (tenancy) -- whose data is this? Flag-gated on `clubs`.
2. **The user** (participation) -- which of my club's rows am I party to?

- All six managers share `ScopedManagerMixin`: no user in context = unfiltered, anonymous = empty, staff = everything in their club, regular = own rows.
- **Staff bypass the user filter. NOTHING bypasses the club filter.**
- `Model.all_objects` / `_base_manager` skip row-level filtering; wrap them in `managers.scope_to_active_club(qs)` unless already scoped transitively (see `docs/decisions/kan-24-all-objects-audit.md`).
- An authenticated user with no club sees **nothing**; no user in context (commands, migrations) sees everything.
- Details: `.claude/rules/tenancy.md`.

### Match state

- **`Match.recompute()` is the single source of truth** for `winner_side`, the score caches and `is_confirmed`. It writes via queryset `.update()` so it cannot re-enter the signal pipeline. Never set those fields by hand.
- When a winner is first set: if any player is unverified, auto-confirm all; otherwise send confirmation emails. `match_confirmed` is True when all *verified* players confirmed (empty verified set = True).
- Views filter with `Match.objects.filter(is_confirmed=True)`, not in Python.
- Championship matches can have a winner with `is_confirmed=False`: filter championship data by `winner_side__isnull=False`.
- **Ratings are Glicko-2 only.** `rating_pipeline.guarded_projection` is the one path to the arithmetic for the preview *and* the write. Ratings live only in `PlayerRating`; `EloHistory` and `RatingChange.elo_*` are frozen (see `seasons.md`).
- Scoring rules (`WIN_POINTS`, `MIN_LEAD`, valid final scores) live only in `live_scoring.py`. Never re-type scorelines.
- **Before touching live scoring or point stats in `views.py`** (`Live*View`, `_scoreboard_payload`, point-level figures), read `.claude/rules/live-scoring.md`. It does not load for `views.py`, which is mostly other things.

### Templates and forms

- **`{# #}` is single-line only.** A multi-line one renders into the page, and a `{%` inside it breaks compilation. Use `{% comment %}`.
- **Never `{% url 'pingpong:player_detail' p.pk %}`**; use `{% player_link player %}`, which survives a deleted player.
- **Never hand-write `<option>` loops**; render the widget or include `pingpong/_field.html`.
- Pass data to JS with `json_script`, never `escapejs`.
- **Dev sends no CSP; prod does.** Interactive behaviour is only verified under `applyProdCSP` in the e2e suite.
- **UI whose hidden state is managed by JavaScript must fail closed.** pytest cannot see it; use the `frontend-verification` skill.

## Maintaining these docs

- CLAUDE.md is for what nearly every task needs (budget: 1,500 words). A rule
  about one subsystem goes in the matching `.claude/rules/<topic>.md`.
- When you change code a rule describes, update the rule in the same commit.
  When you add or rename a module, update the `paths:` of the rules covering it.
- How to write and place rules: the `docs-sync` skill.

## Topic rules (loaded on demand)

Subsystem details live in `.claude/rules/*.md`. Each declares `paths:` and loads
only when Claude touches matching files: `tenancy`, `clubs`, `caching`,
`match-pipeline`, `live-scoring`, `between-games`, `championships`, `frontend`, `push`, `offline`,
`passkeys`, `observability`, `flags`, `build-and-deploy`, `ops`, `seasons`, `jobs`. Decision
records: `docs/decisions/`; tenancy runbook: `docs/tenancy-rollout.md`.
