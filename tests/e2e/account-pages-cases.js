const path = require('path');
const { test, expect } = require('@playwright/test');
const { applyProdCSP, releaseProdCSP, E2E_PASSWORD } = require('./helpers');
const { lowContrast } = require('./theme-readability-cases');

/**
 * Login, signup, passkeys, notifications and club settings (KAN-184), in one
 * theme: account-pages.spec.js is light, account-pages.dark.spec.js dark. The
 * real passkey ceremony needs a virtual authenticator, which only Chromium
 * has: account-pages.desktop.spec.js.
 *
 * `e2e-account` is these specs' own user; every run's seed restores it. Each
 * theme posts the login form twice, once wrong and once right.
 */
const ACCOUNT = path.join(__dirname, '.auth', 'account.json');
const SEASONS = path.join(__dirname, '.auth', 'seasons.json');
const NOBODY = { cookies: [], origins: [] };
const LOGIN = '/accounts/login/';
const SIGNUP = '/pingpong/signup/';
const PASSKEYS = '/pingpong/passkeys/';
const NOTIFICATIONS = '/pingpong/notifications/';
const CLUB = '/pingpong/club/settings/';
const RED = 'rgb(220, 38, 38)';

/** A browser with passkeys whose user always cancels the prompt. */
function cancelsPasskeys(page) {
  return page.addInitScript(() => {
    window.PublicKeyCredential = function PublicKeyCredential() {};
    window.PublicKeyCredential.isConditionalMediationAvailable = async () => false;
    const cancel = async () => { throw new DOMException('cancelled', 'NotAllowedError'); };
    Object.defineProperty(navigator, 'credentials', { value: { get: cancel, create: cancel } });
  });
}

function hasNoPasskeys(page) {
  return page.addInitScript(() => {
    Object.defineProperty(window, 'PublicKeyCredential', { value: undefined });
  });
}

/** Nothing scrolls sideways, text is readable, controls are big enough. */
async function expectSound(page, minimumTexts = 3) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
  // A button's colour eases in (.btn); mid-way it is neither of its colours.
  await page.evaluate(() => Promise.all(document.getAnimations().map((a) => a.finished.catch(() => {}))));
  // Errors and the required star wear the app-wide red, measured nowhere yet.
  const { checked, bad } = await lowContrast(page, 'main', 'script, style, template, .text-destructive');
  expect(checked).toBeGreaterThanOrEqual(minimumTexts);
  expect(bad).toEqual([]);
  const small = await page.locator(
    'main button:visible, main select:visible, main a:visible, main input:not([type=checkbox]):not([type=hidden]):visible',
  ).evaluateAll((nodes) => nodes
    .filter((n) => n.getBoundingClientRect().height < 43.5)
    .map((n) => n.textContent.trim() || n.name));
  expect(small).toEqual([]);
  const zooms = await page.locator('main :is(input, select, textarea):visible')
    .evaluateAll((nodes) => nodes.filter((n) => parseFloat(getComputedStyle(n).fontSize) < 16).length);
  expect(zooms).toBe(0);
}

async function expectInFirstScreen(page, locator) {
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  const box = await locator.boundingBox();
  expect(box.y + box.height).toBeLessThanOrEqual(page.viewportSize().height);
}

function submitAnyway(page) {
  return page.locator('main form').evaluateAll((forms) => forms.forEach((f) => { f.noValidate = true; }));
}

async function fillSignup(page, username, email) {
  await page.fill('#id_username', username);
  await page.fill('#id_email', email);
  await page.fill('#id_full_name', `Signed up ${username}`);
  await page.fill('#id_password1', 'Str0ngP@ssw0rd!');
  await page.fill('#id_password2', 'Str0ngP@ssw0rd!');
}

