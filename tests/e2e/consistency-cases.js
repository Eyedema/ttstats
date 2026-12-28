const { test, expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');
const { resolvePages } = require('./perf-pages');
const { lowContrast } = require('./theme-readability-cases');

/**
 * KAN-185: what has to hold on every page, so that no screen looks older than
 * the others. Shared by consistency.spec.js (light) and .dark.spec.js; the
 * keyboard half is consistency.desktop.spec.js.
 */

const MORE_PAGES = [
  '/pingpong/championships/',
  '/pingpong/championships/create/',
  '/pingpong/players/',
  '/pingpong/calendar/',
  '/pingpong/matches/add/',
  '/pingpong/matches/schedule/',
  '/pingpong/ratings/',
  '/pingpong/seasons/',
  '/pingpong/notifications/',
  '/pingpong/passkeys/',
  '/offline/',
  '/pingpong/join/not-an-invite/',
];

async function everyPage(page) {
  return [
    ...(await resolvePages(page)).map(({ path }) => path),
    ...MORE_PAGES,
  ];
}

/** How far the page can be pushed sideways, in px. */
const overflow = (page) => page.evaluate(
  () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
);

/** Text at 200%: every size doubled, whatever unit it was written in. */
const doubleText = (page) => page.evaluate(() => {
  const all = [...document.body.querySelectorAll('*')].filter((el) => !el.closest('svg'));
  const before = all.map((el) => {
    const { fontSize, lineHeight } = getComputedStyle(el);
    return [parseFloat(fontSize), parseFloat(lineHeight)];
  });
  all.forEach((el, i) => {
    const [size, line] = before[i];
    el.style.fontSize = `${size * 2}px`;
    if (line) el.style.lineHeight = `${line * 2}px`;
  });
});

/** Links and controls the accessibility tree has no name for. */
async function unnamed(page) {
  const tree = await page.locator('body').ariaSnapshot();
  return tree.split('\n').filter(
    (line) => /^\s*- (link|button|textbox|combobox|checkbox|radio|switch)( \[[^\]]*\])*:?$/.test(line),
  );
}

/** Problems with the page's headings: not one h1, or a level skipped. */
const headingProblems = (page) => page.evaluate(() => {
  const levels = [...document.querySelectorAll('h1, h2, h3, h4, h5, h6, [role="heading"]')]
    .filter((el) => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
    .map((el) => Number(el.getAttribute('aria-level') || el.tagName[1]));
  const problems = [];
  if (levels.filter((level) => level === 1).length !== 1) problems.push(`levels ${levels}: not one h1`);
  levels.forEach((level, i) => {
    if (i && level > levels[i - 1] + 1) problems.push(`h${levels[i - 1]} then h${level}`);
  });
  return problems;
});

function consistencyCases() {
  test('every page: readable, named, in order, and never wider than the phone', async ({ page }) => {
    test.setTimeout(120_000);
    await applyProdCSP(page);
    const problems = [];
    for (const path of await everyPage(page)) {
      await page.goto(path);
      const found = {
        contrast: (await lowContrast(page, 'body', 'script, style, noscript')).bad,
        headings: await headingProblems(page),
        unnamed: await unnamed(page),
        overflow: await overflow(page),
      };
      await doubleText(page);
      found.overflowAt200 = await overflow(page);
      for (const [what, value] of Object.entries(found)) {
        if (Array.isArray(value) ? value.length : value > 0) {
          problems.push(`${path} ${what}: ${value}`);
        }
      }
    }
    expect(problems).toEqual([]);
  });
}

module.exports = { consistencyCases, everyPage };
