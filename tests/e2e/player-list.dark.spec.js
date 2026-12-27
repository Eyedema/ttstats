const { test, expect } = require('@playwright/test');
const playerListCases = require('./player-list-cases');

test('the dark media query actually reached the page', async ({ page }) => {
  await page.goto('/pingpong/players/');
  expect(await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)).toBe(true);
});

playerListCases(test);
