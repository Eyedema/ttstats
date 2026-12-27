---
paths:
  - "ttstats/pingpong/match_games_views.py"
  - "ttstats/pingpong/services.py"
  - "ttstats/pingpong/templates/pingpong/match_games.html"
  - "ttstats/pingpong/templates/pingpong/_games_unsent.html"
  - "ttstats/pingpong/templates/pingpong/_match_action.html"
  - "ttstats/pingpong/static/pingpong/js/match_games*.js"
  - "ttstats/pingpong/tests/test_match_games.py"
  - "tests/js/match_games.test.mjs"
  - "tests/e2e/match-games*.js"
---

# The between-games recorder

`/pingpong/matches/<pk>/games/`: two people playing record game scores on one
phone, two taps per game, never points. An ordinary non-live match, so
completion, confirmation and ratings are the existing pipeline. Why it is
shaped this way: `docs/decisions/between-games.md`.

## Server (`match_games_views.py`)

- **The phone sends the whole list of games** with the state it was based on
  (`base_rev`, `base_games`). It is applied only if both still match: the
  revision (`Match.live_rev`) catches a delayed repeat, the contents catch the
  old game form and the admin, which do not bump it. Equal lists answer 200
  and write nothing.
- **Never complete a match on a request that did not say `finish`**, nor
  accept `finish` on an undecided list: "best of" may have been edited. A list
  with a game after the deciding one is a 409 with the state, not a bare 400,
  or the phone never learns of the shorter match.
- **The body names its user (`user_id`); another session gets 401 and nothing
  is written.** The page may outlive an account change on the phone, and a
  Finish confirms in the sender's name. Answers carry `user_id` too: the phone
  ignores a state read by somebody else.
- **Write through `services.replace_games`, never a loop over `Game.save()`**:
  each of those saves the match, so a correction passes through a false winner
  that `recompute()` never clears. Bulk writes skip `Game.save()`, hence
  `Game.set_winner_from_scores()`; they skip signals, hence the explicit cache
  invalidation.
- **A finished match answers 200 with `finished: true`, never a redirect.** A
  redirect strands the phone's record. It carries no identity header, so the
  worker does not store it.
- **A Finish confirms its sender inside that POST** (`services.confirm_finisher`,
  shared with live scoring), if they play in the match; a repeated Finish with
  the same list does too. Everyone then goes to match detail: a GET of
  `match_confirm` writes nothing.
- `game_add` takes the same row lock: without it a match can complete twice.

## Phone (`match_games.js`, pure; `match_games_page.js`, DOM)

- **One request at a time, stored as `sent` before it leaves and repeated
  unchanged until the server definitively answers.** Taps meanwhile change
  only `local`. So "was it applied?" is never open.
- **Every server state is merged per game; none replaces `local`.** A game both
  sides changed takes the server's score and shows both until OK.
- **The deciding game is held** (`holdMs`, 20 s with the page visible, or the
  Finish tap): players cannot reverse a completed match. The timer stops while
  hidden or correcting, and never runs on a list won before its last game.
- **Opening a correction takes back a Finish that has not been sent**, saved
  at once so that no tab, reload or reconnection sends it. A sent one cannot
  be taken back: the page then offers no edits.
- **"Finish match" ignores presses for 700 ms after it appears**
  (`match_games_page.js`): it replaces the pad, so a double tap on the deciding
  score can land on it. Time, not position: names wrap.
- **No scoring numbers in JS.** Keys carry `data-loser`/`data-winner` from
  `live_scoring.winner_points_for`; games needed come from the server.
- Record key `ttstats:games:v1:<match>:<user>`. Re-read it before every change
  (two tabs). `match_games_notice.js` reads `pending`, `label` and `updated`
  for the "Not sent yet" block on Today and Play, and is fetched only when the
  phone holds a record: those pages have no room in `budgets.spec.js`. There
  is no background sync.
- **The template states no score.** The worker may reopen a stored copy
  (`offline.md`), which is right only because the script redraws it.
- The pad's space is reserved so nothing moves under a thumb. Not amber: the
  match is not live. "Enter it by hand" only adds games, so it is hidden while
  one is being fixed.
- Today's card looks 14 hours ahead: the form's clock is UTC, and correcting it
  to local time stores a start in the future.

Tests: `test_match_games.py`, `test_services.py::TestReplaceGames`,
`tests/js/match_games.test.mjs`, `tests/e2e/match-games.{,pwa.,nojs.,dark.}spec.js`.
