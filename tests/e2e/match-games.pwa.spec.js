const base = require('@playwright/test');
const { gamesState } = require('./helpers');
const { startOfflineProxy } = require('./offline-proxy');
const { ME, THEM, heading, status, rows, undo, record, finish, expectTally } = require('./match-games-helpers');

/**
 * The between-games recorder with no signal, through the real service worker
 * (`iphone-pwa`). The network is cut by offline-proxy.js, never
 * context.setOffline(): WebKit fails those loads before the worker runs.
 *
 * Every match here is started through the real form, because that is how the
 * page is first reached: the worker has to store it from the navigation the
 * POST's redirect makes. The `offline_snapshots` flag is off, as in
 * production.
 */
const test = base.test.extend({
  // Depends on `context` so it is torn down first (scoreboard-offline.pwa.spec.js).
  net: async ({ baseURL, context }, use) => {
    const net = await startOfflineProxy(baseURL);
    await use(net);
    await net.close();
  },
});
const { expect } = base;

// Finishing a match empties the club's cached "recent matches" on Today, and
// the next person to open Today fills it with THEIR matches for everybody
// (views.DashboardView._recent_matches: cached per club, filtered per user).
// offline-snapshots.pwa.spec.js asserts on what one reader's Today names, so
// put this user's back, as it was before this file ran.
test.afterEach(async ({ page }) => {
  await page.request.get('/pingpong/');
});

const game = (number, side1, side2) => ({ number, side1, side2 });

/** Play -> Record a match -> an opponent -> Start match. */
async function startThroughTheForm(page, net, { bestOf = '3' } = {}) {
  await page.goto(net.origin + '/pingpong/play/');
  await expect
    .poll(() => page.evaluate(() => Boolean(navigator.serviceWorker.controller)), { timeout: 10000 })
    .toBe(true);
  await page.getByRole('link', { name: /Record a match/ }).tap();
  await page.waitForURL('**/matches/add/?mode=games');
  // The page enhances its selects; set the real ones, as the enhancement does.
  await page.locator('select[name="player2"]').evaluate((select, label) => {
    select.value = [...select.options].find((o) => o.textContent.trim() === label).value;
    select.dispatchEvent(new Event('change', { bubbles: true }));
  }, THEM);
  await page.evaluate((value) => {
    const field = document.querySelector('select[name="best_of"], input[name="best_of"][value="' + value + '"]');
    if (field.tagName === 'SELECT') field.value = value; else field.checked = true;
    // Old, so it does not sit on Today for the other specs (the prefilled
    // date itself is covered by test_match_games.py).
    document.querySelector('[name="date_played"]').value = '2024-01-06T12:00';
  }, bestOf);
  await page.getByRole('button', { name: 'Start match' }).tap();
  await page.waitForURL(/\/matches\/\d+\/games\/$/);
  await expect(heading(page)).toHaveText('Who won game 1?');
  const path = new URL(page.url()).pathname;
  await expect.poll(() => stored(page, path), { timeout: 10000 }).toBe(true);
  return { path, pk: Number(path.match(/matches\/(\d+)/)[1]) };
}

function stored(page, path) {
  return page.evaluate(async (p) => {
    for (const name of await caches.keys()) {
      if (name.startsWith('ttstats-live-') && (await (await caches.open(name)).match(location.origin + p))) return true;
    }
    return false;
  }, path);
}

async function reconnect(page, net) {
  net.setMode('online');
  // A phone leaving airplane mode fires this; the proxy cannot.
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
}

test('games recorded offline survive a reload and are saved exactly once', async ({ page, net }) => {
  const { pk } = await startThroughTheForm(page, net, { bestOf: '5' });
  net.setMode('offline');

  // Reached only through the form, and it reopens.
  expect((await page.reload()).ok()).toBe(true);
  await expect(heading(page)).toHaveText('Who won game 1?');
  await record(page, ME, '11 – 7');
  await record(page, THEM, '11 – 9');
  await record(page, ME, '11 – 2');
  await undo(page).tap();
  await expect(status(page)).toHaveText('On this phone, not sent yet');

  expect((await page.reload()).ok()).toBe(true);
  await expect(rows(page)).toHaveCount(2);
  await expectTally(page, 1, 1);

  await reconnect(page, net);
  await expect(status(page)).toHaveText('Saved', { timeout: 40000 });
  const state = await gamesState(page, pk);
  expect(state.games).toEqual([game(1, 11, 7), game(2, 9, 11)]);
  await page.waitForTimeout(1500);
  expect((await gamesState(page, pk)).rev).toBe(state.rev);
});

test('finished offline: it says so, and completes on the next open with signal', async ({ page, net }) => {
  const { path, pk } = await startThroughTheForm(page, net);
  net.setMode('offline');
  await record(page, ME, '11 – 7');
  await record(page, ME, '11 – 9');
  await finish(page);
  await expect(page.locator('[data-mg-result-note]')).toContainText('Saved on this phone');
  expect((await page.reload()).ok()).toBe(true);
  await expect(page.locator('[data-mg-result-heading]')).toHaveText(`${ME} wins 2 – 0`);
  expect((await gamesState(page, pk)).finished).toBe(false);

  net.setMode('online');
  await page.goto(net.origin + path);
  await page.waitForURL(`**/pingpong/matches/${pk}/`);
  const state = await gamesState(page, pk);
  expect([state.finished, state.games]).toEqual([true, [game(1, 11, 7), game(2, 11, 9)]]);
  // A finished match must not reopen from the cache.
  await expect.poll(() => stored(page, path)).toBe(false);
});

test('opened from its icon with no signal, the app leads back to the match', async ({ page, net }) => {
  const { path } = await startThroughTheForm(page, net);
  net.setMode('offline');
  await record(page, ME, '11 – 7');

  await page.goto(net.origin + '/pingpong/');
  await expect(page.locator('[data-offline-page]')).toBeVisible();
  await expect(page.getByText('Matches you can keep scoring')).toBeVisible();
  await page.locator(`a[href="${path}"]`).tap();
  await expect(rows(page)).toHaveCount(1);
  await expect(heading(page)).toHaveText('Who won game 2?');
});

test('the sync JSON is never answered from a cache', async ({ page, net }) => {
  const { path } = await startThroughTheForm(page, net);
  const read = () => page.evaluate(
    (p) => fetch(p + 'sync/').then((r) => r.status, () => 'failed'), path);
  expect(await read()).toBe(200);
  net.setMode('offline');
  expect(await read()).toBe('failed');
});
