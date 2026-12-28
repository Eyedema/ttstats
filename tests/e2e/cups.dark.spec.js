const { test, expect } = require('@playwright/test');
const cupsCases = require('./cups-cases');

test('the dark media query actually reached the page', async ({ page }) => {
  await page.goto('/pingpong/championships/');
  expect(await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)).toBe(true);
});

cupsCases(test);
