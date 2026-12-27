const { test, expect } = require('@playwright/test');
const {
  applyProdCSP, createGamesMatch, dropAcks, gamesState, goOffline, goOnline, recordFromAnotherDevice,
} = require('./helpers');
const {
  ME, THEM, SYNC, heading, status, winner, rows, undo, key, record, finish, expectTally,
} = require('./match-games-helpers');

/**
 * The between-games recorder in WebKit at iPhone size, under the production
 * CSP: two taps per game, corrections, the held result, and what the user is
 * told when a request does not get through.
 *
 * With the app closed and reopened offline: match-games.pwa.spec.js.
 * Merging and the send loop: tests/js/match_games.test.mjs.
 */

const game = (number, side1, side2) => ({ number, side1, side2 });

let refusals;
test.beforeEach(async ({ page }) => {
  refusals = [];
  page.on('console', (msg) => {
    if (/content security policy|refused to/i.test(msg.text())) refusals.push(msg.text());
  });
  page.on('pageerror', (err) => refusals.push(String(err)));
  await applyProdCSP(page);
});

test.afterEach(() => {
  expect(refusals).toEqual([]);
});

async function open(page, options) {
  const match = await createGamesMatch(page, options);
  await page.goto(match.url);
  await expect(heading(page)).toHaveText('Who won game 1?');
  return match;
}

/** The confirmation confirms and shows the match. (Its URL stays on /confirm/
 *  here: applyProdCSP's route follows the redirect itself.) */
async function expectResult(page, pk) {
  await page.waitForURL(new RegExp(`/pingpong/match(es)?/${pk}/(confirm/)?$`));
  await expect(page.getByText('You have agreed to this.')).toBeVisible();
}

test('two taps record a game, and the page asks about the next', async ({ page }) => {
  const match = await open(page, { bestOf: 5 });
  await expect(page.locator('[data-mg-pads]')).toBeHidden();

  await winner(page, ME).tap();
  await expect(page.locator('[data-mg-prompt]')).toHaveText(`How many points did ${THEM} get?`);
  await key(page, '11 – 7').tap();

  await expect(heading(page)).toHaveText('Who won game 2?');
  await expect(heading(page)).toBeFocused();
  await expect(page.locator('[data-mg-pads]')).toBeHidden();
  await expectTally(page, 1, 0);
  await expect(rows(page)).toHaveCount(1);
  await expect(status(page)).toHaveText('Saved');
  expect((await gamesState(page, match.pk)).games).toEqual([game(1, 11, 7)]);

  // The other side's win reads winner first on the key, side 1 first in the row.
  await record(page, THEM, '11 – 9');
  await expectTally(page, 1, 1);
  await expect(rows(page).nth(1)).toContainText('9 – 11');
});

test('a double tap on a winner records nothing, and the other name switches', async ({ page }) => {
  const match = await open(page);
  const before = await winner(page, ME).boundingBox();
  await winner(page, ME).dblclick();
  await expect(winner(page, ME)).toHaveAttribute('aria-pressed', 'true');
  // It did not move from under the thumb when the pad appeared.
  expect(await winner(page, ME).boundingBox()).toEqual(before);
  await expect(rows(page)).toHaveCount(0);

  await winner(page, THEM).tap();
  await expect(winner(page, ME)).toHaveAttribute('aria-pressed', 'false');
  await key(page, '11 – 0').tap();
  await expect(rows(page)).toHaveCount(1);
  await expect(status(page)).toHaveText('Saved');
  expect((await gamesState(page, match.pk)).games).toEqual([game(1, 0, 11)]);
});

test('deuce: 10 is on the first pad, longer games on the second', async ({ page }) => {
  await open(page, { bestOf: 5 });
  await record(page, ME, '12 – 10');
  await expect(rows(page).first()).toContainText('12 – 10');

  await winner(page, THEM).tap();
  await page.getByRole('button', { name: '11 or more' }).tap();
  await expect(key(page, '13 – 11')).toBeVisible();
  await expect(key(page, '11 – 7')).toBeHidden();
  await page.getByRole('button', { name: 'Back', exact: true }).tap();
  await expect(key(page, '11 – 7')).toBeVisible();
  await page.getByRole('button', { name: '11 or more' }).tap();
  await key(page, '14 – 12').tap();
  await expect(rows(page).nth(1)).toContainText('12 – 14');
  // The next game starts on the ordinary pad again.
  await winner(page, ME).tap();
  await expect(key(page, '11 – 7')).toBeVisible();
});

