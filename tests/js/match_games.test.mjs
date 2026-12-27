// The between-games recorder: record, merge, held result and send loop,
// against a fake of matches/<pk>/games/sync/.
//
// Run: npm run test:js
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { describe, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { fakeClock, memoryStorage } from './live_fakes.mjs';

const require = createRequire(import.meta.url);
const file = (name) => fileURLToPath(
  new URL(`../../ttstats/pingpong/static/pingpong/js/${name}`, import.meta.url));
const MatchGames = require(file('match_games.js'));
const Notice = require(file('match_games_notice.js'));

const KEY = MatchGames.storageKey(1, 7);
const DETAIL = '/pingpong/matches/1/';
const CONFIRM = '/pingpong/matches/1/confirm/';
const A = [11, 5];
const B = [7, 11];

const list = (...scores) => scores.map(([side1, side2], i) => ({ number: i + 1, side1, side2 }));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const clone = (v) => JSON.parse(JSON.stringify(v));

/** The endpoint's contract (match_games_views.py), without its shape checks. */
class FakeSync {
  constructor(gamesToWin = 3) {
    this.gamesToWin = gamesToWin;
    this.rev = 0;
    this.games = [];
    this.finished = false;
    this.user = 7; // who is signed in
    this.requests = [];
    this.writes = 0;
    this.finishes = 0;
  }

  state(extra) {
    return {
      rev: this.rev, games: clone(this.games), best_of: this.gamesToWin * 2 - 1,
      games_to_win: this.gamesToWin, finished: this.finished,
      redirect_url: this.finished ? DETAIL : null, csrf_token: 't', user_id: this.user, ...extra,
    };
  }

  won(games) { return MatchGames.winner(games, this.gamesToWin) !== null; }

  // Another writer that does not bump the revision (the old form, the admin).
  write(games) {
    this.games = clone(games);
    this.finished = this.won(games);
  }

  post(req) {
    this.requests.push(clone(req));
    const repeat = same(req.games, this.games);
    if (this.finished) {
      if (req.finish && repeat) return { status: 200, body: this.state({ redirect_url: CONFIRM }) };
      return { status: 409, body: this.state({ error: 'finished' }) };
    }
    if (repeat && !req.finish) return { status: 200, body: this.state() };
    if (req.base_rev !== this.rev || !same(req.base_games, this.games)) {
      return { status: 409, body: this.state({ error: 'conflict' }) };
    }
    if (this.won(req.games.slice(0, -1))) return { status: 409, body: this.state({ error: 'conflict' }) };
    if (this.won(req.games) !== req.finish) return { status: 409, body: this.state({ error: 'conflict' }) };
    this.games = clone(req.games);
    this.rev += 1;
    this.writes += 1;
    if (req.finish) {
      this.finished = true;
      this.finishes += 1;
    }
    return { status: 200, body: this.state(req.finish ? { redirect_url: CONFIRM } : {}) };
  }
}

/** One phone (or tab). `script` holds one-off behaviours for its next POSTs. */
function phone(server, { clock = fakeClock(), storage = memoryStorage(), bootstrap, online = true, visible = true, start = true, ...options } = {}) {
  const p = {
    clock, storage, online, visible, script: [], events: [], reports: [], views: [], gets: 0,
    onGet: null,
  };
  p.session = MatchGames.create({
    key: KEY,
    storage,
    label: 'Ubaldo vs Luca',
    userId: 7,
    bootstrap: bootstrap || server.state(),
    timers: clock.timers,
    now: clock.now,
    random: () => 0.5,
    isOnline: () => p.online,
    isVisible: () => p.visible,
    report: (message) => p.reports.push(message),
    onChange: (view) => p.views.push(view),
    onEvent: (type, detail) => p.events.push([type, detail.url]),
    transport: {
      sync: async (payload) => {
        const next = p.script.shift();
        return next ? next(server, payload) : server.post(payload);
      },
      state: async () => {
        p.gets += 1;
        return p.onGet ? p.onGet(server) : { status: 200, body: server.state() };
      },
    },
    ...options,
  });
  p.add = (score) => p.session.addGame(p.session.view().nextNumber, ...score);
  p.record = () => JSON.parse(storage.getItem(KEY));
  p.goOffline = () => { p.online = false; };
  p.goOnline = () => { p.online = true; p.session.online(); };
  p.setVisible = (value) => { p.visible = value; p.session.visibilityChanged(); };
  if (start) p.session.start();
  return p;
}

const lostAnswer = async (server, req) => { server.post(req); throw new TypeError('network'); };
const lostRequest = async () => { throw new TypeError('network'); };
const reply = (status, body) => async () => ({ status, body });

async function settled(server, options) {
  const p = phone(server, options);
  await p.clock.advance(0);
  return p;
}

// ---------------------------------------------------------------------------

describe('merge: one row per game', () => {
  const g = (score) => (score ? [{ number: 1, side1: score[0], side2: score[1] }] : []);
  const X = [11, 1]; const Y = [11, 2]; const Z = [11, 3];
  const merge = ({ b, l, r, s, finished = false, toWin = 3 }) => MatchGames.merge(
    { base: { rev: 1, games: g(b), best_of: 5, games_to_win: 3 }, local: g(l), finished, sent: null, conflicts: [] },
    { rev: 2, games: g(r), best_of: toWin * 2 - 1, games_to_win: toWin, finished: false },
    s === undefined ? null : { games: g(s) },
  );

  for (const [name, input, local, conflicts] of [
    ['same on both sides', { b: null, l: X, r: X }, X, 0],
    ['the server still has what I knew: keep my addition', { b: null, l: X, r: null }, X, 0],
    ['the server still has what I knew: keep my correction', { b: X, l: Y, r: X }, Y, 0],
    ['the server still has what I knew: keep my removal', { b: X, l: null, r: X }, null, 0],
    ['the server has what I sent: keep my later correction', { b: null, l: Y, r: X, s: X }, Y, 0],
    ['the server has what I sent: keep my later removal', { b: null, l: null, r: X, s: X }, null, 0],
    ['only they added', { b: null, l: null, r: X }, X, 0],
    ['only they corrected', { b: X, l: X, r: Y }, Y, 0],
    ['only they removed', { b: X, l: X, r: null }, null, 0],
    ['both added, differently', { b: null, l: X, r: Y }, Y, 1],
    ['both corrected, differently', { b: X, l: Y, r: Z }, Z, 1],
    ['I corrected, they removed', { b: X, l: Y, r: null }, null, 1],
    ['I removed, they corrected', { b: X, l: null, r: Y }, Y, 1],
  ]) {
    test(name, () => {
      const out = merge(input);
      assert.deepEqual(out.local, g(local));
      assert.equal(out.conflicts.length, conflicts);
      assert.equal(out.base.rev, 2);
      assert.deepEqual(out.base.games, g(input.r));
    });
  }

  test('a conflict carries both scores', () => {
    const [c] = merge({ b: null, l: X, r: Y }).conflicts;
    assert.deepEqual([c.number, c.mine.side2, c.theirs.side2], [1, 1, 2]);
  });

  test('agreement survives only if the list is unchanged and still decided', () => {
    assert.equal(merge({ b: null, l: X, r: null, finished: true, toWin: 1 }).finished, true);
    assert.equal(merge({ b: null, l: X, r: Y, finished: true, toWin: 1 }).finished, false);
    assert.equal(merge({ b: null, l: X, r: null, finished: true, toWin: 2 }).finished, false);
  });
});

describe('recording', () => {
  test('a game is stored before any request, then sent', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    assert.equal(p.add(A), true);
    assert.deepEqual(p.record().local, list(A));
    assert.equal(p.record().pending, true);
    assert.equal(p.record().label, 'Ubaldo vs Luca');
    assert.equal(p.session.view().phase, 'waiting');
    assert.equal(server.requests.length, 0);
    p.goOnline();
    await p.clock.advance(0);
    assert.deepEqual(server.games, list(A));
    assert.equal(p.record().pending, false);
    assert.equal(p.session.view().phase, 'saved');
  });

  test('correct and undo, before and after sync', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.add(A);
    await p.clock.advance(0);
    assert.equal(p.session.changeGame(1, ...B), true);
    await p.clock.advance(0);
    assert.deepEqual(server.games, list(B));
    p.session.undoLast();
    await p.clock.advance(0);
    assert.deepEqual(server.games, []);
    assert.equal(p.session.undoLast(), false);
  });

  test('a tap for a game that was filled meanwhile records nothing', async () => {
    const p = await settled(new FakeSync());
    p.add(A);
    assert.equal(p.session.addGame(1, ...B), false);
    assert.equal(p.session.changeGame(4, ...B), false);
    assert.deepEqual(p.session.view().games, list(A));
  });

  test('taps during a request change only the local list, and follow it', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.add(A);
    p.add(B);
    assert.deepEqual(p.record().sent.games, list(A));
    await p.clock.advance(0);
    assert.deepEqual(server.requests.map((r) => r.games.length), [1, 2]);
    assert.deepEqual(server.games, list(A, B));
  });
});

