const { test, expect } = require('@playwright/test');
const { createGamesMatch } = require('./helpers');

/** Fail closed: with no JavaScript the recorder shows nothing that needs it,
 *  only the way to the old form. */

test('the recorder renders nothing open without JavaScript', async ({ page }) => {
  const match = await createGamesMatch(page);
  await page.goto(match.url);
  await expect(page.locator('#match-games')).toBeVisible();
  await expect(page.locator('[data-mg-app]')).toBeHidden();
  for (const selector of [
    '[data-mg-question]', '[data-mg-pads]', '[data-mg-result]', '[data-mg-conflicts]',
    '[data-mg-finish]', '[data-mg-login]', '[data-mg-retry]', '[data-mg-undo]',
  ]) {
    await expect(page.locator(selector), selector).toHaveAttribute('hidden', '');
  }
  // As markup: Playwright's WebKit does not render <noscript> with scripting
  // off (see scoreboard-offline.nojs.spec.js).
  const fallback = await page.locator('#match-games noscript').innerHTML();
  expect(fallback).toContain('needs JavaScript');
  expect(fallback).toContain(`/pingpong/matches/${match.pk}/add-game/`);
});

test('the unsent notice stays hidden without JavaScript', async ({ page }) => {
  for (const path of ['/pingpong/', '/pingpong/play/']) {
    await page.goto(path);
    await expect(page.locator('[data-games-unsent]')).toHaveCount(1);
    await expect(page.locator('[data-games-unsent]')).toBeHidden();
  }
});