test('undo, and correcting an earlier game', async ({ page }) => {
  const match = await open(page, { bestOf: 5 });
  await record(page, ME, '11 – 7');
  await record(page, ME, '11 – 3');
  await expect(status(page)).toHaveText('Saved');

  await rows(page).first().tap();
  await expect(heading(page)).toHaveText('Fix game 1: who won?');
  await expect(winner(page, ME)).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'Cancel' }).tap();
  await expect(heading(page)).toHaveText('Who won game 3?');

  await rows(page).first().tap();
  await record(page, THEM, '11 – 8');
  await expect(rows(page).first()).toContainText('8 – 11');
  await expectTally(page, 1, 1);

  await undo(page).tap();
  await expect(heading(page)).toHaveText('Who won game 2?');
  await expect.poll(async () => (await gamesState(page, match.pk)).games).toEqual([game(1, 8, 11)]);
});

test('Finish match completes it and leads to the confirmation', async ({ page }) => {
  const match = await open(page);
  await record(page, ME, '11 – 7');
  await record(page, ME, '11 – 5');
  await expect(page.locator('[data-mg-result-heading]')).toHaveText(`${ME} wins 2 – 0`);
  await expect(page.locator('[data-mg-question]')).toBeHidden();
  // Held: the server has not been told.
  expect((await gamesState(page, match.pk)).finished).toBe(false);

  await finish(page);
  await expectResult(page, match.pk);
  expect((await gamesState(page, match.pk)).finished).toBe(true);
  expect(await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('ttstats:games:')))).toEqual([]);
});

test('a decided match sends itself after 20 seconds, unless undone', async ({ page }) => {
  await page.clock.install();
  const match = await open(page);
  await record(page, ME, '11 – 7');
  await expect(status(page)).toHaveText('Saved');
  await record(page, ME, '11 – 5');

  await page.clock.runFor(15000);
  await undo(page).tap();
  await page.clock.runFor(30000);
  await expect(heading(page)).toHaveText('Who won game 2?');
  expect((await gamesState(page, match.pk)).finished).toBe(false);

  await record(page, ME, '11 – 6');
  await page.clock.runFor(19000);
  expect((await gamesState(page, match.pk)).finished).toBe(false);
  await page.clock.runFor(1500);
  await expectResult(page, match.pk);
  const state = await gamesState(page, match.pk);
  expect([state.finished, state.games]).toEqual([true, [game(1, 11, 7), game(2, 11, 6)]]);
});

test('a lost answer is repeated and saved once', async ({ page }) => {
  const match = await open(page);
  const acks = await dropAcks(page, { url: SYNC });
  await record(page, ME, '11 – 7');
  await expect(status(page)).toHaveText('On this phone, not sent yet');
  await expect(status(page)).toHaveText('Saved', { timeout: 10000 });
  expect(acks.dropped).toBe(1);
  const state = await gamesState(page, match.pk);
  expect([state.rev, state.games]).toEqual([1, [game(1, 11, 7)]]);
});

test('unsent scores are flagged on Today and Play until they are sent', async ({ page }) => {
  const match = await open(page);
  await goOffline(page);
  await record(page, ME, '11 – 7');
  await expect(status(page)).toHaveText('On this phone, not sent yet');
  await goOnline(page);
  // Keep it from sending in the moment before we leave.
  await page.route(SYNC, (route) => route.abort('failed'));

  for (const path of ['/pingpong/', '/pingpong/play/']) {
    await page.goto(path);
    const notice = page.locator('[data-games-unsent]');
    await expect(notice).toBeVisible();
    await expect(notice.getByRole('link')).toHaveCount(1);
    await expect(notice).toContainText(`${ME} vs ${THEM}`);
  }
  await page.unroute(SYNC);
  await page.locator('[data-games-unsent] a').tap();
  await expect(status(page)).toHaveText('Saved');
  expect((await gamesState(page, match.pk)).games).toEqual([game(1, 11, 7)]);

  await page.goto('/pingpong/');
  await expect(page.locator('[data-games-unsent]')).toBeHidden();
});

