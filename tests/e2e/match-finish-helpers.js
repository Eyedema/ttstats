const path = require('path');
const { expect } = require('@playwright/test');

/** The finish of a match on its page (KAN-182): who opens what, and what ran.
 *
 *  Each test starts with an empty localStorage, so every one of them is a
 *  phone that has not seen the match yet. */
const auth = (name) => path.join(__dirname, '.auth', `${name}.json`);
const FINISH_AUTH = auth('finish'); // won a doubles match; not agreed yet
const GLICKO_AUTH = auth('glicko'); // lost a singles match; theirs to confirm
const UMPIRE_AUTH = auth('umpire'); // staff, in neither

/** Write down every animation that starts on the page and every number the
 *  rating shows, from before the first paint. An init script: the page's CSP
 *  and its own scripts have no say in it. */
async function watchFinish(page) {
  await page.addInitScript(() => {
    window.__finish = { started: [], counted: [], during: [] };
    document.addEventListener('animationstart', (e) => {
      if (e.animationName.startsWith('fx-')) window.__finish.started.push(e.animationName);
    });
    document.addEventListener('submit', (e) => {
      const playing = Boolean(document.querySelector('.is-finishing'));
      window.__finish.during.push({ action: e.target.getAttribute('action'), playing });
    }, true);
    new MutationObserver(() => {
      const el = document.querySelector('[data-rating-count]');
      const { counted } = window.__finish;
      if (el && counted[counted.length - 1] !== el.textContent) counted.push(el.textContent);
    }).observe(document, { childList: true, subtree: true, characterData: true });
  });
}

const finishLog = (page) => page.evaluate(() => window.__finish);

/** Address of the first listed match whose row has `text` (any, without). */
async function matchUrl(page, text = '') {
  await page.goto('/pingpong/matches/');
  const row = page.locator('main [data-match-row]').filter({ hasText: text }).first();
  return row.getAttribute('href');
}

/** The page as the server sent it: everything drawn, nothing moving. */
async function expectComplete(page) {
  await expect(page.locator('.is-finishing')).toHaveCount(0);
  const state = await page.evaluate(() => {
    const count = document.querySelector('[data-rating-count]');
    return {
      running: document.getAnimations().filter((a) => /^fx-/.test(a.animationName || '')).length,
      faded: [...document.querySelectorAll('[data-fx], [data-rating-delta], [data-unlock]')]
        .filter((el) => getComputedStyle(el).opacity !== '1' || getComputedStyle(el).transform !== 'none')
        .length,
      drawn: count && count.textContent,
      read: count && count.previousElementSibling.textContent,
    };
  });
  expect(state.running).toBe(0);
  expect(state.faded).toBe(0);
  expect(state.drawn).toBe(state.read);
  await expect(page.locator('[data-fx="score"]')).toBeVisible();
}

/** It did not play on this load, and the page is complete. */
async function expectStill(page) {
  await page.waitForLoadState('load');
  await expectComplete(page);
  await page.waitForTimeout(300);
  expect((await finishLog(page)).started).toEqual([]);
}

module.exports = {
  FINISH_AUTH, GLICKO_AUTH, UMPIRE_AUTH,
  watchFinish, finishLog, matchUrl, expectComplete, expectStill,
};
