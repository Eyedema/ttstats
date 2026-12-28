const { test, expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');
const { overflow, URL, CALENDAR_AUTH } = require('./calendar-cases');

/** The month grid (KAN-177), at the width it first appears and a common one. */
for (const colorScheme of ['light', 'dark']) {
  for (const width of [1024, 1280]) {
    test.describe(`${colorScheme}, ${width}px`, () => {
      test.use({ storageState: CALENDAR_AUTH, colorScheme, viewport: { width, height: 800 } });

      test('a Monday-first grid with names cut inside the cell', async ({ page }) => {
        await applyProdCSP(page);
        await page.goto(URL);
        expect(await page.evaluate((s) => matchMedia(`(prefers-color-scheme: ${s})`).matches, colorScheme))
          .toBe(true);
        await page.getByRole('link', { name: /^Next month/ }).click();
        await page.waitForURL(/month=/);

        await expect(page.locator('[data-calendar="list"]')).toBeHidden();
        const grid = page.getByRole('table', { name: /^Matches in/ });
        await expect(grid).toBeVisible();
        await expect(grid.getByRole('columnheader').first()).toContainText('Monday');

        const cell = grid.locator('td').filter({ has: page.locator('details') });
        const names = cell.locator('a:visible span.truncate:first-child');
        await expect(names).toHaveCount(2);
        const limit = await cell.boundingBox();
        for (const name of await names.all()) {
          await expect(name).toHaveCSS('text-overflow', 'ellipsis');
          const box = await name.boundingBox();
          expect(box.x + box.width).toBeLessThanOrEqual(limit.x + limit.width);
        }
        expect(await names.first().evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);

        // The count opens the rest of the day.
        await cell.getByText('2 more').click();
        await expect(names).toHaveCount(4);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
      });
    });
  }
}
