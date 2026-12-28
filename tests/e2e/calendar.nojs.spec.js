const { test, expect } = require('@playwright/test');
const { URL, CALENDAR_AUTH } = require('./calendar-cases');

test.use({ storageState: CALENDAR_AUTH });

/** One layout and working month links, with CSS and plain links alone. */
test('the list and the month links work without JavaScript', async ({ page }) => {
  // Without JavaScript, Playwright's WebKit never retries a tap that lands
  // during the page transition (any two pages of the app, not only this one).
  // Reduce Motion turns the transition off.
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto(URL);
  await expect(page.locator('[data-upcoming-match]').first()).toBeVisible();
  await expect(page.locator('[data-calendar="grid"]')).toBeHidden();

  await page.getByRole('link', { name: /^Next month/ }).tap();
  await page.waitForURL(/month=\d+&year=\d+/);
  const rows = page.locator('[data-calendar="list"] a');
  await expect(rows).toHaveCount(4);
  await rows.first().tap();
  await page.waitForURL(/\/scheduled-matches\/\d+\/$/);
});