function accountPageCases(scheme) {
  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  test.describe('logged out', () => {
    test.use({ storageState: NOBODY });

    test('with passkeys, the passkey is the main button and the password the second', async ({ page }) => {
      await cancelsPasskeys(page);
      // Hold the passkey script back: the form must not move when it arrives.
      let release;
      const held = new Promise((resolve) => { release = resolve; });
      await page.route('**/otp_webauthn_auth*.js', async (route) => { await held; await route.fallback(); });
      await page.goto(LOGIN, { waitUntil: 'commit' });
      const submit = page.getByRole('button', { name: 'Log in', exact: true });
      const passkey = page.getByRole('button', { name: 'Log in with a passkey' });
      await expect(submit).toHaveCSS('background-color', RED);
      await expect(passkey).toHaveCount(0);
      // Not document.fonts.ready: that waits for the script held back here.
      await expect.poll(() => page.evaluate(() => ['400', '600', '800']
        .every((weight) => document.fonts.check(`${weight} 16px Archivo`)))).toBe(true);
      const before = (await submit.boundingBox()).y;
      release();

      await expect(passkey).toHaveCSS('background-color', RED);
      await expect(submit).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
      expect(Math.abs((await submit.boundingBox()).y - before)).toBeLessThanOrEqual(1);
      expect((await passkey.boundingBox()).y).toBeLessThan((await submit.boundingBox()).y);
      await expectInFirstScreen(page, passkey);
      await expectInFirstScreen(page, submit);
      await expectSound(page);
      expect(await page.evaluate((s) => matchMedia(`(prefers-color-scheme: ${s})`).matches, scheme))
        .toBe(true);

      // Cancelled: the reason shows, and the button is itself again.
      const status = page.locator('#passkey-verification-status-message');
      await expect(status).toBeHidden();
      await passkey.tap();
      await expect(status).toBeVisible();
      await expect(status).toHaveText('Verification canceled or not allowed.');
      await expect(passkey).toBeEnabled();
      await expect(page.locator('[data-passkey-ready] svg')).toBeVisible();
    });

    test('without passkeys, the password form is the page', async ({ page }) => {
      await hasNoPasskeys(page);
      await page.goto(LOGIN);
      await expect(page.locator('#passkey-verification-placeholder')).toHaveCount(0);
      await expect(page.locator('#passkey-verification-button')).toHaveCount(0);
      await expect(page.getByText('Or use your password')).toHaveCount(0);
      const submit = page.getByRole('button', { name: 'Log in', exact: true });
      await expect(submit).toHaveCSS('background-color', RED);
      await expectInFirstScreen(page, submit);
      await expectSound(page);
    });

    test('if the passkey script never loads, no dead button is left', async ({ page }) => {
      await cancelsPasskeys(page);
      await page.route('**/otp_webauthn_auth*.js', (route) => route.abort());
      await page.goto(LOGIN);
      await expect(page.locator('#passkey-verification-button')).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'Log in', exact: true }))
        .toHaveCSS('background-color', RED);
    });

    test('a wrong password says so, and the right one logs in', async ({ page }) => {
      await hasNoPasskeys(page);
      await page.goto(LOGIN);
      await page.fill('#id_username', 'e2e-account');
      await page.fill('#id_password', 'wrong');
      await page.getByRole('button', { name: 'Log in', exact: true }).tap();
      await expect(page.locator('main [role=alert]')).toHaveText(/Wrong username or password/);
      await expect(page.locator('#id_username')).toHaveValue('e2e-account');
      await expectInFirstScreen(page, page.getByRole('button', { name: 'Log in', exact: true }));
      await expectSound(page);

      await releaseProdCSP(page);
      await page.fill('#id_password', E2E_PASSWORD);
      await page.getByRole('button', { name: 'Log in', exact: true }).tap();
      await expect(page).toHaveURL(/\/pingpong\/$/);
    });

    test('signing up: errors at their field, then the email page', async ({ page }) => {
      await page.goto(SIGNUP);
      await expectSound(page, 10);
      await submitAnyway(page);
      await fillSignup(page, 'e2e', 'not-an-email');
      await page.fill('#id_password2', 'something else');
      await page.getByRole('button', { name: 'Create account' }).tap();
      for (const field of ['username', 'email', 'password2']) {
        const wrapper = page.locator('.field-error').filter({ has: page.locator(`#id_${field}`) });
        await expect(wrapper.locator('p.text-destructive')).toBeVisible();
      }
      await expect(page.locator('.field-error')).toHaveCount(3);
      await expectSound(page, 10);

      const username = `signup-${scheme}-${Date.now()}`;
      // Longer than the screen, with nowhere to break: it used to widen the page.
      const email = `bartholomew.featherstonehaugh-winterbottom+${username}@example.test`;
      await fillSignup(page, username, email);
      await page.getByRole('button', { name: 'Create account' }).tap();
      await expect(page.getByRole('heading', { name: 'Check your email' })).toBeVisible();
      await expect(page.getByText(email)).toBeVisible();
      await expectSound(page);
    });
  });

  test.describe('logged in', () => {
    test.use({ storageState: ACCOUNT });

    test('passkeys: a cancelled one says so, and one can be deleted', async ({ page }) => {
      await cancelsPasskeys(page);
      await page.goto(PASSKEYS);
      const add = page.getByRole('button', { name: 'Add a passkey' });
      await expect(add).toHaveCSS('background-color', RED);
      await expectInFirstScreen(page, add);
      await expectSound(page, 8);

      const status = page.locator('#passkey-register-status-message');
      await expect(page.getByText('Adding a passkey needs JavaScript.')).toBeHidden();
      await expect(status).toBeHidden();
      await add.tap();
      await expect(status).toBeVisible();
      await expect(status).toHaveText('Registration aborted or not allowed.');
      await expect(add).toBeEnabled();

      await releaseProdCSP(page);
      page.on('dialog', (dialog) => dialog.accept());
      const row = page.locator('main li').filter({ hasText: `iPhone ${scheme}` });
      await row.getByRole('button', { name: `Delete iPhone ${scheme}` })
        .evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await row.getByRole('button').tap();
      await expect(page.locator('[data-flash]')).toContainText(`iPhone ${scheme}`);
      await expect(row).toHaveCount(0);
    });

    test('passkeys: a browser without them gets a reason, not a button', async ({ page }) => {
      await hasNoPasskeys(page);
      await page.goto(PASSKEYS);
      await expect(page.locator('[data-passkey-unavailable]')).toBeVisible();
      await expect(page.locator('#passkey-register-button')).toHaveCount(0);
      await expectSound(page, 6);
    });

    test('notifications: a switched-off kind stays off', async ({ page }) => {
      await page.goto(NOTIFICATIONS);
      await expect(page.locator('[data-push-state]:not(.hidden)')).toHaveCount(1);
      await expectSound(page, 8);
      const box = page.locator('main input[type=checkbox]').first();
      const was = await box.isChecked();
      await releaseProdCSP(page);
      await box.setChecked(!was);
      await page.getByRole('button', { name: 'Save preferences' }).tap();
      await expect(page.locator('[data-flash]')).toContainText('saved');
      await expect(box).toBeChecked({ checked: !was });
    });

    test('club settings: details, roles and invites', async ({ page }) => {
      await page.goto(CLUB);
      await expectSound(page, 15);
      await releaseProdCSP(page);

      await submitAnyway(page);
      await page.fill('#id_name', '');
      await page.getByRole('button', { name: 'Save' }).tap();
      await expect(page.locator('.field-error').filter({ has: page.locator('#id_name') }))
        .toContainText('This field is required.');

      await page.fill('#id_name', 'E2E Account Club');
      await page.fill('#id_description', `Seen in ${scheme}`);
      await page.getByRole('button', { name: 'Save' }).tap();
      await expect(page.locator('[data-flash]')).toContainText('Club settings saved');
      await expect(page.locator('#id_description')).toHaveValue(`Seen in ${scheme}`);

      const member = page.locator('main li').filter({ hasText: 'bartholomew.featherstonehaugh' });
      const role = member.getByLabel(/^Role of bartholomew/);
      const next = (await role.inputValue()) === 'member' ? 'admin' : 'member';
      await role.selectOption(next);
      await member.getByRole('button', { name: 'Set' }).evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await member.getByRole('button', { name: 'Set' }).tap();
      await expect(page.locator('[data-flash]')).toContainText(`is now a club ${next}`);
      await expect(role).toHaveValue(next);
    });

    test('a new player signs up from an invite and joins the club', async ({ page, browser }) => {
      await releaseProdCSP(page);
      await page.goto(CLUB);
      await page.getByRole('button', { name: 'Create invite link' }).click();
      const link = page.locator('text=/\\/pingpong\\/join\\/[0-9a-f]{32}\\//');
      await expect(link).toBeVisible();
      await expectSound(page, 15);

      const context = await browser.newContext({ storageState: NOBODY, serviceWorkers: 'block' });
      const phone = await context.newPage();
      await phone.goto(new URL((await link.innerText()).trim()).pathname);
      await expect(phone).toHaveURL(/\/signup\/$/);
      const username = `invited-${scheme}-${Date.now()}`;
      await fillSignup(phone, username, `${username}@example.test`);
      await phone.getByRole('button', { name: 'Create account' }).click();
      await expect(phone.getByRole('heading', { name: 'Check your email' })).toBeVisible();
      await context.close();

      await page.reload();
      await expect(page.locator('main li').filter({ hasText: username })).toHaveCount(1);
    });

    for (const [name, url, heading] of [
      ['club invite', '/pingpong/join/00000000000000000000000000000000/', "This invite doesn't work"],
      ['join link', '/pingpong/live/join/00000000000000000000000000000000/', "This link doesn't work"],
    ]) {
      test(`a dead ${name} has a reason and a way out`, async ({ page }) => {
        await page.goto(url);
        await expect(page.getByRole('heading', { name: heading })).toBeVisible();
        await expect(page.getByRole('link', { name: 'Go to Today' }).last()).toBeVisible();
        await expectSound(page);
      });
    }
  });

  test.describe('past seasons', () => {
    test.use({ storageState: SEASONS });

    test('the list and a final table fit the phone', async ({ page }) => {
      await page.goto('/pingpong/seasons/');
      await expectSound(page);
      const href = await page.locator('main li a').first().getAttribute('href');
      await page.goto(href);
      await expect(page.getByTestId('standing-row').first()).toBeVisible();
      await expectSound(page);
    });
  });
}

module.exports = { accountPageCases };
