const { expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

/**
 * The shared page parts (KAN-173) on the pages that use them, in one theme.
 * Light runs from page-components.spec.js, dark from its .dark twin.
 */
module.exports = function pageComponentCases(test) {
  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  test('Today: match rows and the section link are 44px targets on an unmoved layout', async ({ page }) => {
    await page.goto('/pingpong/');
    const rows = page.locator('main [data-match-row]');
    expect(await rows.count()).toBeGreaterThan(0);

    const boxes = await rows.evaluateAll((nodes) => nodes.map((n) => {
      const r = n.getBoundingClientRect();
      return { top: r.top, height: r.height, width: r.width, parent: n.parentElement.clientWidth };
    }));
    for (const box of boxes) {
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.width).toBe(box.parent); // the whole row is the link
    }
    // The extra height overlaps the next row instead of pushing it down.
    for (let i = 1; i < boxes.length; i += 1) {
      expect(boxes[i].top - boxes[i - 1].top).toBeLessThan(44);
    }

    const link = await page.locator('main').getByRole('link', { name: 'All matches' }).boundingBox();
    expect(link.height).toBeGreaterThanOrEqual(44);
    expect(link.width).toBeGreaterThanOrEqual(44);

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test('Today: a match row says the result in words and opens the match', async ({ page }) => {
    await page.goto('/pingpong/');
    const row = page.locator('main [data-match-row]').filter({ hasText: ', won by ' }).first();
    await row.scrollIntoViewIfNeeded();
    await row.evaluate((n) => n.scrollIntoView({ block: 'center' }));
    const href = await row.getAttribute('href');
    await row.tap();
    await expect(page).toHaveURL(new RegExp(`${href}$`));
  });

  test('match detail: the section heading is a label over a drawn 2px rule', async ({ page }) => {
    await page.goto('/pingpong/');
    const row = page.locator('main [data-match-row]').filter({ hasText: 'E2E Momentum' }).first();
    await page.goto(await row.getAttribute('href'));

    const heading = page.getByRole('heading', { level: 2, name: 'Momentum' });
    await expect(heading).toBeVisible();
    const rule = page.locator('section', { has: heading }).locator('.rule');
    const { height, painted } = await rule.evaluate((n) => ({
      height: n.getBoundingClientRect().height,
      painted: getComputedStyle(n).backgroundColor !== 'rgba(0, 0, 0, 0)',
    }));
    expect(height).toBe(2);
    expect(painted).toBe(true);
  });
};
