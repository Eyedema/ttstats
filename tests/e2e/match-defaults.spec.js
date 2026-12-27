const { test, expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

/**
 * KAN-129: the new-match form opens on the last match's settings. After a
 * doubles match players 3 and 4 are filled in, and choosing "Single" hides
 * them. Hidden, they must not be sent: the server refuses a singles match
 * with a player 3, over a field nobody can see.
 */
const sent = (page) => page.evaluate(() => {
  const form = document.getElementById('id_is_double').form;
  return Object.fromEntries(new FormData(form));
});

test.beforeEach(async ({ page }) => {
  await applyProdCSP(page);
  // With mode=games the date is filled in: htmx holds back the live validation
  // of a form that still has a blank required field.
  await page.goto('/pingpong/matches/add/?mode=games');
});

test('the last opponent is shown as chosen', async ({ page }) => {
  const { player2 } = await sent(page);
  expect(player2).toMatch(/^\d+$/);
  const name = await page.locator(`#id_player2 option[value="${player2}"]`).textContent();
  await expect(page.locator('#id_player2 + .ts-wrapper .item')).toHaveText(name.trim());
});

test('switching to singles does not send the hidden players', async ({ page }) => {
  await page.locator('#id_is_double').selectOption('True');
  const picked = await page.evaluate(() => {
    const taken = [document.getElementById('id_player2').value];
    return ['id_player3', 'id_player4'].map((id) => {
      const { tomselect } = document.getElementById(id);
      const value = Object.keys(tomselect.options).find((v) => v && !taken.includes(v));
      taken.push(value);
      tomselect.setValue(value);
      return value;
    });
  });
  expect(await sent(page)).toMatchObject({ player3: picked[0], player4: picked[1] });

  const checked = page.waitForResponse((r) => r.url().includes('/validate/')
    && (r.request().postData() || '').includes('is_double=False'));
  await page.locator('#id_is_double').selectOption('False');
  const body = await sent(page);
  expect(body).not.toHaveProperty('player3');
  expect(body).not.toHaveProperty('player4');
  expect(await (await checked).text()).not.toContain('Only two players');

  // Back to doubles: still chosen, and sent again.
  await page.locator('#id_is_double').selectOption('True');
  expect(await sent(page)).toMatchObject({ player3: picked[0], player4: picked[1] });
});
