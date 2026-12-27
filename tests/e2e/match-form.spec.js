const { test, expect } = require('@playwright/test');
const { csrfFrom, releaseProdCSP } = require('./helpers');
const { defineMatchFormCases, FROM_PLAY, button } = require('./match-form-cases');

defineMatchFormCases();

test('one tap from the opened form starts the match', async ({ page }) => {
  await page.goto('/pingpong/play/');
  await page.getByRole('link', { name: /Record a match/ }).tap();
  await page.waitForURL(`**${FROM_PLAY}`);
  const opponent = await page.locator('#id_player2').inputValue();
  expect(opponent).toMatch(/^\d+$/);
  await releaseProdCSP(page); // it would swallow the redirect
  await button(page, 'Start match').tap();
  await page.waitForURL(/\/matches\/\d+\/games\/$/);

  // Into the past, so it does not lead Today and the lists in later specs.
  const pk = page.url().match(/matches\/(\d+)\//)[1];
  const { token } = await csrfFrom(page);
  const moved = await page.request.post(`/pingpong/matches/${pk}/edit/`, {
    form: { csrfmiddlewaretoken: token, date_played: '2024-01-06T12:00', match_type: 'casual', best_of: '3' },
    maxRedirects: 0,
  });
  expect(moved.status()).toBe(302);
});
