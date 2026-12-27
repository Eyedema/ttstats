const { test, expect } = require('@playwright/test');
const {
  applyProdCSP, buryRematch, createGamesMatch, gamesState, recordFromAnotherDevice,
} = require('./helpers');
const { THEM, heading, record, finish, expectTally } = require('./match-games-helpers');

/** The rematch buttons (KAN-128): from a finished match to the next one. */

const rematch = (page) => page.getByTestId('rematch');
const button = (page, name) => rematch(page).getByRole('button', { name });
const idFrom = (page) => Number(page.url().match(/matches\/(\d+)\//)[1]);

let refusals;
let source; // the match whose rematch a test started
test.beforeEach(async ({ page }) => {
  refusals = [];
  source = null;
  page.on('console', (msg) => {
    if (/content security policy|refused to/i.test(msg.text())) refusals.push(msg.text());
  });
  page.on('pageerror', (err) => refusals.push(String(err)));
  await applyProdCSP(page);
  // applyProdCSP() answers a request with the page it redirects to, under the
  // old address. This one goes through as it is, so the address can be read.
  // The pages it opens have their own specs under the CSP.
  await page.route('**/rematch/', (route) => route.continue());
});

test.afterEach(async ({ page }) => {
  if (source) await buryRematch(page, source);
  expect(refusals).toEqual([]);
});

async function finishedMatch(page) {
  const match = await createGamesMatch(page);
  await recordFromAnotherDevice(
    page, match.pk, [{ number: 1, side1: 11, side2: 7 }, { number: 2, side1: 11, side2: 9 }], true,
  );
  source = match.pk;
  return match;
}

test('finishing in the recorder leads to a rematch in the recorder', async ({ page }) => {
  const match = await createGamesMatch(page);
  await page.goto(match.url);
  await record(page, THEM, '11 – 7');
  await record(page, THEM, '11 – 9');
  await finish(page);
  source = match.pk;
  await page.waitForURL(new RegExp(`/matches/${match.pk}/$`));

  await button(page, 'Rematch').tap();
  await expect(heading(page)).toHaveText('Who won game 1?');
  await expectTally(page, 0, 0);
  expect(idFrom(page)).not.toBe(match.pk);
});

test('Score live asks who serves in the new match', async ({ page }) => {
  const match = await finishedMatch(page);
  await page.goto(`/pingpong/matches/${match.pk}/`);
  await button(page, 'Score live').tap();
  await page.waitForURL(/\/live\/$/);
  await expect(page.getByRole('heading', { name: /serving/ })).toBeVisible();
  expect(idFrom(page)).not.toBe(match.pk);
});

test('a wrong tap on Score live is undone by going back and tapping Rematch', async ({ page }) => {
  const match = await finishedMatch(page);
  await page.goto(`/pingpong/matches/${match.pk}/`);
  await button(page, 'Score live').tap();
  await page.waitForURL(/\/live\/$/);
  const pk = idFrom(page);
  await page.goto(`/pingpong/matches/${match.pk}/`);
  await button(page, 'Rematch').tap();
  await expect(heading(page)).toHaveText('Who won game 1?');
  expect(idFrom(page)).toBe(pk);
});

test('a double tap makes one match', async ({ page }) => {
  const match = await finishedMatch(page);
  await page.goto(`/pingpong/matches/${match.pk}/`);
  await button(page, 'Rematch').dblclick();
  await expect(heading(page)).toHaveText('Who won game 1?');
  const pk = idFrom(page);
  // Matches are numbered in order: a second one would be the next.
  expect((await page.request.get(`/pingpong/matches/${pk + 1}/`)).status()).toBe(404);
});

test('Today offers the last opponent again, inside the screen', async ({ page }) => {
  await page.goto('/pingpong/');
  const card = page.getByTestId('play-again');
  // The seeded matches are the newest ones: a spec's own are dated long ago.
  await expect(card.getByRole('heading')).toHaveText(/^Play again vs E2E /);
  source = Number((await rematch(page).getAttribute('action')).match(/matches\/(\d+)\//)[1]);
  const { width } = page.viewportSize();
  for (const name of ['Rematch', 'Score live']) {
    const box = await button(page, name).boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(width);
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  // Centred first: the fixed tab bar could cover it.
  await button(page, 'Rematch').evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await button(page, 'Rematch').tap();
  await expect(heading(page)).toHaveText('Who won game 1?');
  expect((await gamesState(page, idFrom(page))).games).toEqual([]);
});
