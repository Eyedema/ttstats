const { test, expect } = require('@playwright/test');
const {
  E2E_PASSWORD, PROD_CSP, applyProdCSP, createGamesMatch, releaseProdCSP,
} = require('./helpers');
const { finish, record } = require('./match-games-helpers');
const {
  FINISH_AUTH, GLICKO_AUTH, UMPIRE_AUTH, watchFinish, finishLog, matchUrl, expectComplete, expectStill,
} = require('./match-finish-helpers');

let refusals;
test.beforeEach(async ({ page }) => {
  refusals = [];
  page.on('console', (msg) => {
    if (/content security policy|refused to/i.test(msg.text())) refusals.push(msg.text());
  });
  await applyProdCSP(page);
});
test.afterEach(() => expect(refusals).toEqual([]));

require('./match-finish-cases')(test);

/** Take the form's POST and leave the page where it is, so no other spec
 *  finds a rematch or a confirmation this one made. */
async function holdPost(page, glob) {
  const posts = [];
  await page.route(glob, (route) => {
    posts.push(route.request().method());
    return route.fulfill({ status: 204, body: '' });
  });
  return posts;
}

test.describe('for the winner', () => {
  test.use({ storageState: FINISH_AUTH });

  test('Rematch works while it plays', async ({ page }) => {
    const url = await matchUrl(page, 'Thaddeus');
    await watchFinish(page);
    const posts = await holdPost(page, '**/rematch/');
    await page.goto(url, { waitUntil: 'commit' });
    await page.getByTestId('rematch').getByRole('button', { name: 'Rematch' }).tap();
    await expect.poll(() => posts).toEqual(['POST']);
    expect((await finishLog(page)).during).toEqual([{ action: `${url}rematch/`, playing: true }]);
  });

  test('leaving in the middle and coming back finds it finished', async ({ page }) => {
    const url = await matchUrl(page, 'Thaddeus');
    await watchFinish(page);
    await page.goto(url, { waitUntil: 'commit' });
    await page.waitForSelector('.is-finishing');
    await page.goto('/pingpong/play/');
    await page.goBack();
    await page.waitForURL(`**${url}`);
    await page.waitForLoadState('load');
    await expectComplete(page);
  });

  test('finishing in the recorder leads straight into it', async ({ page }) => {
    const match = await createGamesMatch(page, {
      opponent: 'E2E Finish Rival', datePlayed: new Date().toISOString().slice(0, 16),
    });
    await watchFinish(page);
    await page.goto(match.url);
    await record(page, 'E2E Finisher', '11 – 7');
    await record(page, 'E2E Finisher', '11 – 9');
    await finish(page);
    await page.waitForURL(new RegExp(`/matches/${match.pk}/$`));
    await expect.poll(async () => (await finishLog(page)).started).toContain('fx-land');
    await expect(page.locator('.is-finishing')).toHaveCount(0, { timeout: 4000 });
    await expectComplete(page);
  });

  test("the scoreboard's way in, a redirect, plays it too", async ({ page }) => {
    const url = await matchUrl(page, 'Thaddeus');
    await releaseProdCSP(page); // WebKit cannot follow a redirect it answers
    await watchFinish(page);
    await page.goto(url.replace('/matches/', '/match/') + 'confirm/');
    await expect(page).toHaveURL(new RegExp(`${url}$`));
    await expect.poll(async () => (await finishLog(page)).started).toContain('fx-land');
  });

  test('a saved copy does not play it', async ({ page }) => {
    const url = await matchUrl(page, 'Thaddeus');
    await watchFinish(page);
    await page.route(`**${url}`, async (route) => {
      const response = await route.fetch();
      const html = await response.text();
      await route.fulfill({
        response,
        headers: { ...response.headers(), 'content-security-policy': PROD_CSP },
        body: html.replace('data-freshness="network"', 'data-freshness="snapshot"'),
      });
    });
    await page.goto(url);
    await expect(page.locator('html')).toHaveAttribute('data-freshness', 'snapshot');
    await expectStill(page);
  });

  for (const [what, sabotage] of [
    ['reading storage is refused', () => {
      Object.defineProperty(window, 'localStorage', { get() { throw new Error('blocked'); } });
    }],
    ['writing to storage is refused', () => {
      Storage.prototype.setItem = () => { throw new Error('full'); };
    }],
    ['the script fails', () => { window.matchMedia = undefined; }],
  ]) {
    test(`it does not play when ${what}`, async ({ page }) => {
      const url = await matchUrl(page, 'Thaddeus');
      await watchFinish(page);
      await page.addInitScript(sabotage);
      await page.goto(url);
      await expectStill(page);
    });
  }

  for (const [what, sabotage] of [
    ['stops', () => { window.requestAnimationFrame = () => 0; }],
    ['throws', () => { window.requestAnimationFrame = () => { throw new Error('no'); }; }],
  ]) {
    test(`a count that ${what} still ends on the right number`, async ({ page }) => {
      const url = await matchUrl(page, 'Thaddeus');
      await watchFinish(page);
      await page.addInitScript(sabotage);
      await page.goto(url);
      await expect(page.locator('.is-finishing')).toHaveCount(0, { timeout: 4000 });
      await expectComplete(page);
    });
  }
});

