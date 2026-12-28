const { test, expect } = require('@playwright/test');
const { FINISH_AUTH, matchUrl } = require('./match-finish-helpers');

/** Nothing about the finish may need a script to be readable. */
test.use({ storageState: FINISH_AUTH });

test('the whole result is there without JavaScript', async ({ page }) => {
  await page.goto(await matchUrl(page, 'Thaddeus'));
  await expect(page.locator('.is-finishing')).toHaveCount(0);
  await expect(page.locator('[data-fx="score"]')).toHaveText(/2\s*–\s*0/);
  const rating = page.locator('[data-viewer-rating]');
  await expect(rating).toBeVisible();
  const count = rating.locator('[data-rating-count]');
  expect(Number(await count.textContent())).toBeGreaterThan(Number(await count.getAttribute('data-from')));
  await expect(page.getByText('WINNER')).toBeVisible();
  for (const el of await page.locator('[data-fx], [data-rating-delta]').all()) {
    await expect(el).toHaveCSS('opacity', '1');
  }
  await expect(page.getByRole('button', { name: 'Rematch' })).toBeVisible();
});
