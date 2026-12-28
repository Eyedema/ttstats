const { test: setup } = require('@playwright/test');
const path = require('path');

const AUTH_FILE = path.join(__dirname, '.auth', 'user.json');
// The seasons user (KAN-48/50) has season results. Seasons and Glicko-2 are on
// for everyone since KAN-73. Three logins per run, still well inside the
// limit -- and the dev server's LocMemCache restarts with every run.
const SEASONS_AUTH_FILE = path.join(__dirname, '.auth', 'seasons.json');

// The Glicko-2 user (KAN-71/72): rated, with a result awaiting their confirmation.
const GLICKO_AUTH_FILE = path.join(__dirname, '.auth', 'glicko.json');

// The second phone of the two-phone specs (KAN-155): E2E Partner, the guest.
const PARTNER_AUTH_FILE = path.join(__dirname, '.auth', 'partner.json');

// The calendar user (KAN-177): scheduled matches with long names and doubles.
const CALENDAR_AUTH_FILE = path.join(__dirname, '.auth', 'calendar.json');

// Three pages of old matches in every state (KAN-179).
const HISTORY_AUTH_FILE = path.join(__dirname, '.auth', 'history.json');

// The cups player (KAN-180): championships in a club of their own.
const CUPS_AUTH_FILE = path.join(__dirname, '.auth', 'cups.json');

// Has just won a match (KAN-182), and a staff member who was not in it.
const FINISH_AUTH_FILE = path.join(__dirname, '.auth', 'finish.json');
const UMPIRE_AUTH_FILE = path.join(__dirname, '.auth', 'umpire.json');

// Passkeys, devices and a club to manage (KAN-184).
const ACCOUNT_AUTH_FILE = path.join(__dirname, '.auth', 'account.json');

async function authenticate(page, username, file) {
  await page.goto('/accounts/login/');
  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', 'e2e-local-only');
  await Promise.all([
    page.waitForURL(/\/pingpong\//),
    page.click('button[type="submit"]'),
  ]);
  await page.context().storageState({ path: file });
}

/**
 * Log in exactly once per run and save the session for every other spec.
 *
 * Not just a speed optimisation: the login view is rate limited to 5 POSTs per
 * IP per 15 minutes, so a suite that logs in per test starts failing at the
 * sixth test with a timeout that looks nothing like its real cause.
 */
setup('authenticate', async ({ page }) => {
  await authenticate(page, 'e2e', AUTH_FILE);
});

setup('authenticate the seasons user', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await authenticate(page, 'e2e-seasons', SEASONS_AUTH_FILE);
  await context.close();
});

setup('authenticate the glicko user', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await authenticate(page, 'e2e-glicko', GLICKO_AUTH_FILE);
  await context.close();
});

setup('authenticate the partner (second phone)', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await authenticate(page, 'e2e-partner', PARTNER_AUTH_FILE);
  await context.close();
});

setup('authenticate the calendar user', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await authenticate(page, 'e2e-calendar', CALENDAR_AUTH_FILE);
  await context.close();
});

setup('authenticate the history user', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await authenticate(page, 'e2e-history', HISTORY_AUTH_FILE);
  await context.close();
});

setup('authenticate the cups player', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await authenticate(page, 'e2e-cups', CUPS_AUTH_FILE);
  await context.close();
});

setup('authenticate the finisher and the umpire', async ({ browser }) => {
  for (const [username, file] of [['e2e-finish', FINISH_AUTH_FILE], ['e2e-umpire', UMPIRE_AUTH_FILE]]) {
    const context = await browser.newContext();
    const page = await context.newPage();
    await authenticate(page, username, file);
    await context.close();
  }
});

setup('authenticate the account pages user', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await authenticate(page, 'e2e-account', ACCOUNT_AUTH_FILE);
  await context.close();
});

module.exports = {
  AUTH_FILE, SEASONS_AUTH_FILE, GLICKO_AUTH_FILE, PARTNER_AUTH_FILE, CALENDAR_AUTH_FILE,
  HISTORY_AUTH_FILE, CUPS_AUTH_FILE, FINISH_AUTH_FILE, UMPIRE_AUTH_FILE,
  ACCOUNT_AUTH_FILE,
};