test('an expired session keeps the scores and offers to sign in', async ({ page }) => {
  await open(page);
  await page.route(SYNC, (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<html>login</html>' }));
  await record(page, ME, '11 – 7');
  await expect(status(page)).toHaveText('Sign in to save');
  const link = page.getByRole('link', { name: 'Sign in' });
  await expect(link).toHaveAttribute('href', /login.*next=.*games/);
  await expect(rows(page)).toHaveCount(1);
});

test('two phones: both scores of a contested game are shown until OK', async ({ page }) => {
  const match = await open(page, { bestOf: 5 });
  await recordFromAnotherDevice(page, match.pk, [game(1, 11, 4)]);
  await record(page, THEM, '11 – 6');

  const notice = page.locator('[data-mg-conflicts]');
  await expect(notice).toContainText('Game 1 was already saved as 11 – 4. You had 6 – 11.');
  await expect(rows(page).first()).toContainText('11 – 4');
  await notice.getByRole('button', { name: 'OK' }).tap();
  await expect(notice).toBeHidden();
});

test('finished on the other phone: shown, never confirmed for me', async ({ page }) => {
  const match = await open(page);
  // Only this phone's requests are cut, and only until the other one is done.
  const cut = (route) => route.abort('failed');
  await page.route(SYNC, cut);
  await record(page, THEM, '11 – 6');
  const theirs = await recordFromAnotherDevice(page, match.pk, [game(1, 11, 4), game(2, 11, 4)], true);
  expect(theirs.status()).toBe(200);
  await page.unroute(SYNC, cut);
  await page.evaluate(() => window.dispatchEvent(new Event('online')));

  await expect(page.locator('[data-mg-result-heading]')).toHaveText('This match was already finished as 2 – 0.');
  await expect(page.locator('[data-mg-result-note]')).toContainText('This phone had 0 – 1');
  await page.getByRole('link', { name: 'See the match' }).tap();
  await page.waitForURL(`**/pingpong/matches/${match.pk}/`);
});

test('nothing overflows on a small phone, with the most games and long pad', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await open(page, { bestOf: 7 });
  for (const name of [ME, THEM, ME, THEM, ME, THEM]) await record(page, name, '11 – 7');
  await winner(page, ME).tap();
  await page.getByRole('button', { name: '11 or more' }).tap();
  await key(page, '32 – 30').scrollIntoViewIfNeeded();
  await expect(key(page, '32 – 30')).toBeInViewport();
  const wide = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(wide).toBe(false);
  await key(page, '32 – 30').tap();
  await expect(page.locator('[data-mg-result-heading]')).toHaveText(`${ME} wins 4 – 3`);
});

test('signal returning while a game is being fixed does not send the old result', async ({ page }) => {
  const match = await open(page);
  await record(page, ME, '11 – 7');
  await expect(status(page)).toHaveText('Saved');
  await goOffline(page);
  await record(page, ME, '11 – 5');
  await finish(page);
  await expect(page.locator('[data-mg-result-note]')).toContainText('Saved on this phone');

  await rows(page).nth(1).tap();
  await expect(heading(page)).toHaveText('Fix game 2: who won?');
  await goOnline(page);
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.waitForTimeout(1500);
  await expect(heading(page)).toHaveText('Fix game 2: who won?');
  expect((await gamesState(page, match.pk)).finished).toBe(false);

  // Cancel: nothing changed, and the result has to be agreed to again.
  await page.getByRole('button', { name: 'Cancel' }).tap();
  await expect(page.getByRole('button', { name: 'Finish match' })).toBeVisible();
  await expect(page.locator('[data-mg-result-note]')).toContainText('Undo if it’s wrong');

  await rows(page).nth(1).tap();
  await record(page, THEM, '11 – 5');
  await expect(heading(page)).toHaveText('Who won game 3?');
  await expect(status(page)).toHaveText('Saved');
  const state = await gamesState(page, match.pk);
  expect([state.finished, state.games]).toEqual([false, [game(1, 11, 7), game(2, 5, 11)]]);
});

test.describe('a double tap on the deciding score never finishes the match', () => {
  const finishButton = (page) => page.getByRole('button', { name: 'Finish match' });

  async function expectHeldThenFinish(page, match, press) {
    await expect(page.locator('[data-mg-result]')).toBeVisible();
    await page.waitForTimeout(1000);
    await expect(finishButton(page)).toBeVisible();
    await expect(undo(page)).toBeVisible();
    expect((await gamesState(page, match.pk)).finished).toBe(false);
    await press();
    await expectResult(page, match.pk);
  }

  // Two-line names push the Finish button up into the first row of keys.
  for (const [width, height] of [[320, 568], [390, 664]]) {
    test(`two taps in one place, ${width} px and long names`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      const match = await createGamesMatch(page);
      await page.route(`**${match.url}`, async (route) => {
        const response = await route.fetch();
        const body = (await response.text()).replaceAll(ME, 'Ubaldo Puocci & Alessandro');
        await route.fulfill({ response, body });
      });
      await page.goto(match.url);
      await record(page, 'Alessandro', '11 – 7');
      await winner(page, 'Alessandro').tap();
      const box = await key(page, '11 – 1').boundingBox();
      const [x, y] = [box.x + box.width / 2, box.y + 5];
      await page.touchscreen.tap(x, y);
      await page.touchscreen.tap(x, y);
      await expectHeldThenFinish(page, match, () => finishButton(page).tap());
    });
  }

  test('wherever the button is, and however often it is tapped', async ({ page }) => {
    const match = await open(page);
    await record(page, ME, '11 – 7');
    await winner(page, ME).tap();
    await page.evaluate(async () => {
      document.querySelector('[data-mg-pad="short"] [data-loser="1"]').click();
      for (let i = 0; i < 5; i += 1) {
        document.querySelector('[data-mg-finish]').click();
        await new Promise((resolve) => setTimeout(resolve, 300));
      }
    });
    await expectHeldThenFinish(page, match, () => finishButton(page).tap());
  });

  test('with the keyboard', async ({ page }) => {
    const match = await open(page);
    await record(page, ME, '11 – 7');
    await winner(page, ME).tap();
    await key(page, '11 – 1').focus();
    await page.keyboard.press('Enter');
    await page.keyboard.press('Enter');
    await expect(page.locator('[data-mg-result-heading]')).toBeFocused();
    await expectHeldThenFinish(page, match, async () => {
      await finishButton(page).focus();
      await page.keyboard.press('Enter');
    });
  });
});

