const path = require('path');
const { expect } = require('@playwright/test');
const { applyProdCSP, releaseProdCSP, openPlayerByName } = require('./helpers');
const { lowContrast } = require('./theme-readability-cases');

/**
 * The cup form and the player form (KAN-184) on a phone, in one theme or
 * without JavaScript. Light runs from cup-player-forms.spec.js.
 *
 * The clubs flag is off here, so an open cup would show up in cups.spec.js:
 * the cups saved are private, between two guests, and made by the history user,
 * whose Cups page nothing reads. The open cup's POST is caught on its way out.
 * The players added sort last in every list.
 */
const NEW_CUP = '/pingpong/championships/create/';
const LONG = 'Bartholomew Featherstonehaugh Memorial Winter Invitational';

const day = (n) => new Date(Date.now() + n * 864e5).toISOString().slice(0, 10);

module.exports = function cupPlayerFormsCases(test, { theme, js = true }) {
  test.use({ storageState: path.join(__dirname, '.auth', 'history.json') });

  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  const picker = (page) => page.locator('#private-participants-section');
  const save = (page, name) => page.getByRole('button', { name });

  /** Tap the submit button clear of the fixed tab bar. */
  async function submit(page, name) {
    await save(page, name).evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await save(page, name).tap();
  }

  /** Tick a player, clear of the tab bar and inside the scrolling list. */
  async function pick(page, name) {
    const box = page.getByLabel(name);
    await box.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await box.check();
  }

  async function expectGoodForm(page) {
    const { spill, small, zoom } = await page.evaluate(() => {
      const width = document.documentElement.clientWidth;
      const shown = (selector) => [...document.querySelectorAll(selector)]
        .filter((el) => el.getClientRects().length && el.type !== 'hidden');
      const label = (el) => `${el.tagName} ${el.name || el.textContent.trim().slice(0, 30)}`;
      return {
        spill: [
          document.documentElement.scrollWidth - width,
          shown('main *:not(.sr-only, option)')
            .filter((el) => el.getBoundingClientRect().right > width + 0.5).map(label),
        ],
        // A checkbox is as big as the label around it.
        small: shown('main a, main button, main summary, main select, main textarea, main input')
          .map((el) => (el.type === 'checkbox' ? el.closest('label') : el))
          .filter((el) => el.getBoundingClientRect().height < 44).map(label),
        zoom: shown('main input, main select, main textarea')
          .filter((el) => parseFloat(getComputedStyle(el).fontSize) < 16).map(label),
      };
    });
    expect(spill).toEqual([0, []]);
    expect(small).toEqual([]);
    expect(zoom).toEqual([]);
    // Not measured: the app's red, 3.8:1 everywhere, and a tile's initial.
    // Again if need be: a button's background fades in for 100ms on load.
    await expect(async () => {
      const { checked, bad } = await lowContrast(
        page, 'main', 'script, style, option, .text-destructive, .hue-fill, .sr-only',
      );
      expect(checked).toBeGreaterThan(5);
      expect(bad).toEqual([]);
    }).toPass({ timeout: 2000 });
  }

  /** Is the point in the middle of `locator` really it, and not something else? */
  async function expectOnScreen(locator) {
    await expect(locator).toBeVisible();
    await locator.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await expect(locator).toBeInViewport();
  }

  test('new cup: it renders, and the checkbox chooses what is asked', async ({ page }) => {
    await page.goto(NEW_CUP);
    if (js) {
      expect(await page.evaluate((t) => matchMedia(`(prefers-color-scheme: ${t})`).matches, theme))
        .toBe(true);
    }
    await expect(page).toHaveTitle('New cup - TTStats');
    await expect(page.locator('#id_registration_deadline')).toBeVisible();
    await expect(picker(page)).toBeHidden();
    await expect(page.locator('#id_location')).toBeHidden();
    await expectGoodForm(page);

    await page.getByLabel('Open to the whole club').uncheck();
    await expect(page.locator('#id_registration_deadline')).toBeHidden();
    await expect(picker(page)).toBeVisible();
    await expectGoodForm(page);

    await page.locator('[data-cup-details] summary').evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await page.locator('[data-cup-details] summary').tap();
    await expect(page.locator('#id_location')).toBeVisible();
    await expect(page.locator('#id_description')).toBeVisible();
    await expectGoodForm(page);
  });

  if (js) {
    test('the format swaps the players, more than once, and keeps what was typed', async ({ page }) => {
      await page.goto(NEW_CUP);
      await page.locator('#id_name').fill(LONG);
      const boxes = picker(page).getByRole('checkbox');
      const format = page.getByLabel('Format');

      // While the cup is open the swapped part stays hidden.
      await format.selectOption('doubles');
      await expect(picker(page)).toContainText('enter themselves with a partner');
      await expect(picker(page)).toBeHidden();
      await page.getByLabel('Open to the whole club').uncheck();
      await expect(picker(page)).toBeVisible();
      await expect(boxes).toHaveCount(0);

      await format.selectOption('singles');
      await expect(page.getByLabel('Bruno Keller')).toBeVisible();
      await format.selectOption('doubles');
      await expect(boxes).toHaveCount(0);
      await expect(page.locator('#id_name')).toHaveValue(LONG);
      await expect(picker(page)).toHaveCount(1);
      await expectGoodForm(page);
    });
  }

  test('an open cup without a deadline: the error is beside the date', async ({ page }) => {
    await page.goto(NEW_CUP);
    await page.locator('#id_name').fill(LONG);
    await page.locator('#id_start_date').fill(day(7));
    await submit(page, 'Create cup');
    const error = page.locator('.field-error').filter({ has: page.locator('#id_registration_deadline') });
    await expect(error).toContainText('Registration deadline is required for public championships');
    await expectOnScreen(error);
    await expect(page.locator('#id_name')).toHaveValue(LONG);
    await expectGoodForm(page);
  });

  test('a private cup refused for its deadline shows the deadline', async ({ page }) => {
    await page.goto(NEW_CUP);
    await page.locator('#id_name').fill(LONG);
    await page.locator('#id_start_date').fill(day(7));
    await page.locator('#id_registration_deadline').fill(day(9));
    await page.getByLabel('Open to the whole club').uncheck();
    await submit(page, 'Create cup');
    await expectOnScreen(page.getByText('Registration deadline must be before championship start date'));
    await expectOnScreen(page.locator('#id_registration_deadline'));
    await expect(picker(page)).toBeVisible();
  });

  test('an open cup posts what was filled in', async ({ page }) => {
    await page.goto(NEW_CUP);
    await page.locator('#id_name').fill(LONG);
    await page.locator('#id_start_date').fill(day(14));
    await page.locator('#id_registration_deadline').fill(day(7));
    let sent;
    await page.route(`**${NEW_CUP}`, async (route) => {
      if (route.request().method() !== 'POST') return route.fallback();
      sent = new URLSearchParams(route.request().postData());
      return route.fulfill({ contentType: 'text/html', body: '<p>caught</p>' });
    });
    await submit(page, 'Create cup');
    await expect(page.getByText('caught')).toBeVisible();
    sent.delete('csrfmiddlewaretoken');
    expect(Object.fromEntries(sent)).toEqual({
      name: LONG, championship_type: 'singles', max_participants: '8', is_public: 'on',
      start_date: day(14), registration_deadline: day(7), location: '', description: '',
    });
  });

  test('a private cup: refused with one player, saved with two, then edited', async ({ page }) => {
    const name = `Guests Only ${theme}${js ? '' : ' no js'}`;
    await page.goto(NEW_CUP);
    await page.locator('#id_name').fill(name);
    await page.locator('#id_start_date').fill(day(7));
    await page.getByLabel('Open to the whole club').uncheck();
    await pick(page, 'Bruno Keller');
    await submit(page, 'Create cup');
    const refused = picker(page).getByText('must have at least 2 participants');
    await expectOnScreen(refused);
    await expect(page.getByLabel('Bruno Keller')).toBeChecked();
    await expectGoodForm(page);

    // What follows posts and redirects, which the CSP route cannot carry. And
    // without script WebKit may swallow the first tap after a POST's page
    // transition, so that run starts again from a plain load.
    await releaseProdCSP(page);
    if (!js) {
      await page.goto(NEW_CUP);
      await page.locator('#id_name').fill(name);
      await page.locator('#id_start_date').fill(day(7));
      await page.getByLabel('Open to the whole club').uncheck();
      await pick(page, 'Bruno Keller');
    }
    await pick(page, 'Chiara Lombardi');
    await submit(page, 'Create cup');
    await page.waitForURL(/\/championships\/\d+\/$/);
    await expect(page.getByRole('heading', { level: 1, name })).toBeVisible();
    // Who is in it is not asserted: see KAN-184, a private cup is saved
    // without the players picked (Championship.is_registration_open).

    const cup = page.url();
    await applyProdCSP(page);
    await page.goto(`${cup}edit/`);
    await expect(page).toHaveTitle('Edit cup - TTStats');
    await expect(page.locator('#id_name')).toHaveValue(name);
    await expect(page.locator('#id_status')).toHaveValue('scheduled');
    await expectGoodForm(page);

    await page.locator('#id_name').fill('   ');
    await submit(page, 'Save changes');
    await expectOnScreen(page.locator('.field-error').getByText('This field is required.'));

    await page.goto(`${cup}edit/`);
    await releaseProdCSP(page);
    await page.locator('#id_name').fill(`${name}, renamed`);
    await page.locator('#id_description').fill('Bring your own bat');
    await submit(page, 'Save changes');
    await page.waitForURL(cup);
    await expect(page.getByRole('heading', { level: 1, name: `${name}, renamed` })).toBeVisible();
    await expect(page.locator('main')).toContainText('Bring your own bat');
  });

  test('add a player: refused without a name, then saved', async ({ page }) => {
    const name = `Zz Guest ${theme}${js ? '' : ' no js'}`;
    await page.goto('/pingpong/players/add/');
    await expect(page).toHaveTitle('New player - TTStats');
    await expectGoodForm(page);
    await page.locator('#id_name').fill('   ');
    await page.locator('#id_nickname').fill('Zz');
    await submit(page, 'Add player');
    await expectOnScreen(page.locator('.field-error').getByText('This field is required.'));
    await expect(page.locator('#id_nickname')).toHaveValue('Zz');
    await expectGoodForm(page);

    await page.goto('/pingpong/players/add/');
    await releaseProdCSP(page);
    await page.locator('#id_name').fill(name);
    await submit(page, 'Add player');
    await page.waitForURL(/\/players\/$/);
    await expect(page.getByRole('alert').filter({ hasText: name })).toBeVisible();
  });

  test('edit your player: the notes are saved, and put back', async ({ page }) => {
    const player = await openPlayerByName(page, 'E2E History');
    const main = page.locator('main');
    for (const notes of ['Strong forehand, weak on long serves', '']) {
      await applyProdCSP(page);
      await page.goto(`${player}edit/`);
      await expect(page).toHaveTitle('Edit E2E History - TTStats');
      await expectGoodForm(page);
      await releaseProdCSP(page);
      await page.locator('#id_notes').fill(notes);
      await submit(page, 'Save changes');
      await page.waitForURL(new RegExp(`${player}$`));
      if (notes) await expect(main).toContainText(notes);
      else await expect(main).not.toContainText('Strong forehand');
    }
  });
};
