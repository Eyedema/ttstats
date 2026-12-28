const { test, expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');
const { FINISH_AUTH, watchFinish, finishLog, matchUrl, expectStill } = require('./match-finish-helpers');

/** Reduce Motion: no movement and no counting, just the result. */
test.use({ storageState: FINISH_AUTH });
test.beforeEach(async ({ page }) => {
  await applyProdCSP(page);
  await page.emulateMedia({ reducedMotion: 'reduce' });
});

test('the page opens finished', async ({ page }) => {
  const url = await matchUrl(page, 'Thaddeus');
  await watchFinish(page);
  await page.goto(url);
  expect(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true);
  await expect(page.locator('[data-finish="win"]')).toBeVisible();
  await expectStill(page);
  expect((await finishLog(page)).counted).toHaveLength(1);
});
