/*
 * match_games_page.js -- the between-games recorder's DOM.
 *
 * State and sync live in match_games.js; this file turns taps into
 * add/change/undo/finish and draws the view. Plain JS on purpose: it runs
 * under a CSP with no 'unsafe-eval', and everything it reveals starts
 * `hidden` in the markup, so with scripting off nothing renders open.
 *
 * Two taps record a game: the winner, then the loser's points. The keys carry
 * both numbers (`data-loser`, `data-winner`, from live_scoring.py); no score
 * is computed here. The pad's space is reserved in the markup, so nothing the
 * user is about to tap moves under their thumb.
 */
(function () {
  'use strict';

  var STATUS = {
    saved: ['check', 'Saved'],
    saving: ['cloud-upload', 'Saving…'],
    waiting: ['cloud-off', 'On this phone, not sent yet'],
    auth: ['circle-alert', 'Sign in to save'],
    failed: ['circle-alert', 'Couldn’t save'],
    unavailable: ['circle-alert', 'This match isn’t available. If you switched club, switch back.'],
    over: ['check', 'Saved'],
  };

  // The result replaces the pad under the thumb, so the second tap of a double
  // tap can land on "Finish match". A press this soon was not aimed at it.
  var FINISH_GUARD_MS = 700;

  function readJSON(id) {
    var el = document.getElementById(id);
    return el ? JSON.parse(el.textContent) : null;
  }

  function reporter(matchPk) {
    return function (message, extra) {
      var detail = Object.assign({ match: matchPk }, extra || {});
      try {
        if (window.console && console.warn) console.warn('[match-games] ' + message, detail);
        if (typeof window.ttstatsReport === 'function') window.ttstatsReport(message, detail);
        window.dispatchEvent(new CustomEvent('ttstats:report', { detail: { message: message, extra: detail } }));
      } catch (err) {
        // Reporting must never break scoring.
      }
    };
  }

  function localStorageOrNull() {
    try {
      return window.localStorage;
    } catch (err) {
      return null; // blocked: carry on in memory
    }
  }

  function boot() {
    var root = document.getElementById('match-games');
    if (!root || !window.MatchGames || !window.LiveSession) return;

    var MatchGames = window.MatchGames;
    var config = readJSON('match-games-config');
    var names = config.labels; // [side 1, side 2]

    function q(selector) { return root.querySelector(selector); }
    function qa(selector) { return Array.prototype.slice.call(root.querySelectorAll(selector)); }
    function show(el, visible) { if (el) el.hidden = !visible; }

    // What the user is in the middle of: which side won, which pad, and the
    // game being corrected (null: the next game).
    var ui = { editing: null, winner: null, long: false, asked: null };
    var finishOffered = false;
    var finishQuietFrom = 0; // when the button appeared, or was last pressed too early

    function score(game) {
      return game.side1 + '\u00a0–\u00a0' + game.side2; // never split over two lines
    }

    function tallyText(games) {
      return MatchGames.tally(games).join(' – ');
    }

    function listText(games) {
      return games.map(function (g) { return g.side1 + '–' + g.side2; }).join(', ');
    }

    // --- render ---------------------------------------------------------------

    function render(view) {
      if (ui.editing !== null && (!view.canEdit || !view.games.some(function (g) { return g.number === ui.editing; }))) {
        ui.editing = null;
      }
      var decided = view.winner !== null || view.decidedEarly;
      var asking = view.canEdit && (ui.editing !== null || !decided);
      var asked = asking ? (ui.editing !== null ? 'fix ' + ui.editing : 'game ' + view.nextNumber)
        : (view.elsewhere ? 'elsewhere' : 'result');
      var moved = ui.asked !== null && ui.asked !== asked;
      if (ui.asked !== asked) {
        // Another question (my game was recorded, or another phone's came
        // in): a winner tapped for the old one must not answer the new one.
        ui.asked = asked;
        ui.winner = null;
        ui.long = false;
        if (ui.editing !== null) {
          ui.winner = MatchGames.gameWinner(view.games.filter(function (g) { return g.number === ui.editing; })[0]);
        }
      }
      session.setCorrecting(ui.editing !== null);

      view.tally.forEach(function (won, i) {
        q('[data-mg-tally="' + (i + 1) + '"]').textContent = String(won);
      });
      q('[data-mg-best-of]').textContent = String(view.bestOf);
      renderQuestion(view, asking);
      var offer = !asking && Boolean(view.winner) && !view.finished && view.canEdit;
      if (offer && !finishOffered) finishQuietFrom = performance.now();
      finishOffered = offer;
      renderResult(view, !asking);
      renderStatus(view);
      renderConflicts(view);
      renderGames(view); // last: it scrolls to the newest game in the room left
      show(q('[data-mg-undo]'), view.canEdit && view.games.length > 0);
      show(q('[data-mg-app]'), true);
      if (moved) q(asking ? '[data-mg-heading]' : '[data-mg-result-heading]').focus();
    }

    function renderGames(view) {
      var list = q('[data-mg-games]');
      var text = JSON.stringify([view.games, view.canEdit, ui.editing]);
      show(q('[data-mg-empty]'), view.games.length === 0);
      if (list.getAttribute('data-drawn') === text) return; // keep focus and scroll
      list.setAttribute('data-drawn', text);
      var template = q('[data-mg-game-row]');
      list.textContent = '';
      view.games.forEach(function (game) {
        var row = template.content.firstElementChild.cloneNode(true);
        var won = MatchGames.gameWinner(game);
        var button = row.querySelector('[data-mg-game]');
        button.setAttribute('data-mg-game', String(game.number));
        button.disabled = !view.canEdit;
        if (ui.editing === game.number) button.setAttribute('aria-current', 'true');
        [1, 2].forEach(function (side) {
          show(row.querySelector('[data-bar="' + side + '"]'), won === side);
        });
        row.querySelector('[data-mg-game-name]').textContent = 'Game ' + game.number;
        row.querySelector('[data-mg-game-winner]').textContent = won ? names[won - 1] : '';
        row.querySelector('[data-mg-game-score]').textContent = score(game);
        list.appendChild(row);
      });
      var scroller = q('[data-mg-scroll]');
      if (ui.editing === null) scroller.scrollTop = scroller.scrollHeight;
    }

    function renderQuestion(view, asking) {
      show(q('[data-mg-question]'), asking);
      if (!asking) return;
      q('[data-mg-heading]').textContent = ui.editing !== null
        ? 'Fix game ' + ui.editing + ': who won?'
        : 'Who won game ' + view.nextNumber + '?';
      show(q('[data-mg-cancel]'), ui.editing !== null);
      qa('[data-mg-winner]').forEach(function (button) {
        var chosen = Number(button.getAttribute('data-mg-winner')) === ui.winner;
        button.setAttribute('aria-pressed', String(chosen));
        show(button.querySelector('[data-mg-check]'), chosen);
      });
      show(q('[data-mg-pads]'), ui.winner !== null);
      if (ui.winner === null) return;
      q('[data-mg-prompt]').textContent = 'How many points did ' + names[2 - ui.winner] + ' get?';
      show(q('[data-mg-pad="short"]'), !ui.long);
      show(q('[data-mg-pad="long"]'), ui.long);
      show(q('[data-mg-by-hand]'), ui.editing === null); // that form only adds games
    }

    function renderResult(view, visible) {
      show(q('[data-mg-result]'), visible);
      if (!visible) return;
      var heading = '';
      var note = '';
      if (view.elsewhere) {
        heading = 'This match was already finished as ' + tallyText(view.elsewhere.theirs) + '.';
        note = 'Saved: ' + listText(view.elsewhere.theirs) + '. This phone had ' +
          tallyText(view.elsewhere.mine) + ' (' + (listText(view.elsewhere.mine) || 'no games') + ').';
      } else if (view.decidedEarly) {
        heading = 'The match was already won before game ' + view.lastNumber + '.';
        note = 'Check the scores: undo the last game, or tap a game to fix it.';
      } else if (view.winner) {
        var won = view.tally.slice().sort(function (a, b) { return b - a; });
        heading = names[view.winner - 1] + (names[view.winner - 1].indexOf(' & ') === -1 ? ' wins ' : ' win ') +
          won.join(' – ');
        if (view.phase === 'over') note = 'Saved. Opening the result…';
        else if (view.finishing) note = 'Sending the result…';
        else if (view.finished) note = 'Saved on this phone. It sends when you open this page with a signal.';
        else note = 'Sends by itself in a few seconds. Undo if it’s wrong.';
      }
      q('[data-mg-result-heading]').textContent = heading;
      q('[data-mg-result-note]').textContent = note;
      show(q('[data-mg-finish]'), finishOffered);
      show(q('[data-mg-see-match]'), Boolean(view.elsewhere));
    }

    function renderStatus(view) {
      var words = STATUS[view.phase];
      show(q('[data-mg-status]'), !view.elsewhere);
      qa('[data-mg-glyph]').forEach(function (glyph) {
        show(glyph, glyph.getAttribute('data-mg-glyph') === words[0]);
      });
      var text = q('[data-mg-status-text]');
      var said = words[1];
      if (view.phase === 'waiting' && !view.persistent) said += '. Keep this page open.';
      if (text.textContent !== said) text.textContent = said;
      q('[data-mg-status]').setAttribute('data-phase', view.phase);
      show(q('[data-mg-login]'), view.phase === 'auth');
      show(q('[data-mg-retry]'), view.phase === 'failed' || view.phase === 'unavailable');
    }

    function conflictText(c) {
      if (!c.theirs) return 'Game ' + c.number + ' was removed on another phone. You had ' + score(c.mine) + '. Add it again if it counts.';
      var saved = 'Game ' + c.number + ' was already saved as ' + score(c.theirs) + '. ';
      if (!c.mine) return saved + 'You had removed it. Tap the game to change it.';
      return saved + 'You had ' + score(c.mine) + '. Tap the game to change it. If yours was a different game, add it again.';
    }

    function renderConflicts(view) {
      show(q('[data-mg-conflicts]'), view.conflicts.length > 0 && !view.elsewhere);
      var text = view.conflicts.map(conflictText).join('\n');
      var el = q('[data-mg-conflicts-text]');
      if (el.textContent !== text) el.textContent = text;
    }

    // --- session ----------------------------------------------------------------

    function dropStoredPage() {
      // The match is over: its page must not reopen offline (sw.js).
      try {
        var sw = navigator.serviceWorker && navigator.serviceWorker.controller;
        if (sw) sw.postMessage({ type: 'live-match-complete', url: window.location.pathname });
      } catch (err) { /* it holds no score, and expires on its own */ }
    }

    var session = MatchGames.create({
      key: MatchGames.storageKey(config.match_pk, config.user_id),
      userId: config.user_id,
      label: config.label,
      storage: localStorageOrNull(),
      bootstrap: readJSON('match-games-bootstrap'),
      transport: window.LiveSession.fetchTransport({
        fetch: window.fetch.bind(window),
        syncUrl: config.sync_url,
        stateUrl: config.sync_url,
        // Whose scores these are: another account may have signed in since.
        encode: function (payload) { return Object.assign({ user_id: config.user_id }, payload); },
        csrfToken: function () {
          var input = document.querySelector('input[name=csrfmiddlewaretoken]');
          return input ? input.value : '';
        },
      }),
      isOnline: function () { return navigator.onLine !== false; },
      isVisible: function () { return document.visibilityState === 'visible'; },
      report: reporter(config.match_pk),
      onChange: render,
      onEvent: function (type, detail) {
        dropStoredPage();
        // replace(): Back must not return to the recorder of a finished match.
        if (type !== 'elsewhere') window.location.replace(detail.url || config.detail_url);
      },
    });

    // --- taps -----------------------------------------------------------------

    function redraw() { render(session.view()); }

    function record(key) {
      if (ui.winner === null) return;
      var won = Number(key.getAttribute('data-winner'));
      var lost = Number(key.getAttribute('data-loser'));
      var side1 = ui.winner === 1 ? won : lost;
      var side2 = ui.winner === 1 ? lost : won;
      if (ui.editing !== null) {
        var number = ui.editing;
        ui.editing = null;
        session.changeGame(number, side1, side2);
        redraw(); // the same score again changes nothing, and still closes
      } else {
        session.addGame(session.view().nextNumber, side1, side2);
      }
    }

    /* `at` is when the tap happened, not when a busy phone got round to it.
     * An early press starts the wait again: hammering never finishes a match. */
    function finish(at) {
      if (at - finishQuietFrom < FINISH_GUARD_MS) finishQuietFrom = Math.max(at, finishQuietFrom);
      else session.finish();
    }

    root.addEventListener('click', function (event) {
      var target = event.target.closest('button');
      if (!target) return;
      if (target.hasAttribute('data-mg-winner')) {
        ui.winner = Number(target.getAttribute('data-mg-winner'));
        redraw();
      } else if (target.hasAttribute('data-loser')) {
        record(target);
      } else if (target.hasAttribute('data-mg-game')) {
        ui.editing = Number(target.getAttribute('data-mg-game'));
        session.setCorrecting(true); // before drawing: it may change the view
        redraw();
      } else {
        switch (target.getAttribute('data-action')) {
          case 'long': ui.long = true; redraw(); break;
          case 'short': ui.long = false; redraw(); break;
          case 'cancel': ui.editing = null; redraw(); break;
          case 'undo': ui.editing = null; session.undoLast(); redraw(); break;
          case 'finish': finish(event.timeStamp); break;
          case 'retry': session.retry(); break;
          case 'dismiss': session.dismissConflicts(); break;
          default:
        }
      }
    });

    // --- triggers ---------------------------------------------------------------

    window.addEventListener('online', function () { session.online(); });
    window.addEventListener('offline', redraw);
    window.addEventListener('storage', function (event) { session.storageChanged(event.key); });
    window.addEventListener('pageshow', function (event) {
      if (event.persisted) session.visibilityChanged();
    });
    document.addEventListener('visibilitychange', function () { session.visibilityChanged(); });

    root.matchGames = { session: session }; // for the e2e specs
    session.start();
  }

  boot();
})();