describe('answers that never arrive', () => {
  test('lost answer, then a correction: repeated unchanged, then the correction', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.script.push(lostAnswer);
    p.add(A);
    await p.clock.advance(0);
    p.session.changeGame(1, ...B);
    await p.clock.advance(5000);
    assert.deepEqual(server.requests.map((r) => r.games), [list(A), list(A), list(B)]);
    assert.deepEqual(server.games, list(B));
    assert.deepEqual(p.session.view().conflicts, []);
  });

  test('lost answer, then undo', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.script.push(lostAnswer);
    p.add(A);
    await p.clock.advance(0);
    p.session.undoLast();
    await p.clock.advance(5000);
    assert.deepEqual(server.games, []);
    assert.equal(p.session.view().phase, 'saved');
  });

  test('the outstanding request survives a closed app, unchanged', async () => {
    const server = new FakeSync();
    const first = await settled(server);
    first.script.push(lostRequest);
    first.add(A);
    await first.clock.advance(0);
    first.online = false;
    first.session.addGame(2, ...B);
    const again = await settled(server, { storage: first.storage });
    assert.deepEqual(server.requests.map((r) => r.games), [list(A), list(A, B)]);
    assert.deepEqual(again.session.view().games, list(A, B));
    assert.equal(server.writes, 2);
  });

  test('a request with no answer is given up after 8 s and retried', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.script.push(() => new Promise(() => {}));
    p.add(A);
    await p.clock.advance(7999);
    assert.equal(p.session.view().phase, 'saving');
    await p.clock.advance(1);
    assert.equal(p.session.view().phase, 'waiting');
    await p.clock.advance(1000);
    assert.deepEqual(server.games, list(A));
  });

  test('5xx and an answer that is not ours back off and keep the request', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.script.push(reply(503, null), reply(200, { hello: 'proxy' }), reply(409, null));
    p.add(A);
    await p.clock.advance(0);
    assert.ok(p.record().sent);
    await p.clock.advance(1000 + 2000 + 5000);
    assert.deepEqual(server.games, list(A));
  });
});

