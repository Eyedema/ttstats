const { test, expect } = require('@playwright/test');

/** Changing players is a link or a plain GET form: neither needs JavaScript. */
test('the compare form opens and submits without JavaScript', async ({ page }) => {
  await page.goto('/pingpong/head-to-head/');
  await expect(page.getByTestId('h2h-score')).toContainText('E2E Player');

  const form = page.locator('main form[method="get"]');
  await expect(form.getByRole('button', { name: 'Compare' })).toBeHidden();
  await page.getByText('Compare other players').tap();
  await form.getByLabel('First player').selectOption({ label: 'E2E Momentum' });
  await form.getByLabel('Second player').selectOption({ label: 'E2E Player' });
  await form.getByRole('button', { name: 'Compare' }).tap();

  await page.waitForURL(/player1=\d+&player2=\d+/);
  const names = page.getByTestId('h2h-score').locator('a[href*="/players/"]');
  await expect(names).toHaveText(['E2E Momentum', 'E2E Player']);
});

test('another opponent is one tap away without JavaScript', async ({ page }) => {
  await page.goto('/pingpong/head-to-head/');
  const other = page.locator('#change-players a[href*="player2="]').first();
  const href = await other.getAttribute('href');
  await other.tap();
  await page.waitForURL((url) => url.pathname + url.search === href);
  await expect(page.getByTestId('h2h-score')).toBeVisible();
});
