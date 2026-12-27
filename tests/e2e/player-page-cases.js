const { expect } = require('@playwright/test');
const { applyProdCSP, openPlayerByName } = require('./helpers');

/**
 * The player page (KAN-174) on a phone, in one theme or without JavaScript.
 * Light runs from player-page.spec.js, the others from its twins.
 *
 * `e2e` is E2E Player: their own page, and E2E Momentum's as a rival's.
 */
module.exports = function playerPageCases(test, { js = true } = {}) {
  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  /** Fully on the first screen: below the header, above the tab bar. */
  async function expectAboveTheFold(page, locator) {
    await expect(locator).toBeVisible();
    const box = await locator.boundingBox();
    const bar = await page.locator('nav.vt-tab-bar, .vt-tab-bar').first().boundingBox();
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(bar.y);
  }

  async function expectNoSidewaysScroll(page) {
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  }

  for (const [name, action] of [['E2E Player', 'Edit'], ['E2E Momentum', 'Play E2E Momentum']]) {
    test(`${name}: name, rating, record, streak and "${action}" need no scrolling`, async ({ page }) => {
      await page.setViewportSize({ width: 390, height: 844 });
      await openPlayerByName(page, name);
      const main = page.locator('main');
      await expectAboveTheFold(page, main.getByRole('heading', { level: 1, name }));
      await expectAboveTheFold(page, main.locator('[data-rating-card] [data-rating-value]'));
      await expectAboveTheFold(page, main.getByText(/\d+ played · \d+–\d+/));
      await expectAboveTheFold(page, main.getByText(/(in a row|the last one)/).first());
      await expectAboveTheFold(page, main.getByRole('link', { name: action }));
      await expectNoSidewaysScroll(page);
    });
  }

  test('the actions belong to whose page it is', async ({ page }) => {
    await openPlayerByName(page, 'E2E Player');
    const main = page.locator('main');
    await expect(main.getByRole('link', { name: /^Play / })).toHaveCount(0);
    await expect(main.getByRole('link', { name: 'Head to head' })).toHaveCount(0);

    await openPlayerByName(page, 'E2E Momentum');
    await expect(main.getByRole('link', { name: 'Edit' })).toHaveCount(0);
    await expect(main.getByRole('link', { name: 'Head to head' })).toBeVisible();
  });

  test('everything you can tap is 44px high', async ({ page }) => {
    await openPlayerByName(page, 'E2E Player');
    const heights = await page.locator('main a:visible, main summary:visible').evaluateAll(
      (nodes) => nodes.map((n) => [n.textContent.trim().slice(0, 30), n.getBoundingClientRect().height]),
    );
    expect(heights.length).toBeGreaterThan(5);
    expect(heights.filter(([, height]) => height < 44)).toEqual([]);
  });

  test('the rest of the achievements open from a plain <details>', async ({ page }) => {
    const href = await openPlayerByName(page, 'E2E Player');
    await page.goto(`${href}#achievements`);
    const more = page.locator('#achievements details');
    await expect(more).not.toHaveAttribute('open', /.*/);
    await expect(more.getByText('Beat someone rated 100+ points above you')).toBeHidden();
    const summary = more.locator('summary');
    await summary.evaluate((n) => n.scrollIntoView({ block: 'center' }));
    await summary.tap();
    await expect(more.getByText('Beat someone rated 100+ points above you')).toBeVisible();
    await expectNoSidewaysScroll(page);
  });

  test('a link to a section leaves its heading below the fixed header', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 500 }); // short, so there is room to scroll
    const href = await openPlayerByName(page, 'E2E Player');
    for (const [id, name] of [['achievements', 'Achievements'], ['matches', 'Matches']]) {
      await page.goto(`${href}?from=${id}#${id}`);
      const heading = page.getByRole('heading', { level: 2, name, exact: true });
      const header = await page.locator('header.vt-header').boundingBox();
      await expect.poll(async () => (await heading.boundingBox()).y).toBeLessThan(500);
      expect((await heading.boundingBox()).y).toBeGreaterThanOrEqual(header.y + header.height);
    }
  });

  test('wins and losses differ in fill and letter, and read in both themes', async ({ page }) => {
    await openPlayerByName(page, 'E2E Glicko Player');
    const boxes = page.locator('[data-form-strip] li');
    expect(await boxes.count()).toBeGreaterThan(0);
    for (const box of await boxes.all()) {
      const { letter, size, width, ratio } = await box.evaluate((li) => {
        const parse = (c) => c.match(/[\d.]+/g).map(Number);
        const lum = (rgb) => rgb.slice(0, 3).map((v) => v / 255)
          .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
          .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
        let bg = parse(getComputedStyle(li).backgroundColor);
        if (bg[3] === 0) bg = parse(getComputedStyle(document.body).backgroundColor);
        const [hi, lo] = [lum(parse(getComputedStyle(li).color)), lum(bg)].sort((a, b) => b - a);
        return {
          letter: li.querySelector('[aria-hidden]').textContent,
          size: li.getBoundingClientRect().height,
          width: li.getBoundingClientRect().width,
          ratio: (hi + 0.05) / (lo + 0.05),
        };
      });
      expect(letter).toMatch(/^[WL]$/);
      expect(size).toBe(40);
      expect(width).toBeLessThan(50); // one result is a box, not a banner
      expect(ratio).toBeGreaterThanOrEqual(4.5);
    }
  });

  if (js) {
    test('the chart is drawn in the space kept for it', async ({ page }) => {
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));
      await openPlayerByName(page, 'E2E Player');
      const canvas = page.locator('#ratingChart');
      await expect
        .poll(() => canvas.evaluate((c) => Boolean(window.Chart && window.Chart.getChart(c))))
        .toBe(true);
      const box = await canvas.boundingBox();
      expect(box.height).toBe(220);
      expect(errors).toEqual([]);
    });
  }
};
