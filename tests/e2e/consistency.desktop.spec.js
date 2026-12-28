const { test, expect } = require('@playwright/test');
const { everyPage } = require('./consistency-cases');

// KAN-185. In Chromium because WebKit's Tab skips links unless the system
// setting for it is on.
test('Tab always shows where you are', async ({ page }) => {
  test.setTimeout(120_000);
  const problems = [];
  let seen = 0;
  for (const path of await everyPage(page)) {
    await page.goto(path);
    for (let i = 0; i < 40; i += 1) {
      await page.keyboard.press('Tab');
      const at = await page.evaluate(() => {
        const el = document.activeElement;
        if (!el || el === document.body) return null;
        // Chrome's own calendar button inside a date field, with its own ring.
        if (!el.matches(':focus')) return { ring: true };
        // Tom Select puts the ring on the box around its input.
        const boxes = [el, el.closest('.ts-control')].filter(Boolean).map((e) => getComputedStyle(e));
        const ring = boxes.some(
          (s) => (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2) || s.boxShadow !== 'none',
        );
        return { ring, what: `${el.tagName} ${(el.getAttribute('aria-label') || el.textContent || el.name || '').trim().slice(0, 30)}` };
      });
      if (!at) break;
      seen += 1;
      if (!at.ring) problems.push(`${path}: ${at.what}`);
    }
  }
  expect(seen).toBeGreaterThan(200);
  expect([...new Set(problems)]).toEqual([]);
});
