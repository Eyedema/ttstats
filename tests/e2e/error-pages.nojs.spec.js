const { test, expect } = require('@playwright/test');

/**
 * KAN-183: the expired-form page's way out with no JavaScript. The stale token
 * is a cleared cookie jar, since no script can edit the form here.
 */
test('no JS: Reload the page is a plain link that re-opens the form', async ({ page, context }) => {
  await context.clearCookies();
  await page.goto('/accounts/login/');
  await page.fill('input[name="username"]', 'nobody');
  await page.fill('input[name="password"]', 'nothing');
  await context.clearCookies();
  const answer = page.waitForResponse((r) => r.request().method() === 'POST');
  await page.click('button[type="submit"]');
  expect((await answer).status()).toBe(403);
  await expect(page.locator('h1')).toHaveText('This page was open too long');

  // The page transition covers the page for its 180 ms, and with scripting off
  // WebKit's tap() hangs on it. No `trial` click either: suppressing the real
  // one needs a script, so here it navigates.
  const sent = page.waitForRequest((r) => r.isNavigationRequest());
  await page.waitForTimeout(400);
  await page.getByRole('link', { name: 'Reload the page' }).tap();
  expect((await sent).method()).toBe('GET');
  await expect(page.locator('input[name="username"]')).toBeVisible();
  await expect(page.locator('input[name="username"]')).toHaveValue('');
});
