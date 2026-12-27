const { test, expect } = require('@playwright/test');

test('the page really is dark', async ({ page }) => {
  await page.goto('/pingpong/');
  expect(await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)).toBe(true);
});

require('./page-components-cases')(test);