describe('the deciding game is held', () => {
  const decide = async (p) => {
    for (let i = 0; i < 3; i += 1) {
      p.add(A);
      await p.clock.advance(0);
    }
  };

  test('nothing is sent until the timer, and Finish skips the wait', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    await decide(p);
    await p.clock.advance(19999);
    assert.equal(server.games.length, 2);
    assert.equal(p.session.view().winner, 1);
    assert.equal(p.record().pending, true);
    await p.clock.advance(1);
    assert.equal(server.finishes, 1);
    assert.deepEqual(p.events, [['completed', CONFIRM]]);
    assert.equal(p.storage.getItem(KEY), null);

    const other = new FakeSync();
    const q = await settled(other);
    await decide(q);
    assert.equal(q.session.finish(), true);
    await q.clock.advance(0);
    assert.equal(other.finishes, 1);
  });

  test('no further game can be added', async () => {
    const p = await settled(new FakeSync());
    await decide(p);
    assert.equal(p.add(B), false);
  });

  test('the timer stops while hidden and starts over when visible', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    await decide(p);
    await p.clock.advance(15000);
    p.setVisible(false);
    await p.clock.advance(60000);
    assert.equal(server.finishes, 0);
    p.setVisible(true);
    await p.clock.advance(19999);
    assert.equal(server.finishes, 0);
    await p.clock.advance(1);
    assert.equal(server.finishes, 1);
  });

  test('the timer stops while a game is being corrected', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    await decide(p);
    p.session.setCorrecting(true);
    await p.clock.advance(60000);
    assert.equal(server.finishes, 0);
    p.session.setCorrecting(false);
    await p.clock.advance(20000);
    assert.equal(server.finishes, 1);
  });

  test('redrawing does not restart the timer', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    await decide(p);
    await p.clock.advance(10000);
    p.session.setCorrecting(false);
    p.session.online();
    await p.clock.advance(10000);
    assert.equal(server.finishes, 1);
  });

  test('decided before its last game: nothing is sent, no timer', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    [A, A, B, A].forEach(p.add);
    p.session.changeGame(3, ...A);
    assert.equal(p.session.view().decidedEarly, true);
    assert.equal(p.session.view().winner, null);
    await p.clock.advance(120000);
    assert.equal(server.finishes, 0);
    assert.equal(p.session.finish(), false);
    p.session.undoLast();
    await p.clock.advance(20000);
    assert.equal(server.finishes, 1);
    assert.deepEqual(server.games, list(A, A, A));
  });

  test('undo after an offline Finish takes it back', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    await decide(p);
    p.session.finish();
    assert.equal(p.session.view().canEdit, true);
    assert.equal(p.session.undoLast(), true);
    assert.equal(p.record().finished, false);
    p.goOnline();
    await p.clock.advance(60000);
    assert.equal(server.finishes, 0);
    assert.deepEqual(server.games, list(A, A));
  });

  describe('opening a correction takes back a Finish that has not gone out', () => {
    // No signal, decided, and agreed to: by the timer or by the tap.
    const agreed = async (server, how, options) => {
      const p = await settled(server, options);
      p.goOffline();
      await decide(p);
      if (how === 'tap') p.session.finish();
      else await p.clock.advance(20000);
      assert.equal(p.session.view().finished, true);
      return p;
    };

    for (const how of ['timer', 'tap']) {
      test(`signal returns meanwhile (${how}): only the corrected list is finished`, async () => {
        const server = new FakeSync();
        const p = await agreed(server, how);
        p.session.setCorrecting(true);
        assert.equal(p.record().finished, false);
        p.goOnline();
        p.setVisible(false);
        p.setVisible(true);
        p.session.retry();
        await p.clock.advance(120000);
        assert.equal(server.finishes, 0);
        assert.deepEqual(p.session.view().games, list(A, A, A));

        p.session.setCorrecting(false);
        p.session.changeGame(2, ...B);
        await p.clock.advance(60000);
        assert.deepEqual([server.finishes, server.games], [0, list(A, B, A)]);
        p.add(A);
        await p.clock.advance(20000);
        assert.deepEqual([server.finishes, server.games], [1, list(A, B, A, A)]);
      });
    }

    test('cancelled: held for the full time again, then sent', async () => {
      const server = new FakeSync();
      const p = await agreed(server, 'timer');
      p.session.setCorrecting(true);
      p.goOnline();
      await p.clock.advance(60000);
      p.session.setCorrecting(false);
      await p.clock.advance(19999);
      assert.equal(server.finishes, 0);
      await p.clock.advance(1);
      assert.deepEqual([server.finishes, server.games], [1, list(A, A, A)]);
    });

    test('a reload in the middle of it does not send it either', async () => {
      const server = new FakeSync();
      const p = await agreed(server, 'timer');
      p.session.setCorrecting(true);
      const again = await settled(server, { storage: p.storage });
      await again.clock.advance(19999);
      assert.equal(server.finishes, 0);
      assert.deepEqual(again.session.view().games, list(A, A, A));
    });

    test('an earlier request still waiting for its answer does not carry it along', async () => {
      const server = new FakeSync();
      const p = await settled(server);
      await p.clock.advance(0);
      p.script.push(lostRequest);
      p.add(A);
      await p.clock.advance(0); // game 1 is outstanding, unanswered
      p.goOffline();
      p.add(A);
      p.add(A);
      p.session.finish();
      p.session.setCorrecting(true);
      p.goOnline();
      await p.clock.advance(60000);
      assert.deepEqual([server.finishes, server.games], [0, list(A)]);
    });

    test('a second tab does not send it, nor agree while I correct', async () => {
      const server = new FakeSync();
      const storage = memoryStorage();
      const clock = fakeClock();
      const one = await agreed(server, 'timer', { storage, clock });
      const two = await settled(server, { storage, clock, online: false, visible: false });
      one.session.setCorrecting(true);
      two.goOnline(); // before it hears of the change
      two.session.storageChanged(KEY);
      await clock.advance(60000);
      assert.equal(server.finishes, 0);

      // Agreed to in the other tab, then back to the open correction.
      two.goOffline();
      one.setVisible(false);
      two.setVisible(true);
      assert.equal(two.session.finish(), true);
      one.session.storageChanged(KEY);
      assert.equal(one.record().finished, true); // that tab's word stands while I am away
      one.goOnline();
      await clock.advance(1000);
      assert.equal(server.finishes, 0);
      two.setVisible(false);
      one.setVisible(true);
      two.goOnline();
      await clock.advance(60000);
      assert.equal(server.finishes, 0);
      assert.equal(one.record().finished, false);
    });

    test('one already sent cannot be taken back, and the view says so', async () => {
      const server = new FakeSync();
      const p = await settled(server);
      await decide(p);
      p.script.push(lostAnswer);
      p.session.finish();
      p.session.setCorrecting(true);
      assert.equal(p.record().finished, true);
      assert.deepEqual([p.session.view().finishing, p.session.view().canEdit], [true, false]);
      p.session.setCorrecting(false);
      await p.clock.advance(5000);
      assert.equal(server.finishes, 1);
      assert.deepEqual(p.events, [['completed', CONFIRM]]);
    });
  });

  test('once the Finish is on its way nothing can be edited', async () => {
    const p = await settled(new FakeSync());
    await decide(p);
    await p.clock.advance(0);
    p.script.push(lostRequest);
    p.session.finish();
    await p.clock.advance(0);
    assert.equal(p.session.undoLast(), false);
    assert.equal(p.session.changeGame(1, ...B), false);
  });

  test('a Finish whose answer was lost settles on the next open', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    await decide(p);
    await p.clock.advance(0);
    p.script.push(lostAnswer);
    p.session.finish();
    await p.clock.advance(0);
    p.online = false;
    const again = await settled(server, { storage: p.storage });
    assert.deepEqual(again.events, [['completed', CONFIRM]]);
    assert.equal(server.finishes, 1);
    assert.equal(again.storage.getItem(KEY), null);
  });

  test('the match was made longer: the agreement is dropped and play goes on', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    await decide(p);
    await p.clock.advance(0);
    server.gamesToWin = 4;
    p.session.finish();
    await p.clock.advance(0);
    assert.equal(p.session.view().finished, false);
    assert.equal(p.session.view().winner, null);
    assert.deepEqual(server.games, list(A, A, A));
    assert.equal(p.add(A), true);
  });
});

