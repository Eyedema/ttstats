/*
 * match_games.js -- the between-games recorder's state and sync loop.
 *
 * The phone holds the WHOLE list of finished games and sends it together with
 * the state it was based on; the server applies it only if that state is
 * still current. There is no op stream: a match has a handful of games.
 *
 * One localStorage record per match and user, written before any request:
 *
 *   base      {rev, games, best_of, games_to_win}  what the server confirmed last
 *   local     games                                what the screen shows
 *   finished  the user (or the timer) agreed to the decided result
 *   sent      the exact request awaiting an answer, or null
 *   conflicts games another phone saved differently, for the lasting notice
 *   pending, label, updated                        for match_games_notice.js
 *
 * Rules that must hold (docs/decisions/between-games.md):
 *   - One request at a time. `sent` is stored before sending and repeated
 *     UNCHANGED until the server definitively answers; taps meanwhile change
 *     only `local`. So a lost answer never leaves "was it applied?" open.
 *   - Every server state is merged (three-way, per game); none ever replaces
 *     `local`.
 *   - The deciding game is held for HOLD_MS with the page visible, because
 *     sending it completes the match and players cannot reverse that.
 *   - Opening a correction takes back a Finish that has not gone out, and none
 *     goes out from this tab while the correction is open.
 *   - The stored record is re-read before every change: another tab may have
 *     written it.
 *
 * No scoring rule lives here. The winner's points come with the tapped key and
 * the number of games needed comes from the server; this file counts games
 * and compares. The server re-validates everything.
 *
 * No DOM. Storage, transport, timers and clock are injected, so
 * tests/js/match_games.test.mjs drives it. UMD: window.MatchGames, or
 * require() in Node.
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module && module.exports) {
    module.exports = api;
  } else {
    root.MatchGames = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var KEY_PREFIX = 'ttstats:games:v1:';
  var DEFAULTS = {
    holdMs: 20000,
    timeoutMs: 8000,
    backoffMs: [1000, 2000, 5000, 10000, 30000],
    jitter: 0.2,
  };

  function storageKey(matchPk, userId) {
    return KEY_PREFIX + matchPk + ':' + userId;
  }

  // --- lists of games (pure) ----------------------------------------------

  function clean(games) {
    return (games || []).map(function (g) {
      return { number: g.number, side1: g.side1, side2: g.side2 };
    }).sort(function (a, b) { return a.number - b.number; });
  }

  function find(games, number) {
    for (var i = 0; i < games.length; i += 1) {
      if (games[i].number === number) return games[i];
    }
    return null;
  }

  // A missing game is a value too: "not there" equals "not there".
  function sameGame(a, b) {
    if (!a || !b) return !a && !b;
    return a.side1 === b.side1 && a.side2 === b.side2;
  }

  function sameGames(a, b) {
    return a.length === b.length && a.every(function (g) {
      var other = find(b, g.number);
      return Boolean(other) && sameGame(g, other);
    });
  }

  function withGame(games, game) {
    return clean(games.filter(function (g) { return g.number !== game.number; }).concat([game]));
  }

  function without(games, number) {
    return games.filter(function (g) { return g.number !== number; });
  }

  // The side with more points won the game, as Game.save() decides it.
  function gameWinner(game) {
    if (game.side1 > game.side2) return 1;
    if (game.side2 > game.side1) return 2;
    return null;
  }

  function tally(games) {
    var won = [0, 0];
    games.forEach(function (g) {
      var side = gameWinner(g);
      if (side) won[side - 1] += 1;
    });
    return won;
  }

  function winner(games, gamesToWin) {
    var won = tally(games);
    if (won[0] >= gamesToWin) return 1;
    if (won[1] >= gamesToWin) return 2;
    return null;
  }

  function lastNumber(games) {
    return games.length ? games[games.length - 1].number : null;
  }

  // Won before its highest-numbered game: a correction or a merge can do it.
  function decidedEarly(games, gamesToWin) {
    return games.length > 0 && winner(without(games, lastNumber(games)), gamesToWin) !== null;
  }

  function nextNumber(games) {
    var n = 1;
    while (find(games, n)) n += 1;
    return n;
  }

  // --- the record (pure) ----------------------------------------------------

  function isInt(value) {
    return typeof value === 'number' && isFinite(value) && Math.floor(value) === value;
  }

  function isGames(value) {
    return Array.isArray(value) && value.every(function (g) {
      return Boolean(g) && isInt(g.number) && isInt(g.side1) && isInt(g.side2);
    });
  }

  /* Is this a state the sync endpoint sent (and not some proxy's JSON)? */
  function isState(body) {
    return Boolean(body) && typeof body === 'object' && isInt(body.rev) && isGames(body.games) &&
      isInt(body.games_to_win) && body.games_to_win > 0 && typeof body.finished === 'boolean';
  }

  function isRecord(value) {
    return Boolean(value) && typeof value === 'object' && Boolean(value.base) &&
      isInt(value.base.rev) && isGames(value.base.games) && isInt(value.base.games_to_win) &&
      isGames(value.local) && typeof value.finished === 'boolean' &&
      (value.sent === null || (typeof value.sent === 'object' && isGames(value.sent.games)));
  }

  function baseOf(state) {
    return {
      rev: state.rev, games: clean(state.games),
      best_of: state.best_of, games_to_win: state.games_to_win,
    };
  }

  function freshRecord(state) {
    return {
      base: baseOf(state), local: clean(state.games), finished: false, sent: null, conflicts: [],
    };
  }

  function isDecided(rec) {
    return winner(rec.local, rec.base.games_to_win) !== null;
  }

  function isEarly(rec) {
    return decidedEarly(rec.local, rec.base.games_to_win);
  }

  /* Anything here the server has not confirmed. */
  function isPending(rec) {
    return rec.finished || Boolean(rec.sent) || !sameGames(rec.local, rec.base.games) || isDecided(rec);
  }

  /* Decided, and waiting for "Finish match" or the timer. */
  function isHeld(rec) {
    return isDecided(rec) && !isEarly(rec) && !rec.finished;
  }

  function wantsSend(rec) {
    if (isEarly(rec)) return false;
    if (rec.finished) return true;
    if (isDecided(rec)) return false;
    return !sameGames(rec.local, rec.base.games);
  }

  function requestFor(rec) {
    return {
      base_rev: rec.base.rev, base_games: clean(rec.base.games),
      games: clean(rec.local), finish: rec.finished,
    };
  }

  /**
   * Merge a server state into the record, game by game.
   *
   *   b = what I last knew, l = what I show, r = what the server has,
   *   s = the request this state answers, if it answers one
   *
   * Returns a new record on the server's base. `sent` is cleared: callers
   * merge only when nothing is outstanding or `state` is its answer.
   */
  function merge(rec, state, sent) {
    var remote = clean(state.games);
    var numbers = {};
    [rec.base.games, rec.local, remote, sent ? sent.games : []].forEach(function (games) {
      games.forEach(function (g) { numbers[g.number] = true; });
    });
    var local = [];
    var changed = false;
    var fresh = [];
    Object.keys(numbers).map(Number).forEach(function (n) {
      var b = find(rec.base.games, n);
      var l = find(rec.local, n);
      var r = find(remote, n);
      var s = sent ? find(sent.games, n) : null;
      var keep = l;
      if (!sameGame(l, r) && !sameGame(r, b) && !(sent && sameGame(r, s))) {
        // Someone else changed this game. If I changed it too, say so.
        keep = r;
        changed = true;
        if (!sameGame(l, b)) fresh.push({ number: n, mine: l, theirs: r });
      }
      if (keep) local.push(keep);
    });
    var out = {
      base: baseOf(state), local: clean(local), finished: rec.finished, sent: null,
      conflicts: (rec.conflicts || []).filter(function (c) {
        return !fresh.some(function (f) { return f.number === c.number; });
      }).concat(fresh),
    };
    // The user agreed to a result; if it is no longer that one, ask again.
    if (changed || !isDecided(out) || isEarly(out)) out.finished = false;
    return out;
  }

  // --- the session ------------------------------------------------------------

  function create(options) {
    var key = options.key;
    var storage = options.storage || null;
    var transport = options.transport;
    var bootstrap = options.bootstrap;
    var timers = options.timers || {
      setTimeout: function (fn, ms) { return setTimeout(fn, ms); },
      clearTimeout: function (id) { clearTimeout(id); },
    };
    var random = options.random || Math.random;
    var now = options.now || function () { return Date.now(); };
    var isOnline = options.isOnline || function () { return true; };
    var isVisible = options.isVisible || function () { return true; };
    var report = options.report || function () {};
    var onChange = options.onChange || function () {};
    var onEvent = options.onEvent || function () {};
    var makeController = options.makeController || function () {
      return typeof AbortController === 'function' ? new AbortController() : null;
    };
    var cfg = {};
    Object.keys(DEFAULTS).forEach(function (k) {
      cfg[k] = options[k] !== undefined ? options[k] : DEFAULTS[k];
    });

    var rec = freshRecord(bootstrap);
    var durable = Boolean(storage); // false while the last write failed
    var over = false;               // finished, here or elsewhere: nothing more to do
    var elsewhere = null;           // {theirs, mine}: finished with other games
    var auth = false;
    var unavailable = false;
    var blocked = null;             // the refused request, as sent; not repeated
    var inFlight = false;
    var reading = false;
    var epoch = 0;                  // +1 per answered send: an older read is stale
    var failures = 0;
    var correcting = false;
    var retryTimer = null;
    var holdTimer = null;
    var holdFor = null;             // the list the running timer is about

    // --- storage ----------------------------------------------------------

    function readStored() {
      if (!storage) return null;
      var raw;
      try {
        raw = storage.getItem(key);
      } catch (err) {
        report('games: storage could not be read', { error: String(err) });
        return null;
      }
      if (raw === null || raw === undefined) return null;
      try {
        var value = JSON.parse(raw);
        if (isRecord(value)) {
          value.conflicts = Array.isArray(value.conflicts) ? value.conflicts : [];
          return value;
        }
      } catch (err) {
        // Reported below, with the wrong-shape case.
      }
      report('games: the stored record is corrupt', { key: key });
      return null;
    }

    // Another tab may have written since. If our own last write failed,
    // memory is ahead of storage and must not be rolled back to it.
    function reload() {
      if (!durable) return;
      var stored = readStored();
      if (stored) rec = stored;
    }

    function save() {
      rec.pending = isPending(rec);
      rec.label = options.label || '';
      rec.updated = now();
      if (!storage) return;
      try {
        storage.setItem(key, JSON.stringify(rec));
        durable = true;
      } catch (err) {
        if (durable) report('games: storage could not be written', { error: String(err) });
        durable = false;
      }
    }

    function forget() {
      if (!storage) return;
      try {
        storage.removeItem(key);
      } catch (err) {
        report('games: the stored record could not be removed', { error: String(err) });
      }
    }

    // --- what the page shows --------------------------------------------------

    function canEdit() {
      return !over && !(rec.sent && rec.sent.finish);
    }

    // What would go out next is what the server just refused.
    function isBlocked() {
      return blocked !== null && !rec.sent && wantsSend(rec) && blocked === JSON.stringify(requestFor(rec));
    }

    function phase() {
      if (over) return 'over';
      if (auth) return 'auth';
      if (unavailable) return 'unavailable';
      if (inFlight) return 'saving';
      if (isBlocked()) return 'failed';
      return isPending(rec) ? 'waiting' : 'saved';
    }

    function view() {
      var need = rec.base.games_to_win;
      var early = isEarly(rec);
      return {
        games: rec.local,
        tally: tally(rec.local),
        bestOf: rec.base.best_of,
        winner: early ? null : winner(rec.local, need),
        decidedEarly: early,
        lastNumber: lastNumber(rec.local),
        nextNumber: nextNumber(rec.local),
        finished: rec.finished,
        finishing: Boolean(rec.sent && rec.sent.finish),
        canEdit: canEdit(),
        phase: phase(),
        conflicts: rec.conflicts,
        elsewhere: elsewhere,
        persistent: durable,
      };
    }

    function changed() {
      updateHold();
      onChange(view());
    }

    // --- the held result ----------------------------------------------------

    // "Fix game N" is on screen: whoever agreed to the result (this tap, the
    // timer, another tab) is having second thoughts. Once the Finish has been
    // sent it is too late, and canEdit() says so. Does not call onChange: the
    // page calls this while drawing.
    function takeBackFinish() {
      if (!correcting || over || !isVisible() || !rec.finished || (rec.sent && rec.sent.finish)) return;
      rec.finished = false;
      save();
    }

    function stopHold() {
      if (holdTimer !== null) timers.clearTimeout(holdTimer);
      holdTimer = null;
      holdFor = null;
    }

    function updateHold() {
      var list = !over && !correcting && isVisible() && isHeld(rec) ? JSON.stringify(rec.local) : null;
      if (list === holdFor) return;
      stopHold();
      if (list === null) return;
      holdFor = list;
      holdTimer = timers.setTimeout(function () {
        stopHold();
        reload();
        // Only the very result that was on screen all along is sent.
        if (isVisible() && !correcting && isHeld(rec) && JSON.stringify(rec.local) === list) finish();
        else changed();
      }, cfg.holdMs);
    }

    // --- endings --------------------------------------------------------------

    function end() {
      over = true;
      stopHold();
      if (retryTimer !== null) timers.clearTimeout(retryTimer);
      retryTimer = null;
    }

    function completed(url) {
      end();
      forget();
      onChange(view());
      onEvent('completed', { url: url });
    }

    // The match has a winner, and not (as far as we know) by our request.
    // `refused`: this phone's own Finish was answered with it.
    function finishedElsewhere(state, refused) {
      if (rec.finished && !refused) {
        send(); // the server says whether it is the same result
        return;
      }
      var unsent = Boolean(rec.sent) || !sameGames(rec.local, rec.base.games);
      end();
      if (!unsent || sameGames(rec.local, clean(state.games))) {
        forget();
        onChange(view());
        onEvent('left', { url: state.redirect_url });
        return;
      }
      elsewhere = { theirs: clean(state.games), mine: rec.local };
      onChange(view());
      onEvent('elsewhere', { url: state.redirect_url });
      // Dropped only once someone has seen it.
      if (isVisible()) forget();
    }

    // --- sending ------------------------------------------------------------

    function withDeadline(start) {
      var controller = makeController();
      return new Promise(function (resolve, reject) {
        var deadline = timers.setTimeout(function () {
          if (controller) controller.abort();
          reject(new Error('timeout'));
        }, cfg.timeoutMs);
        var request;
        try {
          request = Promise.resolve(start({ signal: controller ? controller.signal : undefined }));
        } catch (err) {
          request = Promise.reject(err);
        }
        request.then(function (resp) {
          timers.clearTimeout(deadline);
          resolve(resp);
        }, function (err) {
          timers.clearTimeout(deadline);
          reject(err);
        });
      });
    }

    function backoff() {
      failures += 1;
      var step = cfg.backoffMs[Math.min(failures, cfg.backoffMs.length) - 1];
      var spread = 1 - cfg.jitter + 2 * cfg.jitter * random();
      if (retryTimer !== null) timers.clearTimeout(retryTimer);
      retryTimer = timers.setTimeout(function () {
        retryTimer = null;
        send();
      }, Math.round(step * spread));
    }

    // Someone else signed in on this phone counts too: their view of the match
    // must neither replace this user's scores nor end this user's session.
    function signedOut(resp) {
      return resp.loginRedirect || resp.status === 401 || resp.status === 403 ||
        (isState(resp.body) && resp.body.user_id !== options.userId);
    }

    function send() {
      if (over || inFlight || auth || unavailable || !isOnline()) return;
      reload();
      takeBackFinish();
      if (!rec.sent) {
        // `finished` can still be set here: agreed to in another tab while this
        // one is hidden with a correction open. That tab may send it.
        if (!wantsSend(rec) || isBlocked() || (correcting && rec.finished)) return;
        rec.sent = requestFor(rec);
        save();
      }
      if (retryTimer !== null) timers.clearTimeout(retryTimer);
      retryTimer = null;
      var payload = JSON.stringify(rec.sent);
      inFlight = true;
      changed();
      withDeadline(function (opts) {
        return transport.sync(JSON.parse(payload), opts);
      }).then(function (resp) {
        inFlight = false;
        epoch += 1;
        answered(resp, payload);
      }, function () {
        inFlight = false;
        backoff();
        changed();
      });
    }

    function answered(resp, payload) {
      if (over) return;
      if (signedOut(resp)) {
        auth = true;
        changed();
        return;
      }
      if (resp.status === 404) {
        unavailable = true;
        changed();
        return;
      }
      var understood = isState(resp.body);
      if (resp.status >= 500 || ((resp.status === 200 || resp.status === 409) && !understood)) {
        backoff();
        changed();
        return;
      }
      failures = 0;
      reload();
      if (JSON.stringify(rec.sent) !== payload) {
        // Another tab got its answer to the same request first, and moved on.
        changed();
        send();
        return;
      }
      if (resp.status === 200) {
        blocked = null;
        if (resp.body.finished && rec.sent.finish) {
          completed(resp.body.redirect_url);
          return;
        }
        rec = merge(rec, resp.body, rec.sent);
      } else if (resp.status === 409) {
        if (resp.body.finished) {
          // Was it the Finish that was refused, or a game sent before it?
          var refused = rec.sent.finish;
          rec.sent = null;
          save();
          finishedElsewhere(resp.body, refused);
          return;
        }
        blocked = payload; // if the merge changes nothing, do not ask again
        rec = merge(rec, resp.body, rec.sent);
      } else {
        blocked = payload;
        rec.sent = null;
        report('games: the server refused the scores', {
          status: resp.status, error: resp.body && resp.body.error,
        });
      }
      save();
      changed();
      send();
    }

    // --- reading ------------------------------------------------------------

    function refresh() {
      if (over || inFlight || reading || !isOnline()) return;
      var mark = epoch;
      reading = true;
      withDeadline(function (opts) { return transport.state(opts); }).then(function (resp) {
        reading = false;
        if (over) return;
        if (signedOut(resp)) auth = true;
        else if (resp.status === 404) unavailable = true;
        else if (resp.status === 200 && isState(resp.body)) {
          auth = false;
          unavailable = false;
          // Overtaken by a send: its answer is newer than this one.
          if (mark === epoch && !inFlight) adopt(resp.body);
          if (over) return;
        }
        changed();
        send();
      }, function () {
        reading = false;
        if (!over) changed();
      });
    }

    function adopt(state) {
      reload();
      if (rec.sent) return; // its answer will say
      if (state.finished) {
        finishedElsewhere(state, false);
        return;
      }
      if (state.rev < rec.base.rev) return;
      var before = JSON.stringify([rec.base, rec.local, rec.finished]);
      rec = merge(rec, state, null);
      if (JSON.stringify([rec.base, rec.local, rec.finished]) !== before) save();
    }

    // Load, visible again, back online: send what waits, else look for news.
    function kick() {
      if (over) return;
      failures = 0;
      if (auth || unavailable || isBlocked() || !(rec.sent || wantsSend(rec))) refresh();
      else send();
    }

    // --- the user -------------------------------------------------------------

    function edited(games, number) {
      if (!sameGames(games, rec.local)) rec.finished = false;
      rec.local = games;
      rec.conflicts = rec.conflicts.filter(function (c) { return c.number !== number; });
      save();
      changed();
      send();
      return true;
    }

    function finish() {
      reload();
      if (over || rec.finished || !isHeld(rec)) return false;
      rec.finished = true;
      save();
      changed();
      send();
      return true;
    }

    return {
      view: view,

      start: function () {
        var stored = readStored();
        if (stored) {
          rec = stored;
          // A page served from the worker's cache may be old. A finished one
          // never is: those are not stored.
          if (!bootstrap.finished && !rec.sent && bootstrap.rev > rec.base.rev) {
            rec = merge(rec, bootstrap, null);
            save();
          }
        }
        if (bootstrap.finished && !rec.sent) finishedElsewhere(bootstrap, false);
        if (over) return;
        changed();
        kick();
      },

      /* Record the next game. `number` is the one the screen asked about: if
       * another tab or phone filled it meanwhile, nothing is recorded and the
       * page asks again. */
      addGame: function (number, side1, side2) {
        reload();
        if (!canEdit() || isDecided(rec) || nextNumber(rec.local) !== number) {
          changed();
          return false;
        }
        return edited(withGame(rec.local, { number: number, side1: side1, side2: side2 }), number);
      },

      /* Replace a game already on the list. */
      changeGame: function (number, side1, side2) {
        reload();
        if (!canEdit() || !find(rec.local, number)) {
          changed();
          return false;
        }
        return edited(withGame(rec.local, { number: number, side1: side1, side2: side2 }), number);
      },

      undoLast: function () {
        reload();
        var last = lastNumber(rec.local);
        if (last === null || !canEdit()) return false;
        return edited(without(rec.local, last), last);
      },

      finish: finish,

      /* A game is being corrected: nothing may finish the match meanwhile, and
       * a Finish that has not gone out is taken back. Closing the correction
       * starts the full hold again. */
      setCorrecting: function (value) {
        var opened = Boolean(value) && !correcting;
        correcting = Boolean(value);
        if (opened) {
          reload();
          takeBackFinish();
        }
        updateHold();
      },

      dismissConflicts: function () {
        reload();
        rec.conflicts = [];
        save();
        changed();
      },

      retry: function () {
        blocked = null;
        kick();
      },

      online: kick,

      visibilityChanged: function () {
        if (over) {
          if (elsewhere && isVisible()) forget();
          return;
        }
        reload();
        takeBackFinish();
        changed();
        if (isVisible()) kick();
      },

      /* The `storage` event: another tab wrote or removed the record. */
      storageChanged: function (changedKey) {
        if (over || (changedKey !== null && changedKey !== key)) return;
        reload();
        // Removed: the match ended in the other tab.
        var removed = durable && readStored() === null;
        if (!removed) takeBackFinish();
        changed();
        if (removed) refresh();
      },
    };
  }

  return {
    KEY_PREFIX: KEY_PREFIX,
    storageKey: storageKey,
    create: create,
    merge: merge,
    isPending: isPending,
    freshRecord: freshRecord,
    gameWinner: gameWinner,
    tally: tally,
    winner: winner,
    decidedEarly: decidedEarly,
    nextNumber: nextNumber,
  };
});
