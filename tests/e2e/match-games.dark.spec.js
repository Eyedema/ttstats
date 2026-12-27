const { test, expect } = require('@playwright/test');
const { applyProdCSP, createGamesMatch, goOffline } = require('./helpers');
const { ME, THEM, root, status, winner, record } = require('./match-games-helpers');

/** The recorder in dark, the palette's base: readable, and never amber,
 *  which means "live right now" and nothing else. */

const AMBER = 'rgb(245, 158, 11)';

test('readable in dark and never amber, unsent state included', async ({ page }) => {
  await applyProdCSP(page);
  const match = await createGamesMatch(page, { bestOf: 5 });
  await page.goto(match.url);
  expect(await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)).toBe(true);
  await record(page, ME, '11 – 7');
  await goOffline(page);
  await record(page, THEM, '11 – 8');
  await expect(status(page)).toHaveText('On this phone, not sent yet');
  await expect(status(page).locator('[data-mg-glyph="cloud-off"] svg')).toBeVisible();
  await winner(page, ME).tap();

  const colours = await root(page).evaluate((el) =>
    [el, ...el.querySelectorAll('*')].flatMap((node) => {
      const cs = getComputedStyle(node);
      return [cs.color, cs.backgroundColor, cs.borderTopColor];
    }));
  expect(colours).not.toContain(AMBER);

  // Text against its own surface, for everything the user has to read.
  const contrast = await root(page).evaluate((el) => {
    const parse = (c) => (c.match(/[\d.]+/g) || []).map(Number);
    const lum = ([r, g, b]) => [r, g, b]
      .map((v) => v / 255)
      .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
      .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
    const surface = (node) => {
      for (let n = node; n; n = n.parentElement) {
        const c = parse(getComputedStyle(n).backgroundColor);
        if (c.length === 3 || c[3] === 1) return c;
      }
      return [0, 0, 0];
    };
    return [...el.querySelectorAll('[data-mg-heading], [data-mg-prompt], [data-mg-status], [data-mg-winner], [data-loser], [data-mg-game-score], [data-mg-tally]')]
      .filter((n) => n.offsetParent)
      .map((n) => {
        const [a, b] = [lum(parse(getComputedStyle(n).color)), lum(surface(n))].sort((x, y) => y - x);
        return [n.textContent.trim().slice(0, 20), (a + 0.05) / (b + 0.05)];
      })
      .filter(([, ratio]) => ratio < 3);
  });
  expect(contrast).toEqual([]);
});
