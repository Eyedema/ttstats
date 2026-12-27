# Between-games recorder

Two friends who are playing cannot also score point by point: the live
scoreboard needs a referee. They were writing scores in a notes app and typing
them in at home. This mode records one finished game at a time, courtside.

## Decisions

| Question | Decision | Why |
|---|---|---|
| Sync | The whole list of games against a known state | A match has at most nine games. One request shape covers add, correct, undo and finish, and a repeat is recognised by its content |
| Live op stream | Not reused | It needs `is_live`, per-phone streams, the rules mirror and `PointEvent`; all of that orders hundreds of points |
| Upsert per game | Rejected | A delayed "add game 3" arriving after its undo would bring the game back |
| Version | `Match.live_rev`, no migration | Only live endpoints used it, and they refuse non-live matches. Not enough alone (the old form and the admin do not bump it), so the games are compared too |
| End of match | Held on the phone until Finish, or 20 s with the page open | Completing cannot be undone by players; a forgotten tap must not lose the match |
| Correcting after Finish | Takes the Finish back until it is sent; Cancel starts the 20 s again | The result being fixed is the one that would have gone out when the signal returned |
| Whose scores | The request names its user, else 401 | Another account can sign in from a second tab, and Finish confirms for whoever sends it |
| Finished match | The page answers 200, no redirect | A lost Finish answer, or scores that differ, can only be settled by this page |
| Starting a match | Needs a connection | Offline creation needs client ids, an offline opponent picker and rules for matches refused on sync |
| Feature flag | None | Nothing to migrate back; live scoring and the old form stay one tap away |
| `offline_snapshots` kill switch | No longer hides the offline page while a match being scored is stored | Opening the app from its icon with no signal must lead back to the match. The page holds nobody's data; the flag still controls every saved read-only page |

## Known limits

- Unsent scores leave the phone only while the recorder is open. Today and Play
  say so ("Not sent yet").
- If an answer is lost, another phone then undoes that same game, and this
  phone retries, the game comes back: to the server the state looks as if the
  first request never arrived. Visible, and undoable.
- Two phones that each recorded only some games can use one number for two
  different games. The conflict notice says to add it again.
- Safari may delete site storage after 7 days without a visit.
- Matches are fixed length: there is no "stop here".