describe('refusals', () => {
  test('a 400 is not repeated until an edit or Retry', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.script.push(reply(400, { error: 'invalid score' }));
    p.add(A);
    await p.clock.advance(120000);
    assert.equal(p.session.view().phase, 'failed');
    assert.equal(server.requests.length, 0);
    assert.equal(p.reports.length, 1);
    p.session.retry();
    await p.clock.advance(0);
    assert.deepEqual(server.games, list(A));
  });

  test('an identical conflict stops the loop', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    let refusals = 0;
    const refuse = async (srv) => { refusals += 1; return { status: 409, body: srv.state({ error: 'conflict' }) }; };
    p.script.push(refuse, refuse, refuse, refuse);
    p.add(A);
    await p.clock.advance(120000);
    assert.equal(refusals, 1);
    assert.equal(p.session.view().phase, 'failed');
  });

  test('made shorter while games were unsent: says so, keeps them, and undo leads on', async () => {
    const server = new FakeSync(4);
    const p = await settled(server);
    p.goOffline();
    [A, B, A, A, B].forEach(p.add);
    server.gamesToWin = 2;
    p.goOnline();
    await p.clock.advance(0);
    const v = p.session.view();
    assert.deepEqual([v.decidedEarly, v.bestOf, v.phase], [true, 3, 'waiting']);
    assert.deepEqual(v.games, list(A, B, A, A, B));
    await p.clock.advance(120000);
    assert.equal(server.requests.length, 1);
    // The same after a reload.
    const again = await settled(server, { storage: p.storage });
    assert.equal(again.session.view().decidedEarly, true);
    again.session.undoLast();
    again.session.undoLast();
    await again.clock.advance(20000);
    assert.deepEqual([server.finishes, server.games], [1, list(A, B, A)]);
  });

  for (const [name, games] of [['a game to send', [B]], ['a held result', [B, B, B]]]) {
    test(`another account signed in on this phone, ${name}: nothing is adopted, sent or dropped`, async () => {
      const server = new FakeSync();
      const p = await settled(server);
      p.goOffline();
      games.forEach(p.add);
      const mine = p.record().local;
      server.user = 8;
      server.write(list(A, A, A)); // and the match is over by now
      p.script.push(reply(401, { error: 'user' }), reply(401, { error: 'user' }));
      p.goOnline();
      await p.clock.advance(0);
      assert.equal(p.session.view().phase, 'auth');
      p.setVisible(false);
      p.setVisible(true); // reads the state, as the other account
      await p.clock.advance(60000);
      assert.equal(p.session.view().phase, 'auth');
      assert.deepEqual(p.events, []);
      assert.deepEqual(p.record().local, mine);
      assert.equal(server.requests.length, 0);
    });
  }

  test('404 stops, keeps the record, and Retry can bring it back', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.script.push(reply(404, null));
    p.add(A);
    await p.clock.advance(120000);
    assert.equal(p.session.view().phase, 'unavailable');
    assert.deepEqual(p.record().local, list(A));
    p.session.retry();
    await p.clock.advance(0);
    assert.deepEqual(server.games, list(A));
  });

  for (const [name, answer] of [
    ['a login redirect', { status: 200, loginRedirect: true, body: null }],
    ['401', { status: 401, body: null }],
    ['403', { status: 403, body: null }],
  ]) {
    test(`${name}: everything is kept, and sent once signed in`, async () => {
      const server = new FakeSync();
      const p = await settled(server);
      p.script.push(async () => answer);
      p.add(A);
      await p.clock.advance(60000);
      assert.equal(p.session.view().phase, 'auth');
      p.add(B);
      const again = await settled(server, { storage: p.storage });
      assert.deepEqual(server.games, list(A, B));
      assert.equal(again.session.view().phase, 'saved');
    });
  }
});

