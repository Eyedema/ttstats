const { test, expect } = require('@playwright/test');
const playerPageCases = require('./player-page-cases');

test('the dark media query actually reached the page', async ({ page }) => {
  await page.goto('/pingpong/');
  expect(await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)).toBe(true);
});

playerPageCases(test);
