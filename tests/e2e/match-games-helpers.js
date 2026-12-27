/** The between-games recorder's controls, shared by its specs. If the markup
 *  changes, change these (and only these). */
const { expect } = require('@playwright/test');

const ME = 'E2E Player';
const THEM = 'E2E Chaos';
const SYNC = '**/matches/*/games/sync/';

const root = (page) => page.locator('#match-games');
const heading = (page) => page.locator('[data-mg-heading]');
const status = (page) => page.locator('[data-mg-status]');
const winner = (page, name) => root(page).locator('[data-mg-winner]', { hasText: name });
const rows = (page) => page.locator('[data-mg-game]');
const undo = (page) => page.getByRole('button', { name: 'Undo last game' });
const key = (page, result) => root(page).getByRole('button', { name: result, exact: true });

/** Two taps: who won, then the result ("11 – 7", winner's points first). */
async function record(page, name, result) {
  await winner(page, name).tap();
  await key(page, result).tap();
}

/** A deliberate "Finish match": the page ignores a press within 700 ms of the
 *  button appearing, as the tail of a double tap on the deciding score. */
async function finish(page) {
  const button = page.getByRole('button', { name: 'Finish match' });
  await expect(button).toBeVisible();
  await page.waitForTimeout(800);
  await button.tap();
}

async function expectTally(page, one, two) {
  await expect(page.locator('[data-mg-tally="1"]')).toHaveText(String(one));
  await expect(page.locator('[data-mg-tally="2"]')).toHaveText(String(two));
}

module.exports = { ME, THEM, SYNC, root, heading, status, winner, rows, undo, key, record, finish, expectTally };