describe('states from the server', () => {
  test('a newer bootstrap is merged into unsent games, not put over them', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    p.add(A);
    p.add(B);
    server.post({ base_rev: 0, base_games: [], games: list(A), finish: false });
    const again = await settled(server, { storage: p.storage, online: false });
    assert.deepEqual(again.session.view().games, list(A, B));
    again.goOnline();
    await again.clock.advance(0);
    assert.deepEqual(server.games, list(A, B));
  });

  test('a stale bootstrap (a cached page) is ignored', async () => {
    const server = new FakeSync();
    const old = server.state();
    const p = await settled(server);
    p.add(A);
    await p.clock.advance(0);
    const again = await settled(server, { storage: p.storage, bootstrap: old, online: false });
    assert.deepEqual(again.session.view().games, list(A));
    assert.equal(again.record().base.rev, 1);
  });

  test('the other phone is picked up when this one is looked at again', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    server.post({ base_rev: 0, base_games: [], games: list(A), finish: false });
    p.setVisible(false);
    p.setVisible(true);
    await p.clock.advance(0);
    assert.deepEqual(p.session.view().games, list(A));
  });

  test('a read overtaken by a send is dropped', async () => {
    const server = new FakeSync();
    const p = phone(server, { start: false });
    let release;
    p.onGet = (srv) => {
      const body = srv.state();
      return new Promise((resolve) => { release = () => resolve({ status: 200, body }); });
    };
    p.session.start();
    p.add(A);
    await p.clock.advance(0);
    release();
    await p.clock.advance(0);
    assert.deepEqual(p.session.view().games, list(A));
    assert.deepEqual(server.games, list(A));
  });

  test('a game from the old form conflicts, and both scores are shown until OK', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    p.add(A);
    p.add(A);
    server.write(list(B));
    p.goOnline();
    await p.clock.advance(0);
    assert.deepEqual(server.games, list(B, A));
    const [c] = p.session.view().conflicts;
    assert.deepEqual([c.mine.side1, c.theirs.side1], [11, 7]);
    p.session.dismissConflicts();
    assert.deepEqual(p.session.view().conflicts, []);
    assert.deepEqual(p.record().conflicts, []);
  });
});