test.describe('for the loser', () => {
  test.use({ storageState: GLICKO_AUTH });

  test('Confirm works while it plays', async ({ page }) => {
    const url = await matchUrl(page);
    await watchFinish(page);
    const posts = await holdPost(page, '**/confirm/');
    await page.goto(url, { waitUntil: 'commit' });
    await page.getByRole('button', { name: /^Confirm/ }).tap();
    await expect.poll(() => posts).toEqual(['POST']);
    expect((await finishLog(page)).during).toEqual([
      { action: `${url.replace('/matches/', '/match/')}confirm/`, playing: true },
    ]);
  });
});

test.describe('for staff who did not play', () => {
  test.use({ storageState: UMPIRE_AUTH });

  test('it is the normal page', async ({ page }) => {
    const url = await matchUrl(page, 'Thaddeus');
    await watchFinish(page);
    await page.goto(url);
    await expectStill(page);
    await expect(page.locator('[data-finish], [data-viewer-rating]')).toHaveCount(0);
  });
});

test.describe('for somebody else', () => {
  test('there is no page', async ({ page, browser }) => {
    const finisher = await browser.newContext({ storageState: FINISH_AUTH });
    const url = await matchUrl(await finisher.newPage(), 'Thaddeus');
    await finisher.close();
    expect((await page.goto(url)).status()).toBe(404);
  });
});

test.describe('a confirmed win that unlocked something', () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test('shows the achievements one after the other', async ({ page }) => {
    await releaseProdCSP(page);
    await page.goto('/accounts/login/');
    await page.fill('input[name="username"]', 'e2e-reader');
    await page.fill('input[name="password"]', E2E_PASSWORD);
    await Promise.all([page.waitForURL(/\/pingpong\//), page.click('button[type="submit"]')]);
    const url = await matchUrl(page, 'E2E Reader Off');
    await applyProdCSP(page);
    await watchFinish(page);
    await page.goto(url, { waitUntil: 'commit' });
    await page.waitForSelector('.is-finishing [data-unlock]');
    const delays = await page.locator('[data-unlock]').evaluateAll(
      (rows) => rows.map((row) => parseFloat(getComputedStyle(row).animationDelay)),
    );
    expect(delays.length).toBeGreaterThan(1);
    expect(delays.slice(0, 3)).toEqual([0.92, 1.07, 1.22].slice(0, delays.length));
    await expect(page.locator('.is-finishing')).toHaveCount(0, { timeout: 4000 });
    await expectComplete(page);
    await expect(page.locator('[data-viewer-rating]')).not.toContainText('if agreed');
    await expect(page.locator('main')).toContainText('Ratings have been updated.');
  });
});
