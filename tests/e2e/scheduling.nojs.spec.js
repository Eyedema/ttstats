const { test, expect } = require('@playwright/test');
const {
  schedule, convert, plannedDoubles, errorBeside, button, details, dayFromNow,
  CALENDAR_AUTH, OPPONENT, SCHEDULE,
} = require('./scheduling-cases');

/** KAN-184 with JavaScript off: the server says what the script would have. */
test.use({ storageState: CALENDAR_AUTH });

// Without JavaScript, Playwright's WebKit never lets a tap through right after
// a page transition; Reduce Motion turns the transition off (calendar.nojs).
test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
});

test('schedule a match, after a date in the past', async ({ page }) => {
  await page.goto(SCHEDULE);
  await page.locator('#id_player2').selectOption({ label: OPPONENT });
  await page.locator('#id_scheduled_date').fill('2020-01-01');
  await page.locator('#id_scheduled_time').fill('20:30');
  await button(page, 'Schedule match').tap();
  await errorBeside(page, '#id_scheduled_date', 'Scheduled date must be today or in the future!');
  await page.locator('#id_scheduled_date').fill(dayFromNow(750));
  await button(page, 'Schedule match').tap();
  await page.waitForURL(/\/calendar\/\?year=/);
});

test('move a fixture to another time', async ({ page }) => {
  const planned = await schedule(page, 780);
  await page.goto(`${planned}edit/`);
  await page.locator('#id_scheduled_time').fill('18:45');
  await button(page, 'Save changes').tap();
  await page.waitForURL(`**${planned}`);
  await expect(page.locator('main h2').first()).toContainText('18:45');
});

test('a missing date in the folded section comes back open', async ({ page }) => {
  await page.goto(`${await schedule(page, 760)}convert/`);
  await details(page).locator('summary').tap();
  await page.locator('#id_date_played').fill('');
  await details(page).locator('summary').tap();
  await expect(page.locator('#id_date_played')).toBeHidden();
  await button(page, 'Save match').tap();
  await expect(details(page)).toHaveAttribute('open', '');
  await errorBeside(page, '#id_date_played', 'This field is required.');
  await page.locator('#id_date_played').fill('2024-01-06T12:00');
  await button(page, 'Save match').tap();
  await page.waitForURL(/\/pingpong\/matches\/\d+\/$/);
});

test('doubles, then a score that cannot be, then a good one', async ({ page }) => {
  const match = await convert(page, await plannedDoubles(page));
  await page.goto(`${match}add-game/`);
  await expect(page.locator('[data-shortcuts]')).toBeHidden();
  await page.locator('#id_team1_score').fill('11');
  await page.locator('#id_team2_score').fill('10');
  await button(page, 'Save and add the next game').tap();
  await expect(page.getByText('At 10-all or beyond, you must win by 2 points!')).toBeVisible();
  await page.locator('#id_team2_score').fill('4');
  await button(page, 'Save and add the next game').tap();
  await expect(page.getByRole('heading', { name: 'Game 2' })).toBeVisible();
});