describe('finished elsewhere', () => {
  const finishedServer = (...scores) => {
    const server = new FakeSync();
    server.write(list(...scores));
    return server;
  };

  test('nothing of my own: straight to the match', async () => {
    const p = await settled(finishedServer(A, A, A));
    assert.deepEqual(p.events, [['left', DETAIL]]);
  });

  test('the same games: the record goes, and so do I', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    [A, A, A].forEach(p.add);
    server.write(list(A, A, A));
    p.goOnline();
    await p.clock.advance(0);
    assert.deepEqual(p.events, [['left', DETAIL]]);
    assert.equal(p.storage.getItem(KEY), null);
  });

  test('other games: both are shown, never the confirm page', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    [A, B].forEach(p.add);
    server.write(list(A, A, A));
    p.goOnline();
    await p.clock.advance(0);
    assert.deepEqual(p.events, [['elsewhere', DETAIL]]);
    const v = p.session.view();
    assert.deepEqual([v.elsewhere.theirs, v.elsewhere.mine], [list(A, A, A), list(A, B)]);
    assert.equal(v.canEdit, false);
    assert.equal(p.storage.getItem(KEY), null);
  });

  test('the record is kept until someone has seen the message', async () => {
    const server = finishedServer(A, A, A);
    const storage = memoryStorage();
    const before = await settled(new FakeSync(), { storage, online: false });
    before.add(B);
    const p = await settled(server, { storage, visible: false });
    assert.equal(p.events[0][0], 'elsewhere');
    assert.ok(storage.getItem(KEY));
    p.setVisible(true);
    assert.equal(storage.getItem(KEY), null);
  });

  test('my own different Finish is refused and explained', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    [B, B, B].forEach(p.add);
    p.session.finish();
    server.write(list(A, A, A));
    p.goOnline();
    await p.clock.advance(0);
    assert.deepEqual(p.events, [['elsewhere', DETAIL]]);
    assert.equal(server.finishes, 0);
  });

  test('my own equal Finish counts as mine', async () => {
    const server = new FakeSync();
    const p = await settled(server);
    p.goOffline();
    [A, A, A].forEach(p.add);
    p.session.finish();
    server.write(list(A, A, A));
    const again = await settled(server, { storage: p.storage });
    assert.deepEqual(again.events, [['completed', CONFIRM]]);
  });
});