test('the form for a new game is not offered while fixing one', async ({ page }) => {
  await open(page, { bestOf: 5 });
  const byHand = page.getByRole('link', { name: 'Enter it by hand' });
  await winner(page, ME).tap();
  await page.getByRole('button', { name: '11 or more' }).tap();
  await expect(byHand).toBeVisible();
  await key(page, '13 – 11').tap();

  await rows(page).first().tap();
  await page.getByRole('button', { name: '11 or more' }).tap();
  await expect(key(page, '14 – 12')).toBeVisible();
  await expect(byHand).toBeHidden();
  await page.getByRole('button', { name: 'Cancel' }).tap();

  await winner(page, ME).tap();
  await page.getByRole('button', { name: '11 or more' }).tap();
  await expect(byHand).toBeVisible();
});

test('another account signed in on this phone: refused, and the scores are kept', async ({ page }) => {
  const match = await open(page);
  // What the server says when the session is somebody else's: this page's own
  // user id, sent with the scores, is not the one signed in.
  const mine = await page.evaluate(() => JSON.parse(document.getElementById('match-games-config').textContent).user_id);
  let said;
  await page.route(SYNC, async (route) => {
    const body = route.request().postDataJSON();
    if (!body) return route.fallback();
    said = body.user_id;
    return route.fallback({ postData: JSON.stringify({ ...body, user_id: mine + 1 }) });
  });
  await record(page, ME, '11 – 7');
  await expect(status(page)).toHaveText('Sign in to save');
  expect(said).toBe(mine);
  await expect(rows(page)).toHaveCount(1);
  expect((await gamesState(page, match.pk)).games).toEqual([]);
  await page.unroute(SYNC);
  await page.reload();
  await expect(status(page)).toHaveText('Saved');
  expect((await gamesState(page, match.pk)).games).toEqual([game(1, 11, 7)]);
});
