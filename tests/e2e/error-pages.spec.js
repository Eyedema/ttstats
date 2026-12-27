const { test, expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

/**
 * KAN-183: the expired-form page in a real browser. It is the one error page
 * this server can show (DEBUG=True keeps Django's own 404 and 500; those are
 * pinned by test_error_pages.py), and the four share one base.
 */
async function sendExpiredForm(page) {
  await page.goto('/pingpong/matches/add/');
  const answer = page.waitForResponse((r) => r.request().method() === 'POST');
  await page.evaluate(() => {
    const field = document.querySelector('main form [name=csrfmiddlewaretoken]');
    field.value = 'x'.repeat(64);
    field.form.submit();
  });
  const response = await answer;
  await expect(page.locator('[data-error-page]')).toBeVisible();
  return response;
}

test('an expired form: the message fits the phone and Reload is a GET', async ({ page }) => {
  await applyProdCSP(page);
  const response = await sendExpiredForm(page);
  expect(response.status()).toBe(403);
  await expect(page.locator('h1')).toHaveText('This page was open too long');
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)
  ).toBe(true);

  const reload = page.getByRole('link', { name: 'Reload the page' });
  expect((await reload.boundingBox()).height).toBeGreaterThanOrEqual(44);

  const methods = [];
  page.on('request', (r) => {
    if (r.isNavigationRequest()) methods.push(r.method());
  });
  await reload.tap();
  await expect(page.locator('main form [name=csrfmiddlewaretoken]').first()).toBeAttached();
  expect(methods).toEqual(['GET']);
  expect(new URL(page.url()).pathname).toBe('/pingpong/matches/add/');
});

test('without the stylesheet it is still readable and has its way out', async ({ page }) => {
  await page.route('**/*.css', (route) => route.abort());
  await sendExpiredForm(page);
  const colours = await page.evaluate(() => {
    const style = getComputedStyle(document.body);
    return [style.color, style.backgroundColor];
  });
  expect(new Set(colours).size).toBe(2);
  const reload = page.getByRole('link', { name: 'Reload the page' });
  expect((await reload.boundingBox()).height).toBeGreaterThanOrEqual(44);
});
