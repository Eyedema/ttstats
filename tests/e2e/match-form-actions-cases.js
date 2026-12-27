const { test, expect } = require('@playwright/test');

/**
 * The ways to save the "new match" form. They used to share one row, which was
 * wider than the card on a desktop and pushed Cancel out of its left edge --
 * invisible to a scrollWidth check, because overflow to the left never scrolls.
 * So: measure every button against the form that holds it.
 */
const OPTIONS = ['Start match', 'Score live', 'Score live with a shared link', 'Create match'];

function defineMatchFormActionCases(widths) {
  for (const query of ['?mode=games', '']) {
    for (const width of widths) {
      test(`every action fits inside the form (${query || 'plain'}, ${width}px)`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        await page.goto(`/pingpong/matches/add/${query}`);
        const actions = page.getByTestId('match-form-actions');
        const form = await page.locator('form', { has: actions }).boundingBox();
        const controls = actions.locator('button, a');
        await expect(controls).toHaveCount(OPTIONS.length + 1); // + Cancel
        for (const control of await controls.all()) {
          const box = await control.boundingBox();
          const name = (await control.innerText()).trim();
          expect(box.x, `${name}: left edge`).toBeGreaterThanOrEqual(form.x - 1);
          expect(box.x + box.width, `${name}: right edge`).toBeLessThanOrEqual(form.x + form.width + 1);
        }
      });
    }
  }

  test('each way to record a match says what it does', async ({ page }) => {
    await page.goto('/pingpong/matches/add/?mode=games');
    for (const name of OPTIONS) {
      const button = page.getByRole('button', { name, exact: true });
      await expect(button).toBeVisible();
      await expect(button).toHaveAccessibleDescription(/\w+ \w+/);
    }
  });

  test('doubles offers only what works for doubles', async ({ page }) => {
    await page.goto('/pingpong/matches/add/?mode=games');
    await page.locator('#id_is_double').selectOption('True');
    for (const name of ['Score live', 'Score live with a shared link']) {
      await expect(page.getByRole('button', { name, exact: true })).toBeHidden();
    }
    for (const name of ['Start match', 'Create match']) {
      await expect(page.getByRole('button', { name, exact: true })).toBeVisible();
    }
    await expect(page.locator('#action-help-live')).toBeHidden();
    await expect(page.locator('#action-help-shared')).toBeHidden();
  });
}

module.exports = { defineMatchFormActionCases };
