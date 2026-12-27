const { expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

/**
 * Head to head (KAN-176) in one theme: menu to rival without choosing anything,
 * what fits on the first screen, switching opponent, the chart. Light runs from
 * head-to-head.spec.js, dark from its .dark twin.
 *
 * The seeded `e2e` player's singles opponents come from several specs' matches,
 * so nothing here assumes which one is the latest.
 */
const URL = '/pingpong/head-to-head/';

/** Player ids by name, from the page's own form. */
async function playerIds(page) {
  return page.locator('main select[name="player1"] option').evaluateAll((options) =>
    Object.fromEntries(options.filter((o) => o.value).map((o) => [o.textContent.trim(), o.value])));
}

async function openPair(page, one, two) {
  await page.goto(URL);
  const ids = await playerIds(page);
  await page.goto(`${URL}?player1=${ids[one]}&player2=${ids[two]}`);
}

function overflow(page) {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
}

module.exports = function headToHeadCases(test, scheme) {
  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  test('the theme under test reached the page', async ({ page }) => {
    await page.goto(URL);
    expect(await page.evaluate((s) => matchMedia(`(prefers-color-scheme: ${s})`).matches, scheme))
      .toBe(true);
  });

  test('from the menu to my rival without choosing anything', async ({ page }) => {
    await page.goto('/pingpong/');
    await page.getByRole('button', { name: 'Open menu' }).tap();
    await page.locator('#mobile-menu-panel').getByRole('link', { name: 'Head to head' }).tap();
    await page.waitForURL((url) => url.pathname === URL && url.search === '');

    const score = page.getByTestId('h2h-score');
    await expect(score).toContainText('E2E Player');
    await expect(score.getByRole('heading')).toHaveText(/lead|Dead level/);
    await expect(page.locator('main details[open]')).toHaveCount(0);
  });

  test('names, score and leader are on the first screen, clear of both bars', async ({ page }) => {
    await openPair(page, 'E2E Player', 'E2E Momentum');
    const box = await page.getByTestId('h2h-score').boundingBox();
    const header = await page.locator('header.vt-header').boundingBox();
    const tabs = await page.locator('nav.vt-tab-bar').boundingBox();
    // The page's own top spacing, not the few pixels the header leaves over.
    expect(box.y - (header.y + header.height)).toBeGreaterThanOrEqual(16);
    expect(box.y + box.height).toBeLessThanOrEqual(tabs.y);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });

  test('one tap switches to another opponent', async ({ page }) => {
    await page.goto(URL);
    const before = await page.getByTestId('h2h-score').innerText();
    await page.getByRole('link', { name: 'Change players' }).tap();
    const other = page.locator('#change-players a[href*="player2="]').first();
    await expect(other).toBeInViewport();
    expect((await other.boundingBox()).height).toBeGreaterThanOrEqual(44);
    const name = (await other.locator('span').nth(1).innerText()).trim();
    expect(before).not.toContain(name);

    await other.tap();
    await page.waitForURL(/player2=/);
    await expect(page.getByTestId('h2h-score')).toContainText(name);
  });

  test('the chart is drawn, and the targets are 44px', async ({ page }) => {
    await openPair(page, 'E2E Player', 'E2E Momentum');
    const canvas = page.locator('#pointDiffChart');
    await canvas.scrollIntoViewIfNeeded();
    await expect.poll(() => canvas.evaluate((c) => {
      const { data } = c.getContext('2d').getImageData(0, 0, c.width, c.height);
      for (let i = 3; i < data.length; i += 4) if (data[i]) return true;
      return false;
    })).toBe(true);

    for (const target of [
      page.getByRole('link', { name: 'Change players' }),
      page.locator('main [data-how-ratings-link]'),
      page.locator('main [data-match-row]').first(),
      page.getByText('Compare other players'),
    ]) {
      expect((await target.boundingBox()).height).toBeGreaterThanOrEqual(44);
    }
  });
};