describe('storage', () => {
  test('two tabs do not overwrite each other', async () => {
    const server = new FakeSync();
    const storage = memoryStorage();
    const one = await settled(server, { storage, online: false });
    const two = await settled(server, { storage, online: false });
    one.add(A);
    assert.equal(two.session.addGame(1, ...B), false); // game 1 exists by now
    two.session.addGame(2, ...B);
    one.session.storageChanged(KEY);
    assert.deepEqual(one.session.view().games, list(A, B));
  });

  test('two tabs finishing send it once and both leave', async () => {
    const server = new FakeSync();
    const storage = memoryStorage();
    const clock = fakeClock();
    const one = await settled(server, { storage, clock });
    const two = await settled(server, { storage, clock });
    [A, A, A].forEach(one.add);
    two.session.storageChanged(KEY);
    await clock.advance(0);
    one.session.finish();
    await clock.advance(0);
    two.session.storageChanged(KEY);
    await clock.advance(30000);
    assert.equal(server.finishes, 1);
    assert.equal(one.events[0][0], 'completed');
    assert.equal(two.events.length, 1);
  });

  test('a corrupt record is reported and replaced', async () => {
    for (const raw of ['{', 'null', '{"base":1}', '[]']) {
      const p = await settled(new FakeSync(), { storage: memoryStorage({ [KEY]: raw }) });
      assert.equal(p.reports.length > 0, true, raw);
      assert.equal(p.add(A), true);
      assert.deepEqual(p.record().local, list(A));
    }
  });

  test('storage that throws: carries on in memory and says so', async () => {
    const server = new FakeSync();
    const boom = () => { throw new Error('blocked'); };
    const p = await settled(server, { storage: { getItem: boom, setItem: boom, removeItem: boom }, online: false });
    p.add(A);
    p.add(B);
    assert.deepEqual(p.session.view().games, list(A, B));
    assert.equal(p.session.view().persistent, false);
    p.goOnline();
    await p.clock.advance(0);
    assert.deepEqual(server.games, list(A, B));
  });

  test('a full disk does not roll memory back to an older record', async () => {
    const storage = memoryStorage();
    const p = await settled(new FakeSync(), { storage, online: false });
    p.add(A);
    const write = storage.setItem;
    storage.setItem = () => { throw new Error('quota'); };
    p.add(B);
    assert.deepEqual(p.session.view().games, list(A, B));
    storage.setItem = write;
    p.session.changeGame(2, ...A);
    assert.deepEqual(p.record().local, list(A, A));
  });

  test('another user on this phone has another record', () => {
    assert.notEqual(MatchGames.storageKey(1, 7), MatchGames.storageKey(1, 8));
  });
});

