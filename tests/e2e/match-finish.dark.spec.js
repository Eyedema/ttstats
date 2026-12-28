const { test, expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

test.beforeEach(async ({ page }) => applyProdCSP(page));

test('the page really is dark', async ({ page }) => {
  await page.goto('/pingpong/');
  expect(await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)).toBe(true);
});

require('./match-finish-cases')(test);
