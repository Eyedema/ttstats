/*
 * match_games_notice.js -- "not sent yet", on Today and Play.
 *
 * Game scores recorded between games (match_games.js) go out only while that
 * match's recorder is open. The server cannot know what is still only on this
 * phone, so this script reads the signed-in user's own records from
 * localStorage and shows one row per match, linking to the recorder.
 *
 * Loaded by _games_unsent.html only when this phone holds a record at all.
 * The notice is rendered `hidden` and revealed only here, so it fails closed.
 * Records untouched for MAX_AGE_MS are ignored: a deleted match must not nag
 * forever. Plain JS, no dependencies. UMD for tests/js/match_games.test.mjs.
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module && module.exports) {
    module.exports = api;
  } else {
    api.boot(root);
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // Written by match_games.js: <prefix><match pk>:<user pk>.
  var RECORD_KEY = /^ttstats:games:v1:(\d+):(\d+)$/;
  var MAX_AGE_MS = 14 * 24 * 60 * 60 * 1000;

  /* This user's matches with unsent scores, latest change first. */
  function unsent(storage, userId, now) {
    var found = [];
    for (var i = 0; i < storage.length; i += 1) {
      var key = RECORD_KEY.exec(storage.key(i) || '');
      if (!key || key[2] !== String(userId)) continue;
      try {
        var rec = JSON.parse(storage.getItem(key[0]));
        if (!rec || rec.pending !== true || !(now - rec.updated < MAX_AGE_MS)) continue;
        found.push({ match: Number(key[1]), label: String(rec.label || 'A match'), updated: rec.updated });
      } catch (err) {
        // A corrupt record: the recorder reports it when it is opened.
      }
    }
    return found.sort(function (a, b) { return b.updated - a.updated; });
  }

  function render(doc, win) {
    var box = doc.querySelector('[data-games-unsent]');
    var template = box && box.querySelector('template');
    var list = box && box.querySelector('[data-games-unsent-list]');
    if (!template || !list) return;
    var rows = [];
    try {
      rows = unsent(win.localStorage, box.getAttribute('data-user-id'), Date.now());
    } catch (err) {
      // Storage is blocked: nothing could have been saved in it either.
    }
    list.textContent = '';
    rows.forEach(function (row) {
      var item = template.content.firstElementChild.cloneNode(true);
      item.setAttribute('href', box.getAttribute('data-url').replace('/0/', '/' + row.match + '/'));
      item.querySelector('.text-heading').textContent = row.label;
      list.appendChild(item);
    });
    box.hidden = !rows.length;
  }

  function boot(win) {
    var doc = win.document;
    if (!doc) return;
    function update() { render(doc, win); }
    update();
    // Back from the recorder through bfcache, or it synced in another tab.
    win.addEventListener('pageshow', update);
    win.addEventListener('storage', update);
  }

  return { unsent: unsent, boot: boot };
});
