const path = require('path');
const { test, expect } = require('@playwright/test');

/**
 * The whole passkey round trip (KAN-184): add one, log out, log in with it.
 * Only Chromium has a virtual authenticator, hence the desktop project. The
 * page's own states are in account-pages-cases.js, in WebKit.
 */
test.use({ storageState: path.join(__dirname, '.auth', 'account.json') });

test('a passkey added on the settings page logs you in', async ({ page, context }) => {
  const client = await context.newCDPSession(page);
  await client.send('WebAuthn.enable');
  await client.send('WebAuthn.addVirtualAuthenticator', {
    options: {
      protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true,
      isUserVerified: true, automaticPresenceSimulation: true,
    },
  });

  await page.goto('/pingpong/passkeys/');
  const rows = page.locator('main li');
  const before = await rows.count();
  await page.getByRole('button', { name: 'Add a passkey' }).click();
  await expect(page.locator('#passkey-register-status-message')).toHaveText('Registration successful!');
  await page.reload();
  await expect(rows).toHaveCount(before + 1);

  await context.clearCookies();
  await page.goto('/accounts/login/?next=/pingpong/passkeys/');
  // Either the button or the browser's own autofill completes it here.
  await page.getByRole('button', { name: 'Log in with a passkey' }).click({ timeout: 5000 }).catch(() => {});
  await expect(page).toHaveURL(/\/pingpong\/passkeys\/$/);
  await expect(rows).toHaveCount(before + 1);
});
