const path = require('path');
const { expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

/**
 * All matches (KAN-179) on a phone, in one theme or without JavaScript.
 * Light runs from match-list.spec.js, the others from its twins.
 *
 * As `e2e-history`: 24 old matches, three pages, every state (`seed_e2e`).
 */
module.exports = function matchListCases(test) {
  test.use({ storageState: path.join(__dirname, '.auth', 'history.json') });

  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
    await page.goto('/pingpong/matches/');
  });

  const rows = (page) => page.locator('main [data-match-row]');
  const months = (page) => page.locator('main h2').allInnerTexts()
    .then((all) => all.map((text) => text.toLowerCase()));
  const pager = (page) => page.getByRole('navigation', { name: 'Match pages' });

  async function tapCentred(locator) {
    await locator.evaluate((n) => n.scrollIntoView({ block: 'center' }));
    await locator.tap();
  }

  test('six matches are on the first screen', async ({ page }) => {
    // 664px: an iPhone 13 with Safari's own bars. The installed app has more.
    expect(page.viewportSize().height).toBeLessThanOrEqual(664);
    await expect(rows(page)).toHaveCount(10);
    const box = await rows(page).nth(5).boundingBox();
    const bar = await page.locator('.vt-tab-bar').first().boundingBox();
    expect(box.y + box.height).toBeLessThanOrEqual(bar.y);
  });

  test('tapping anywhere on a row opens the match', async ({ page }) => {
    const row = rows(page).filter({ hasText: 'Winter Cup' });
    await expect(row).toContainText('Bruno Keller lost to E2E History');
    const href = await row.getAttribute('href');
    await row.tap({ position: { x: 5, y: 5 } }); // the date, not the names
    await expect(page).toHaveURL(new RegExp(`${href}$`));
  });

  // Each tap starts from a page opened with goto: without JavaScript, WebKit
  // under Playwright never lets a tap through after a page that arrived by a
  // view transition (6 of 6; none with Reduce Motion, which turns them off).
  test('a month that continues has its heading on both pages', async ({ page }) => {
    expect(await months(page)).toEqual(['march 2026', 'february 2026']);
    await expect(pager(page).getByRole('link')).toHaveCount(1);

    await tapCentred(pager(page).getByRole('link', { name: 'Older' }));
    await expect(page).toHaveURL(/\?page=2$/);
    expect(await months(page)).toEqual(['february 2026', 'january 2026', 'december 2025']);
    await expect(pager(page).getByRole('link')).toHaveCount(2);

    await page.goto('/pingpong/matches/?page=2');
    await tapCentred(pager(page).getByRole('link', { name: 'Older' }));
    await expect(page).toHaveURL(/\?page=3$/);
    expect(await months(page)).toEqual(['december 2025', 'november 2025', 'december 2024']);
    await expect(pager(page).getByRole('link')).toHaveCount(1);

    await page.goto('/pingpong/matches/?page=3');
    await tapCentred(pager(page).getByRole('link', { name: 'Newer' }));
    await expect(page).toHaveURL(/\?page=2$/);
  });

  test('nothing is cut off or scrolls sideways, and every target is 44px', async ({ page }) => {
    for (const number of [1, 2, 3]) {
      await page.goto(`/pingpong/matches/?page=${number}`);
      const { overflow, small, cut } = await page.evaluate(() => {
        const main = document.querySelector('main');
        const links = [...main.querySelectorAll('a')];
        return {
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          small: links.filter((a) => {
            const { width, height } = a.getBoundingClientRect();
            return width < 44 || height < 44;
          }).map((a) => a.textContent.trim()),
          cut: [...main.querySelectorAll('[data-match-row], [data-match-row] *')]
            .filter((n) => n.clientWidth && n.scrollWidth > n.clientWidth)
            .map((n) => n.textContent.trim()),
        };
      });
      expect({ number, overflow, small, cut }).toEqual({ number, overflow: 0, small: [], cut: [] });
    }
  });

  test('the winner is heavier, and no row is amber or red', async ({ page }) => {
    const row = rows(page).filter({ hasText: 'Winter Cup' });
    const weight = (text) => row.getByText(text, { exact: true })
      .evaluate((n) => Number(getComputedStyle(n).fontWeight));
    expect(await weight('E2E History')).toBeGreaterThan(await weight('Bruno Keller'));

    const painted = await page.evaluate(() => {
      const root = getComputedStyle(document.documentElement);
      const rgb = (name) => `rgb(${root.getPropertyValue(name).trim().split(/\s+/).join(', ')})`;
      const signals = [rgb('--ball'), rgb('--paddle')];
      const nodes = [...document.querySelectorAll('main section, main section *')];
      return {
        checked: nodes.length,
        signals,
        bad: nodes.filter((n) => {
          const style = getComputedStyle(n);
          return signals.includes(style.color) || signals.includes(style.backgroundColor);
        }).map((n) => n.textContent.trim()),
      };
    });
    expect(painted.checked).toBeGreaterThan(30);
    for (const signal of painted.signals) expect(signal).toMatch(/^rgb\(\d+, \d+, \d+\)$/);
    expect(painted.bad).toEqual([]);
  });
};