describe('two phones, many orders', () => {
  // A small seeded generator: a failure names its seed.
  const generator = (seed) => () => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed / 2147483648;
  };

  test('they end equal to the server, each game number once', async () => {
    for (let seed = 1; seed <= 300; seed += 1) {
      const rand = generator(seed);
      const server = new FakeSync(9); // long enough never to be decided
      const clock = fakeClock();
      const phones = [await settled(server, { clock }), await settled(server, { clock })];
      for (let step = 0; step < 25; step += 1) {
        const p = phones[rand() < 0.5 ? 0 : 1];
        const what = rand();
        const score = [11, Math.floor(rand() * 9)];
        const games = p.session.view().games;
        if (what < 0.35 && games.length < 8) p.add(score);
        else if (what < 0.5 && games.length) p.session.changeGame(games[0].number, ...score);
        else if (what < 0.6) p.session.undoLast();
        else if (what < 0.7) p.goOffline();
        else if (what < 0.8) p.goOnline();
        else if (what < 0.9) p.script.push(rand() < 0.5 ? lostAnswer : lostRequest);
        else await clock.advance(Math.floor(rand() * 3000));
      }
      for (let i = 0; i < 4; i += 1) {
        for (const p of phones) {
          p.script.length = 0;
          p.goOnline();
          await clock.advance(60000);
        }
      }
      const numbers = server.games.map((g) => g.number);
      assert.equal(new Set(numbers).size, numbers.length, `seed ${seed}`);
      for (const p of phones) {
        assert.deepEqual(p.session.view().games, server.games, `seed ${seed}`);
        assert.equal(p.session.view().phase, 'saved', `seed ${seed}`);
      }
    }
  });
});

describe('the unsent notice', () => {
  const now = Date.UTC(2026, 11, 26);
  const day = 24 * 60 * 60 * 1000;
  const storageOf = (entries) => {
    const s = memoryStorage(entries);
    return { getItem: s.getItem, key: (i) => [...s.data.keys()][i], get length() { return s.data.size; } };
  };
  const rec = (over) => JSON.stringify({ pending: true, label: 'Ubaldo vs Luca', updated: now - day, ...over });

  test('lists this user\'s pending matches, the latest first', () => {
    const found = Notice.unsent(storageOf({
      'ttstats:games:v1:3:7': rec({ updated: now - 2 * day }),
      'ttstats:games:v1:4:7': rec({ label: 'Ubaldo vs Ann' }),
      'ttstats:games:v1:5:8': rec(),
      'ttstats:games:v1:6:7': rec({ pending: false }),
      'ttstats:games:v1:7:7': rec({ updated: now - 15 * day }),
      'ttstats:games:v1:8:7': '{',
      'ttstats:live:v1:9:7': rec(),
    }), 7, now);
    assert.deepEqual(found.map((r) => [r.match, r.label]), [[4, 'Ubaldo vs Ann'], [3, 'Ubaldo vs Luca']]);
  });

  test('reads what the recorder writes', async () => {
    const p = await settled(new FakeSync(), { online: false });
    p.add(A);
    const found = Notice.unsent(storageOf({ [KEY]: p.storage.getItem(KEY) }), 7, p.clock.now());
    assert.equal(found.length, 1);
  });
});

test('no scoring rule is typed into the client', () => {
  for (const name of ['match_games.js', 'match_games_page.js']) {
    const code = readFileSync(file(name), 'utf8').replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, '');
    assert.doesNotMatch(code, /(?<![\w.])(?:10|11|12|21)(?![\w.])/, name);
  }
});
