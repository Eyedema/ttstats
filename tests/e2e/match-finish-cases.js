const { expect } = require('@playwright/test');
const {
  FINISH_AUTH, GLICKO_AUTH, watchFinish, finishLog, matchUrl, expectComplete, expectStill,
} = require('./match-finish-helpers');

/** A win and a loss, in one theme. Light runs from match-finish.spec.js, dark
 *  from its twin. */
module.exports = function finishCases(test) {
  test.describe('a win', () => {
    test.use({ storageState: FINISH_AUTH });

    test('plays once: the score lands, the rating counts up, the page is left as it was', async ({ page }) => {
      const url = await matchUrl(page, 'Thaddeus');
      await watchFinish(page);
      await page.goto(url);
      await expect(page.locator('.is-finishing')).toHaveCount(0, { timeout: 4000 });
      await expectComplete(page);

      const { started, counted } = await finishLog(page);
      expect(new Set(started)).toEqual(new Set(['fx-land', 'fx-grow', 'fx-rise', 'fx-fade']));

      const rating = page.locator('[data-viewer-rating]');
      const from = Number(await rating.locator('[data-rating-count]').getAttribute('data-from'));
      const numbers = counted.map(Number);
      const last = numbers[numbers.length - 1];
      expect(last).toBeGreaterThan(from);
      // The parser may show the server's number to the observer (not to the
      // eye: it is transparent until the count starts) before the script runs.
      const climb = numbers.slice(numbers.indexOf(from));
      expect(climb.length).toBeGreaterThan(4);
      expect(climb).toEqual([...climb].sort((a, b) => a - b));
      // Nobody has agreed to it yet, and it says so.
      await expect(rating).toContainText('Your rating if agreed');

      await page.reload();
      await expectStill(page);
      await page.goto(url);
      await expectStill(page);
      await page.goto('/pingpong/matches/');
      await page.goBack();
      await expectStill(page);
    });

    test('nothing on the page moves out of its place', async ({ page }) => {
      const url = await matchUrl(page, 'Thaddeus');
      await watchFinish(page);
      await page.goto(url, { waitUntil: 'commit' });
      await page.waitForSelector('.is-finishing');
      const layout = () => page.evaluate(() => ['[data-testid=rematch]', '[data-viewer-rating]', 'section + section']
        .map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.top, r.height]; }));
      await page.waitForLoadState('load');
      await page.evaluate(() => document.fonts.ready);
      const during = await layout();
      await expect(page.locator('.is-finishing')).toHaveCount(0, { timeout: 4000 });
      expect(await layout()).toEqual(during);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow).toBeLessThanOrEqual(0);
    });
  });

  test.describe('a loss', () => {
    test.use({ storageState: GLICKO_AUTH });

    test('is two quiet fades, with no counting down', async ({ page }) => {
      const url = await matchUrl(page);
      await watchFinish(page);
      await page.goto(url);
      await expect(page.locator('[data-finish="loss"]')).toBeVisible();
      await expect(page.locator('.is-finishing')).toHaveCount(0, { timeout: 4000 });
      await expectComplete(page);

      const { started, counted } = await finishLog(page);
      expect(new Set(started)).toEqual(new Set(['fx-fade']));
      expect(counted).toHaveLength(1);

      await page.reload();
      await expectStill(page);
    });
  });
};
