const { expect } = require('@playwright/test');
const { applyProdCSP, findPlayerRow } = require('./helpers');

/**
 * Everyone (KAN-175) on a phone, in one theme or without JavaScript. Light
 * runs from player-list.spec.js, the others from its twins.
 */
const LONG_NAME = 'Maximiliana Wolfeschlegelsteinhausenbergerdorff-Featherstonehaugh';

module.exports = function playerListCases(test, { js = true } = {}) {
  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
    await page.goto('/pingpong/players/');
  });

  const rows = (page) => page.locator('[data-player-row]');

  test('seven people fit on the first screen', async ({ page }) => {
    // Playwright's iPhone 13 viewport is Safari's, bars showing: 390 x 664.
    expect(page.viewportSize()).toEqual({ width: 390, height: 664 });
    const header = await page.locator('header.vt-header, .vt-header').first().boundingBox();
    const bar = await page.locator('.vt-tab-bar').first().boundingBox();
    expect(await rows(page).count()).toBeGreaterThanOrEqual(7);
    const seventh = await rows(page).nth(6).boundingBox();
    const first = await rows(page).first().boundingBox();
    expect(first.y).toBeGreaterThanOrEqual(header.y + header.height);
    expect(seventh.y + seventh.height).toBeLessThanOrEqual(bar.y);
  });

  test('every row is a full-width target of at least 44px', async ({ page }) => {
    const width = (await page.locator('main ul').boundingBox()).width;
    for (const row of await rows(page).all()) {
      const box = await row.boundingBox();
      expect(box.height).toBeGreaterThanOrEqual(44);
      // A marker or a nickname must not make a row taller: seven have to fit.
      expect(box.height).toBeLessThanOrEqual(58);
      expect(box.width).toBeCloseTo(width, 0);
    }
  });

  test('tapping a row opens that profile', async ({ page }) => {
    const row = await findPlayerRow(page, 'E2E Momentum');
    await row.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    // The rating end of the row, not the name: the whole row is the link.
    const box = await row.boundingBox();
    await row.tap({ position: { x: box.width - 8, y: box.height / 2 } });
    await page.waitForURL(/\/players\/\d+\/$/);
    await expect(page.getByRole('heading', { level: 1, name: 'E2E Momentum' })).toBeVisible();
  });

  test('a row reads as a sentence: name, you, rating', async ({ page }) => {
    const main = page.locator('main');
    await findPlayerRow(page, 'E2E Player');
    await expect(main.getByRole('link', {
      name: /^E2E Player You Provisional \d+ give or take \d+$/,
    })).toBeVisible();
    // Whoever is still unrated: other specs play matches for the seeded players.
    await findPlayerRow(page, 'Unrated');
    await expect(main.getByRole('link', { name: /^E2E .+ Unrated$|^\D+ Unrated$/ }).first()).toBeVisible();
  });

  test('a tile has the colour that player has on the Table', async ({ page }) => {
    const hues = {};
    for (const name of ['E2E Player', 'E2E Opponent']) {
      hues[name] = await (await findPlayerRow(page, name)).locator('.hue-fill')
        .evaluate((el) => getComputedStyle(el).backgroundColor);
    }
    expect(hues['E2E Player']).not.toBe(hues['E2E Opponent']);
    await page.goto('/pingpong/leaderboard/');
    for (const [name, colour] of Object.entries(hues)) {
      await expect(page.locator('[data-rated-row]').filter({ hasText: name }).locator('.hue-bar'))
        .toHaveCSS('background-color', colour);
    }
  });

  if (js) {
    test('a very long name is cut, and pushes nothing off the screen', async ({ page }) => {
      const mine = await findPlayerRow(page, 'E2E Player');
      await mine.evaluate((row, name) => {
        const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
          if (walker.currentNode.textContent === 'E2E Player') walker.currentNode.textContent = name;
        }
      }, LONG_NAME);
      const row = rows(page).filter({ hasText: LONG_NAME });
      await expect(row).toHaveCount(1);
      for (const part of ['[data-you]', '[data-rating-value]']) {
        const box = await row.locator(part).boundingBox();
        expect(box.x + box.width).toBeLessThanOrEqual(390 - 16 + 1);
      }
      expect((await row.boundingBox()).height).toBeLessThanOrEqual(58);
      expect(await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      )).toBeLessThanOrEqual(0);
    });
  }
};
