const path = require('path');
const { test, expect } = require('@playwright/test');
const { E2E_PASSWORD } = require('./helpers');

/** The account pages with JavaScript off (KAN-184): all but the passkeys work. */
const ACCOUNT = path.join(__dirname, '.auth', 'account.json');

test.describe('logged out', () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test('login offers only the password, as the main button, and works', async ({ page }) => {
    await page.goto('/accounts/login/');
    await expect(page.locator('#passkey-verification-button')).toHaveCount(0);
    const submit = page.getByRole('button', { name: 'Log in' });
    await expect(submit).toHaveCount(1);
    await expect(submit).toHaveCSS('background-color', 'rgb(220, 38, 38)');
    const box = await submit.boundingBox();
    expect(box.y + box.height).toBeLessThanOrEqual(page.viewportSize().height);

    await page.fill('#id_username', 'e2e-account');
    await page.fill('#id_password', E2E_PASSWORD);
    await submit.click();
    await expect(page).toHaveURL(/\/pingpong\/$/);
  });

  test('signup answers with the error at its field, then works', async ({ page }) => {
    const username = `signup-nojs-${Date.now()}`;
    const fill = async (name) => {
      // Opened afresh each time: without scripts, Playwright's WebKit lets no
      // tap through on a page that arrived by a view transition.
      await page.goto('/pingpong/signup/');
      await page.fill('#id_username', name);
      await page.fill('#id_email', `${username}@example.test`);
      await page.fill('#id_full_name', 'Signed up without scripts');
      await page.fill('#id_password1', 'Str0ngP@ssw0rd!');
      await page.fill('#id_password2', 'Str0ngP@ssw0rd!');
      await page.getByRole('button', { name: 'Create account' }).click();
    };
    await fill('e2e'); // taken
    await expect(page.locator('.field-error').filter({ has: page.locator('#id_username') }))
      .toContainText('already exists');
    await fill(username);
    await expect(page.getByRole('heading', { name: 'Check your email' })).toBeVisible();
  });
});

test.describe('logged in', () => {
  test.use({ storageState: ACCOUNT });

  test('passkeys: adding says why it cannot, deleting works', async ({ page }) => {
    await page.goto('/pingpong/passkeys/');
    await expect(page.getByText('Adding a passkey needs JavaScript.')).toBeVisible();
    await expect(page.locator('#passkey-register-button')).toHaveCount(0);
    await page.getByRole('button', { name: 'Delete iPhone nojs' }).click();
    await expect(page.locator('[data-flash]')).toContainText('iPhone nojs');
    await expect(page.getByRole('button', { name: 'Delete iPhone nojs' })).toHaveCount(0);
  });

  test('notification preferences and club settings save', async ({ page }) => {
    await page.goto('/pingpong/notifications/');
    await expect(page.getByText('Turning notifications on needs JavaScript.')).toBeVisible();
    await page.getByRole('button', { name: 'Save preferences' }).click();
    await expect(page.locator('[data-flash]')).toContainText('saved');

    await page.goto('/pingpong/club/settings/');
    await page.fill('#id_description', 'Saved without scripts');
    await page.getByRole('button', { name: 'Save' }).click();
    await expect(page.locator('#id_description')).toHaveValue('Saved without scripts');
  });
});
