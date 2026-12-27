const { test, expect } = require('@playwright/test');

/** KAN-178 with JavaScript off: <details> still folds, and the server does
 *  what the script would have. */
const FROM_PLAY = '/pingpong/matches/add/?mode=games';
const details = (page) => page.locator('[data-match-details]');

test('the section opens and closes by itself', async ({ page }) => {
  await page.goto(FROM_PLAY);
  await expect(page.locator('[data-details-summary]')).toHaveText(/ · today \d\d:\d\d/);
  await expect(page.locator('#id_date_played')).toBeHidden();
  await details(page).locator('summary').tap();
  await expect(page.locator('#id_date_played')).toBeVisible();
});

test('a missing date in the closed section comes back open, with the error', async ({ page }) => {
  await page.goto(FROM_PLAY);
  await details(page).locator('summary').tap();
  await page.locator('#id_date_played').fill('');
  await details(page).locator('summary').tap();
  await expect(page.locator('#id_date_played')).toBeHidden();

  await page.getByRole('button', { name: 'Start match', exact: true }).tap();
  await expect(details(page).getByText('This field is required.')).toBeVisible();
  await expect(details(page)).toHaveAttribute('open', '');
});

test('doubles: the server answers with the players it is missing', async ({ page }) => {
  await page.goto(FROM_PLAY);
  await expect(page.locator('[data-doubles-players]')).toBeHidden();
  await page.locator('#id_is_double').selectOption('True');
  await page.getByRole('button', { name: 'Start match', exact: true }).tap();
  await expect(page.getByText('Four players are required for a doubles match!')).toBeVisible();
  await expect(page.locator('#id_player3')).toBeVisible();
  await expect(page.locator('#id_player4')).toBeVisible();
  await expect(page.locator('#id_is_double')).toHaveValue('True');
});
