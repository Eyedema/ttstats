const { test, expect } = require('@playwright/test');
const { applyProdCSP, releaseProdCSP, createGamesMatch } = require('./helpers');

/**
 * KAN-178: the new-match form on a phone. The opponent, the format and one red
 * button come first; the rest is folded into a line saying what it holds.
 * Shared by match-form.spec.js (light) and match-form.dark.spec.js.
 */
const FROM_PLAY = '/pingpong/matches/add/?mode=games';
const details = (page) => page.locator('[data-match-details]');
const summary = (page) => page.locator('[data-details-summary]');
const button = (page, name) => page.getByRole('button', { name, exact: true });

/** The bottom of what a thumb can reach: the top of the fixed tab bar. */
async function fold(page) {
  return (await page.locator('.vt-tab-bar').boundingBox()).y;
}

function defineMatchFormCases() {
  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  for (const [link, main] of [[/Record a match/, 'Start match'], [/Score a game live/, 'Score live']]) {
    test(`from Play, "${main}" and what it needs are above the fold`, async ({ page }) => {
      await page.goto('/pingpong/play/');
      await page.getByRole('link', { name: link }).tap();
      await expect(details(page)).toBeVisible();
      await expect(details(page)).not.toHaveAttribute('open');
      const bottom = await fold(page);
      for (const control of [
        page.locator('#id_player2 + .ts-wrapper .ts-control'),
        page.locator('#id_is_double'), page.locator('#id_best_of'),
        details(page).locator('summary'), button(page, main),
      ]) {
        const box = await control.boundingBox();
        expect(box.y).toBeGreaterThan(0);
        expect(box.y + box.height).toBeLessThanOrEqual(bottom);
        expect(box.height).toBeGreaterThanOrEqual(44);
      }
      await expect(button(page, main)).toHaveClass(/btn-paddle/);
      await expect(page.locator('main .btn-paddle')).toHaveCount(1);
      expect(await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      )).toBe(0);
    });
  }

  test('the summary follows its fields', async ({ page }) => {
    await page.goto(FROM_PLAY);
    await expect(summary(page)).toHaveText(/^\w+ · today \d\d:\d\d( · .+)?$/);
    // The script writes exactly what the server did.
    const rendered = await (await page.request.get(FROM_PLAY)).text();
    const written = rendered.match(/data-details-summary>([^<]*)</)[1];
    expect((await summary(page).innerText()).replace(/\d\d:\d\d/, '')).toBe(written.replace(/\d\d:\d\d/, ''));

    await details(page).locator('summary').tap();
    await page.locator('#id_match_type').selectOption('tournament');
    await page.locator('#id_date_played').fill('2024-01-06T12:05');
    await page.locator('#id_notes').fill('Decider');
    await expect(summary(page)).toHaveText(/^Tournament · Sat 6 Jan 2024 12:05 · (.+ · )?with notes$/);
    await page.locator('#id_date_played').fill('');
    await expect(summary(page)).toHaveText(/no date yet/);
  });

  test('a missing date opens the section instead of failing in silence', async ({ page }) => {
    await page.goto(FROM_PLAY);
    await details(page).locator('summary').tap();
    await page.locator('#id_date_played').fill('');
    await details(page).locator('summary').tap();
    await expect(page.locator('#id_date_played')).toBeHidden();

    await button(page, 'Start match').tap();
    await expect(details(page)).toHaveAttribute('open', '');
    await expect(page.locator('#id_date_played')).toBeFocused();
    expect(new URL(page.url()).pathname).toBe('/pingpong/matches/add/');
  });

  test('a date the server refuses comes back open, with the reason', async ({ page }) => {
    await page.goto(FROM_PLAY);
    await page.evaluate(() => {
      const date = document.getElementById('id_date_played');
      date.type = 'text';
      date.value = 'nonsense';
    });
    await button(page, 'Start match').tap();
    await expect(page.getByText('Enter a valid date/time.')).toBeVisible();
    await expect(details(page)).toHaveAttribute('open', '');
  });

  test('doubles asks for four players and hides what is singles only', async ({ page }) => {
    await page.goto('/pingpong/matches/add/?live=1');
    const label = page.locator('#id_player2-ts-label'); // Tom Select renames it
    await expect(label).toHaveText(/Opponent/, { useInnerText: true });
    await expect(page.locator('[data-doubles-players]')).toBeHidden();

    await page.locator('#id_is_double').selectOption('True');
    await expect(label).toHaveText(/Partner/, { useInnerText: true });
    await expect(page.locator('#id_player3 + .ts-wrapper')).toBeVisible();
    await expect(page.locator('#id_player4 + .ts-wrapper')).toBeVisible();
    await expect(page.getByTestId('lobby-open-to-club')).toBeHidden();
    // The hidden "Score live" is not what Enter presses: the red one is.
    await expect(button(page, 'Start match')).toHaveClass(/btn-paddle/);
    const pressed = await page.evaluate(() => new Promise((resolve) => {
      const form = document.getElementById('id_is_double').form;
      form.addEventListener('submit', (e) => { e.preventDefault(); resolve(e.submitter.name); });
      form.noValidate = true;
      [...form.querySelectorAll('button[type=submit]')].find((b) => !b.disabled).click();
    }));
    expect(pressed).toBe('start_games');
  });

  test('a match in progress: players are named, the rest can be edited', async ({ page }) => {
    const match = await createGamesMatch(page);
    await page.goto(`/pingpong/matches/${match.pk}/edit/`);
    await expect(page.getByText('E2E Player vs E2E Chaos')).toBeVisible();
    await expect(summary(page)).toHaveText('Casual · Sat 6 Jan 2024 12:00');
    await page.locator('#id_best_of').selectOption('7');
    await releaseProdCSP(page);
    await button(page, 'Save changes').tap();
    await page.waitForURL(new RegExp(`/matches/${match.pk}/$`));
    await page.goto(`/pingpong/matches/${match.pk}/edit/`);
    await expect(page.locator('#id_best_of')).toHaveValue('7');
  });
}

module.exports = { defineMatchFormCases, FROM_PLAY, details, summary, button };
