const { test, expect } = require('@playwright/test');
const { applyProdCSP, openPlayerByName } = require('./helpers');
const playerPageCases = require('./player-page-cases');

test.describe('player page, light', () => {
  playerPageCases(test);
});

test('"Play" opens the match form with that opponent, whoever you played last', async ({ page }) => {
  await applyProdCSP(page);
  const href = await openPlayerByName(page, 'E2E Momentum');
  const pk = href.match(/players\/(\d+)\//)[1];
  await page.locator('main').getByRole('link', { name: 'Play E2E Momentum' }).tap();
  await page.waitForURL(/\/matches\/add\/\?mode=games/);
  await expect(page.locator('#id_player2')).toHaveValue(pk);
});
