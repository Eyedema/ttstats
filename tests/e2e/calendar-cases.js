const path = require('path');
const { expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

/**
 * The calendar (KAN-177) on a phone, in one theme: light runs from
 * calendar.spec.js, dark from its .dark twin.
 *
 * The seeded calendar user has a doubles match tomorrow, one more the day
 * after, and four on the 15th of next month, all against long names.
 */
const URL = '/pingpong/calendar/';
const CALENDAR_AUTH = path.join(__dirname, '.auth', 'calendar.json');

function overflow(page) {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
}

/** Visible text in <main> that is cut off, or has a word broken over two lines. */
function brokenText(page) {
  return page.evaluate(() => {
    const main = document.querySelector('main');
    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
    const bad = [];
    let checked = 0;
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const el = node.parentElement;
      if (!node.textContent.trim() || !el.getClientRects().length) continue;
      if (el.closest('script, style, .sr-only')) continue;
      checked += 1;
      for (const match of node.textContent.matchAll(/[^\s-]+/g)) {
        const range = document.createRange();
        range.setStart(node, match.index);
        range.setEnd(node, match.index + match[0].length);
        const lines = new Set([...range.getClientRects()].map((r) => Math.round(r.top)));
        const { left, right } = range.getBoundingClientRect();
        if (lines.size > 1 || left < 0 || right > innerWidth) bad.push(match[0]);
      }
      for (let e = el; e !== main; e = e.parentElement) {
        if (getComputedStyle(e).overflowX !== 'visible' && e.scrollWidth > e.clientWidth) {
          bad.push(`cut: ${node.textContent.trim()}`);
        }
      }
    }
    return { checked, bad };
  });
}

function calendarCases(test, scheme) {
  test.use({ storageState: CALENDAR_AUTH });

  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
    await page.goto(URL);
  });

  test('the theme under test reached the page', async ({ page }) => {
    expect(await page.evaluate((s) => matchMedia(`(prefers-color-scheme: ${s})`).matches, scheme))
      .toBe(true);
  });

  test('the next match is on the first screen, clear of both bars', async ({ page }) => {
    const next = page.locator('[data-upcoming-match]').first();
    await expect(next).toContainText('vs Anastasia Konstantinopoulou and Maximiliano Featherstonehaugh');
    await expect(next).toContainText('chance to win');
    const box = await next.boundingBox();
    const header = await page.locator('header.vt-header').boundingBox();
    const tabs = await page.locator('nav.vt-tab-bar').boundingBox();
    expect(box.y).toBeGreaterThanOrEqual(header.y + header.height);
    expect(box.y + box.height).toBeLessThanOrEqual(tabs.y);
  });

  test('the month is a list, and the grid is hidden from everyone', async ({ page }) => {
    await expect(page.locator('[data-calendar="list"]')).toBeVisible();
    await expect(page.locator('[data-calendar="grid"]')).toBeHidden();
    await expect(page.locator('main').getByRole('table')).toHaveCount(0);
  });

  test('paging to next month and back, with nothing overlapping the title', async ({ page }) => {
    const month = page.getByTestId('month');
    const title = month.getByRole('heading', { level: 2 });
    const first = await title.innerText();
    for (const [name, matches] of [[/^Next month/, 4], [/^Previous month/, null]]) {
      const before = await title.innerText();
      await month.getByRole('link', { name }).tap();
      await expect(title).not.toHaveText(before);
      if (matches) await expect(month.locator('[data-calendar="list"] a')).toHaveCount(matches);
      // Paging stays on the month: its title and links below the header.
      await expect(title).toBeInViewport();
      const header = await page.locator('header.vt-header').boundingBox();
      await expect.poll(async () => (await title.boundingBox()).y)
        .toBeGreaterThanOrEqual(header.y + header.height);

      const text = await title.boundingBox();
      const back = await month.getByRole('link', { name: /^Previous month/ }).boundingBox();
      const forward = await month.getByRole('link', { name: /^Next month/ }).boundingBox();
      expect(back.x + back.width).toBeLessThanOrEqual(text.x);
      expect(text.x + text.width).toBeLessThanOrEqual(forward.x);
    }
    await expect(title).toHaveText(first);
  });

  test('long names and doubles wrap between words, and every target is 44px', async ({ page }) => {
    await page.getByTestId('month').getByRole('link', { name: /^Next month/ }).tap();
    await page.waitForURL(/month=/);
    const { checked, bad } = await brokenText(page);
    expect(checked).toBeGreaterThan(20);
    expect(bad).toEqual([]);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    for (const link of await page.locator('main a:visible').all()) {
      const box = await link.boundingBox();
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.width).toBeGreaterThanOrEqual(44);
    }
  });

  test('an empty month is one line, and a bad date is this month', async ({ page }) => {
    const title = page.getByTestId('month').getByRole('heading', { level: 2 });
    const current = await title.innerText();
    await page.goto(`${URL}?month=6&year=2031`);
    await expect(page.getByTestId('month')).toContainText('No matches in June 2031.');
    await expect(page.locator('main').getByRole('link', { name: 'Schedule a match' })).toHaveCount(1);

    const response = await page.goto(`${URL}?month=13&year=2026`);
    expect(response.status()).toBe(200);
    await expect(title).toHaveText(current);
  });
}

module.exports = { calendarCases, overflow, URL, CALENDAR_AUTH };
