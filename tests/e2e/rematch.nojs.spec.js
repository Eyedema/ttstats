const { test, expect } = require('@playwright/test');
const { buryRematch, createGamesMatch, recordFromAnotherDevice } = require('./helpers');

/** The rematch form is a plain POST: it needs no JavaScript. */
test('Rematch works without JavaScript', async ({ page }) => {
  const match = await createGamesMatch(page);
  await recordFromAnotherDevice(
    page, match.pk, [{ number: 1, side1: 11, side2: 7 }, { number: 2, side1: 11, side2: 9 }], true,
  );
  await page.goto(`/pingpong/matches/${match.pk}/`);
  await page.getByTestId('rematch').getByRole('button', { name: 'Rematch' }).tap();
  await page.waitForURL(/\/games\/$/);
  expect(page.url()).not.toContain(`/matches/${match.pk}/`);
  await buryRematch(page, match.pk);
});
