const path = require('path');
const { expect } = require('@playwright/test');
const { applyProdCSP, releaseProdCSP, csrfFrom } = require('./helpers');
const { lowContrast } = require('./theme-readability-cases');

/**
 * KAN-184: scheduling a match, recording its result and typing a game's score,
 * on a phone. Light runs from scheduling.spec.js, dark from its .dark twin,
 * the server's half from .nojs.
 *
 * As the calendar user (long names). Every match made here is years away or
 * dated 2024 and none is finished, so nobody is rated and no other spec's list
 * changes. The doubles are seeded a year after calendar.spec.js's busy day.
 */
const CALENDAR_AUTH = path.join(__dirname, '.auth', 'calendar.json');
const OPPONENT = 'Anastasia Konstantinopoulou';
const SCHEDULE = '/pingpong/matches/schedule/';
const button = (page, name) => page.getByRole('button', { name, exact: true });
const details = (page) => page.locator('[data-match-details]');

/** YYYY-MM-DD, `days` from now. */
function dayFromNow(days) {
  return new Date(Date.now() + days * 86400000).toISOString().slice(0, 10);
}

async function noOverflow(page) {
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  )).toBeLessThanOrEqual(0);
}

/** On screen without scrolling, clear of the tab bar, and big enough. */
async function aboveTheFold(page, ...controls) {
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  const bar = (await page.locator('.vt-tab-bar').boundingBox()).y;
  for (const control of controls) {
    const box = await control.boundingBox();
    expect(box.y).toBeGreaterThan(0);
    expect(box.y + box.height).toBeLessThanOrEqual(bar);
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
}

/** Rules every one of the pages keeps. */
async function looksRight(page) {
  await noOverflow(page);
  const { checked, bad } = await lowContrast(page, 'main', 'script, style, [aria-hidden="true"], .text-destructive');
  expect(checked).toBeGreaterThan(4);
  expect(bad).toEqual([]);
  const small = await page.evaluate(() => [...document.querySelectorAll('main input, main select, main textarea')]
    .filter((el) => el.getClientRects().length && parseFloat(getComputedStyle(el).fontSize) < 16)
    .map((el) => el.name));
  expect(small).toEqual([]);
}

/** The message is on screen, just under the field it is about (or in the
 *  padded box right below it). */
async function errorBeside(page, field, text) {
  const message = page.getByText(text);
  await expect(message).toBeVisible();
  const input = await page.locator(field).boundingBox();
  const box = await message.boundingBox();
  expect(box.y - (input.y + input.height)).toBeGreaterThanOrEqual(0);
  expect(box.y - (input.y + input.height)).toBeLessThan(40);
}

/** Schedule a singles match with plain requests; returns its page's path. */
async function schedule(page, days) {
  const { html, token } = await csrfFrom(page, SCHEDULE);
  const opponent = html.match(new RegExp(`<option value="(\\d+)"[^>]*>${OPPONENT}<`))[1];
  const day = dayFromNow(days);
  const response = await page.request.post(SCHEDULE, {
    form: {
      csrfmiddlewaretoken: token, player2: opponent, location: '', notes: '',
      scheduled_date: day, scheduled_time: '20:30',
    },
  });
  const links = [...(await response.text()).matchAll(/\/pingpong\/scheduled-matches\/(\d+)\//g)];
  const pk = Math.max(...links.map((link) => Number(link[1])));
  expect(pk).toBeGreaterThan(0);
  return `/pingpong/scheduled-matches/${pk}/`;
}

/** Turn a scheduled match into a played one; returns the match's path. */
async function convert(page, planned) {
  const { token } = await csrfFrom(page, `${planned}convert/`);
  const response = await page.request.post(`${planned}convert/`, {
    form: {
      csrfmiddlewaretoken: token, best_of: '5', match_type: 'casual',
      date_played: '2024-01-06T12:00', location: '', notes: '',
    },
    maxRedirects: 0,
  });
  expect(response.status()).toBe(302);
  return response.headers().location;
}

/** The first seeded doubles match nobody has recorded yet. */
async function plannedDoubles(page) {
  const now = new Date();
  const month = new Date(Date.UTC(now.getFullYear() + 1, now.getMonth() + 1, 15));
  const html = await (await page.request.get(
    `/pingpong/calendar/?month=${month.getUTCMonth() + 1}&year=${month.getUTCFullYear()}`,
  )).text();
  const list = html.slice(html.indexOf('data-calendar="list"'), html.indexOf('data-calendar="grid"'));
  const row = list.split('<a ').find((part) => part.includes('Scheduled ·'));
  return row.match(/href="([^"]+)"/)[1];
}

function schedulingCases(test, scheme) {
  test.use({ storageState: CALENDAR_AUTH });

  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  test('schedule: refused beside the date, then saved', async ({ page }) => {
    await page.goto(SCHEDULE);
    expect(await page.evaluate((s) => matchMedia(`(prefers-color-scheme: ${s})`).matches, scheme))
      .toBe(true);
    await looksRight(page);
    await aboveTheFold(
      page, page.locator('#id_player2'), page.locator('#id_scheduled_date'),
      page.locator('#id_scheduled_time'), page.locator('#id_location'), button(page, 'Schedule match'),
    );

    await page.locator('#id_player2').selectOption({ label: OPPONENT });
    await page.locator('#id_scheduled_date').fill('2020-01-01');
    await page.locator('#id_scheduled_time').fill('20:30');
    await page.locator('details summary').tap();
    await page.locator('#id_notes').fill('Bring the good balls');
    await button(page, 'Schedule match').tap();
    await errorBeside(page, '#id_scheduled_date', 'Scheduled date must be today or in the future!');
    await expect(page.locator('#id_scheduled_time')).toHaveValue('20:30');
    await expect(page.locator('#id_notes')).toBeVisible(); // a typed note stays in sight
    await expect(page.locator('#id_notes')).toHaveValue('Bring the good balls');
    await looksRight(page);

    const day = dayFromNow(700);
    await page.locator('#id_scheduled_date').fill(day);
    await releaseProdCSP(page);
    await button(page, 'Schedule match').tap();
    await page.waitForURL(/\/calendar\/\?year=\d+&month=\d+/);
    await expect(page.getByText(/^Match scheduled for/)).toBeVisible();
  });

  test('a fixture: who, when, where, each chance in its hue, one action', async ({ page }) => {
    const planned = await schedule(page, 710);
    await page.goto(planned);
    await looksRight(page);
    const main = page.locator('main');
    await expect(main.getByRole('link', { name: OPPONENT })).toBeVisible();
    await expect(main.getByRole('heading', { level: 2 })).toHaveText(/^\w{3} \d+ \w{3} \d{4}, 20:30$/);
    const action = main.getByRole('link', { name: 'Record the result' });
    await aboveTheFold(page, action);
    await expect(main.locator('.btn-paddle')).toHaveCount(1);

    // Each half of the bar is the colour of that person's tile, mine first.
    const colour = (locator) => locator.evaluate((el) => getComputedStyle(el).backgroundColor);
    const tiles = main.locator('[data-sides] .hue-fill');
    const bar = main.locator('[data-win-chance] [aria-hidden] > span');
    expect(await colour(bar.nth(0))).toBe(await colour(tiles.nth(0)));
    expect(await colour(bar.nth(1))).toBe(await colour(tiles.nth(1)));
    await expect(main.locator('[data-sides]')).toHaveText(/E2E Calendar Player\s+You\s+vs/);

    await action.tap();
    await page.waitForURL(`**${planned}convert/`);
  });

  test('edit a fixture: a missing time, then a new one', async ({ page }) => {
    const planned = await schedule(page, 720);
    await page.goto(`${planned}edit/`);
    await looksRight(page);
    await aboveTheFold(page, button(page, 'Save changes'));
    await expect(page.locator('#id_scheduled_time')).toHaveValue('20:30');

    // The server's answer, not the browser's bubble.
    await page.locator('form[method="post"]:has(#id_scheduled_time)').evaluate((form) => { form.noValidate = true; });
    await page.locator('#id_scheduled_time').fill('');
    await button(page, 'Save changes').tap();
    await errorBeside(page, '#id_scheduled_time', 'This field is required.');

    await page.locator('#id_scheduled_time').fill('18:45');
    await releaseProdCSP(page);
    await button(page, 'Save changes').tap();
    await page.waitForURL(`**${planned}`);
    await expect(page.locator('main h2').first()).toContainText('18:45');
  });

  test('record a result: nothing folded can block it unseen', async ({ page }) => {
    const planned = await schedule(page, 730);
    await page.goto(`${planned}convert/`);
    await looksRight(page);
    await aboveTheFold(
      page, page.locator('#id_best_of'), details(page).locator('summary'), button(page, 'Save match'),
    );
    await expect(page.locator('[data-details-summary]')).toHaveText(/^Casual · .+ 20:30$/);

    await details(page).locator('summary').tap();
    await page.locator('#id_date_played').fill('');
    await details(page).locator('summary').tap();
    await expect(page.locator('#id_date_played')).toBeHidden();
    await button(page, 'Save match').tap();
    await expect(page.locator('#id_date_played')).toBeFocused();
    await expect(page.locator('[data-details-summary]')).toHaveText('Casual · no date yet');
    expect(new URL(page.url()).pathname).toBe(`${planned}convert/`);

    await page.locator('#id_date_played').fill('2024-01-06T12:00');
    await expect(page.locator('[data-details-summary]')).toHaveText('Casual · Sat 6 Jan 2024 12:00');
    await releaseProdCSP(page);
    await button(page, 'Save match').tap();
    await page.waitForURL(/\/pingpong\/matches\/\d+\/$/);
    // The fixture now leads to the match.
    await page.goto(planned);
    await expect(page.getByText('Recorded. Waiting for both sides to agree.')).toBeVisible();
    await expect(page.locator('main').getByRole('link', { name: 'See the match' })).toBeVisible();
    await looksRight(page);
  });

  test('type scores: an impossible one, the next game, then back to the match', async ({ page }) => {
    const match = await convert(page, await schedule(page, 740));
    await page.goto(`${match}add-game/`);
    await looksRight(page);
    const [one, two] = [page.locator('#id_team1_score'), page.locator('#id_team2_score')];
    const next = button(page, 'Save and add the next game');
    await aboveTheFold(page, one, two, next);
    for (const input of [one, two]) {
      await expect(input).toHaveAttribute('inputmode', 'numeric');
      await expect(input).toHaveValue('');
      expect((await input.boundingBox()).height).toBeGreaterThanOrEqual(72);
      expect(await input.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(32);
    }

    await one.fill('11');
    await two.fill('10');
    await next.tap();
    await errorBeside(page, '#id_team1_score', 'At 10-all or beyond, you must win by 2 points!');
    await expect(one).toHaveValue('11');
    await looksRight(page);

    await two.fill('7');
    await releaseProdCSP(page);
    await next.tap();
    await expect(page.getByRole('heading', { name: 'Game 2' })).toBeVisible();
    await one.fill('0');
    await two.fill('11');
    await button(page, 'Save and go to the match').tap();
    await page.waitForURL(`**${match}`);
  });

  test('doubles: four people, two pairs, and the buttons still fit', async ({ page }) => {
    const planned = await plannedDoubles(page);
    await page.goto(planned);
    await looksRight(page);
    await expect(page.locator('[data-sides] a')).toHaveCount(4);
    await expect(page.locator('[data-win-chance]')).toContainText('Your side');

    await page.goto(`${planned}convert/`);
    await looksRight(page);
    await expect(page.locator('main').getByText('Doubles', { exact: true })).toBeVisible();
    await aboveTheFold(page, button(page, 'Save match'));

    const match = await convert(page, planned);
    await page.goto(`${match}add-game/`);
    await looksRight(page);
    await aboveTheFold(
      page, page.locator('#id_team1_score'), page.locator('#id_team2_score'),
      button(page, 'Save and add the next game'),
    );
  });
}

module.exports = {
  schedulingCases, schedule, convert, plannedDoubles, errorBeside, button, details,
  dayFromNow, CALENDAR_AUTH, OPPONENT, SCHEDULE,
};
