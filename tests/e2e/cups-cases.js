const path = require('path');
const { expect } = require('@playwright/test');
const { applyProdCSP, releaseProdCSP } = require('./helpers');
const { lowContrast } = require('./theme-readability-cases');

/**
 * The Cups list and a championship's page (KAN-180) on a phone, in one theme
 * or without JavaScript. Light runs from cups.spec.js.
 *
 * E2E Cup Player is in the running cup (12 entrants, 2 of 22 rounds played)
 * and won the finished one; the two open cups are entered and left here, and
 * each test leaves them as it found them.
 */
const LIST = '/pingpong/championships/';

module.exports = function cupsCases(test, { js = true } = {}) {
  test.use({
    storageState: path.join(__dirname, '.auth', 'cups.json'),
    viewport: { width: 390, height: 844 },
  });

  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  async function openCup(page, name) {
    await page.goto(LIST);
    await page.goto(await page.locator('[data-cup]', { hasText: name }).getAttribute('href'));
    await expect(page.getByRole('heading', { level: 1, name })).toBeVisible();
  }

  /** Without script, the form POST's view transition can still cover the page
   *  in WebKit and swallow the tap (as in shared-scoring.nojs.spec.js). */
  async function freshLoad(page) {
    if (!js) await page.goto(page.url());
  }

  /** The page carries the policy by now; what follows posts and redirects,
   *  which the CSP route cannot carry (releaseProdCSP). Starts as "not in",
   *  whatever an earlier failure left behind. */
  async function openToRegister(page, name) {
    await openCup(page, name);
    await releaseProdCSP(page);
    const leave = page.getByRole('button', { name: 'Leave' });
    if (await leave.count()) await leave.tap();
    await expect(page.getByRole('button', { name: 'Register' })).toBeVisible();
    await freshLoad(page);
  }

  async function expectNoSidewaysScroll(page) {
    // The body too: an ancestor that clips would hide it from the root.
    const spill = await page.evaluate(() => {
      const root = document.documentElement;
      const box = document.querySelector('[data-matrix]');
      const past = [...document.querySelectorAll('main *')].filter((el) => (
        !(box && box.contains(el)) && !el.closest('.sr-only, .truncate > *')
        && el.getClientRects().length && el.getBoundingClientRect().right > root.clientWidth + 0.5
      ));
      return [root.scrollWidth - root.clientWidth, past.map((el) => el.outerHTML.slice(0, 80))];
    });
    expect(spill).toEqual([0, []]);
  }

  async function expectBigTargets(page) {
    const small = await page
      .locator('main a:visible, main button:visible, main summary:visible, main select:visible')
      .evaluateAll((nodes) => nodes
        .map((n) => {
          // A stretched link's target is the positioned cell around it.
          const stretched = getComputedStyle(n, '::after').position === 'absolute';
          const box = (stretched ? n.offsetParent : n).getBoundingClientRect();
          return [n.textContent.trim().slice(0, 30), Math.round(box.width), Math.round(box.height)];
        })
        .filter(([, width, height]) => width < 44 || height < 44));
    expect(small).toEqual([]);
  }

  async function expectReadable(page) {
    // Not measured: the app's red (3.8:1 everywhere), the initial on a player
    // tile (decoration, the name is beside it) and what only a reader hears.
    const { checked, bad } = await lowContrast(
      page, 'main', 'script, style, .btn-paddle, .text-paddle, .text-destructive, .hue-fill, .sr-only',
    );
    expect(checked).toBeGreaterThan(8);
    expect(bad).toEqual([]);
  }

  test('the list: yours first, in words, nothing past the edge', async ({ page }) => {
    await page.goto(LIST);
    const cups = page.locator('[data-cup]');
    await expect(cups).toHaveCount(4);
    await expect(cups.first()).toContainText('E2E Running Cup');
    await expect(cups.first()).toContainText(/You’re \d+(st|nd|rd|th) of 12/);
    await expect(cups.first()).toContainText(/Next vs /);
    await expect(cups.last()).toContainText('Won by E2E Cup Player');
    await expectNoSidewaysScroll(page);
    await expectBigTargets(page);
    await expectReadable(page);
  });

  test('a running cup with twelve long names fits a phone', async ({ page }) => {
    await openCup(page, 'E2E Running Cup');
    await expect(page.locator('[data-next-match]').getByRole('link', { name: 'Record the result' })).toBeVisible();
    await expect(page.getByText('12 of 132 played')).toBeVisible();

    const standings = page.locator('[data-standings]');
    await expect(standings.locator('[data-standing-row]')).toHaveCount(12);
    await expect(standings.getByRole('columnheader', { name: 'Points' })).toBeVisible();
    await expect(standings.getByText('Games', { exact: true })).toBeHidden(); // wide screens only

    await expectNoSidewaysScroll(page);
    await expectBigTargets(page);
    await expectReadable(page);
  });

  test('the matrix scrolls inside its own box and says so', async ({ page }) => {
    await openCup(page, 'E2E Running Cup');
    await expect(page.locator('[data-matrix-hint]')).toBeVisible();
    const box = page.locator('[data-matrix]');
    const { inner, outer } = await box.evaluate((el) => ({ inner: el.scrollWidth, outer: el.clientWidth }));
    expect(inner).toBeGreaterThan(outer);
    const name = box.locator('tbody th').first();
    const before = (await name.boundingBox()).x;
    await box.evaluate((el) => { el.scrollLeft = 300; });
    expect(await box.evaluate((el) => el.scrollLeft)).toBe(300);
    expect((await name.boundingBox()).x).toBeCloseTo(before, 0); // the names stay
    await expectNoSidewaysScroll(page);
  });

  test('only the current round is open; the others open on a tap', async ({ page }) => {
    await openCup(page, 'E2E Running Cup');
    await expect(page.locator('details[data-round]')).toHaveCount(22);
    await expect(page.locator('details[data-round][open]')).toHaveCount(1);
    const first = page.locator('details[data-round="1"]');
    await expect(first.locator('[data-match-row]').first()).toBeHidden();
    const summary = first.locator('summary');
    await summary.evaluate((n) => n.scrollIntoView({ block: 'center' }));
    await summary.tap();
    await expect(first.locator('[data-match-row]')).toHaveCount(6);
    await expect(first.locator('[data-match-row]').first()).toBeVisible();
    await expectNoSidewaysScroll(page);
  });

  test('a finished cup leads with its winner', async ({ page }) => {
    await openCup(page, 'E2E Finished Cup');
    await expect(page.locator('[data-winner]')).toContainText('E2E Cup Player');
    await expect(page.locator('[data-next-match]')).toHaveCount(0);
    await expectNoSidewaysScroll(page);
    await expectReadable(page);
  });

  test('registering and leaving work twice in a row', async ({ page }) => {
    await openToRegister(page, 'E2E Open Cup');
    const entries = page.locator('[data-entry]');
    const enter = page.getByRole('button', { name: 'Register' });
    const leave = page.getByRole('button', { name: 'Leave' });
    if (js) await page.evaluate(() => { window.sameDocument = true; });

    await expect(entries).toHaveCount(2);
    for (let round = 0; round < 2; round += 1) {
      await enter.tap();
      await expect(leave).toBeVisible();
      await expect(entries).toHaveCount(3);
      await expect(page.locator('[data-participants]')).toContainText('E2E Cup Player');
      await expect(page.getByRole('alert').filter({ hasText: 'Successfully registered' })).toHaveCount(1);
      await freshLoad(page);
      await leave.tap();
      await expect(enter).toBeVisible();
      await expect(entries).toHaveCount(2);
      await expect(page.locator('#cup')).toHaveCount(1);
      await freshLoad(page);
    }
    if (js) expect(await page.evaluate(() => window.sameDocument)).toBe(true); // never reloaded
    await expectNoSidewaysScroll(page);
    await expectBigTargets(page);
  });

  test('a doubles entry picks a partner', async ({ page }) => {
    await openToRegister(page, 'E2E Open Doubles');
    await expectReadable(page);
    await page.getByLabel('Your partner').selectOption({ label: 'Jo Bo' });
    await page.getByRole('button', { name: 'Register' }).tap();
    await expect(page.locator('#register')).toContainText('E2E Cup Player and Jo Bo');
    await expect(page.locator('[data-entry]')).toHaveCount(2);
    await expectNoSidewaysScroll(page);
    await freshLoad(page);
    await page.getByRole('button', { name: 'Leave' }).tap();
    await expect(page.locator('[data-entry]')).toHaveCount(1);
  });

  test('the filters change the list and the address', async ({ page }) => {
    await page.goto(LIST);
    const cups = page.locator('[data-cup]');
    if (js) await page.evaluate(() => { window.sameDocument = true; });
    for (const [status, names] of [['past', ['E2E Finished Cup']], ['in_progress', ['E2E Running Cup']]]) {
      if (!js) await page.goto(LIST);
      await page.getByLabel('Status').selectOption(status);
      if (!js) await page.getByRole('button', { name: 'Apply' }).tap();
      await expect(cups).toHaveCount(names.length);
      await expect(cups).toContainText(names);
      await expect(page).toHaveURL(new RegExp(`status=${status}&participation=all`));
      await expect(page.getByLabel('Status')).toHaveValue(status);
    }
    if (js) expect(await page.evaluate(() => window.sameDocument)).toBe(true);
    await page.goto(`${LIST}?status=upcoming&participation=my_championships`);
    await expect(page.getByText('No cups here')).toBeVisible();
    await expect(page.getByLabel('Status')).toHaveValue('upcoming');
  });
};
