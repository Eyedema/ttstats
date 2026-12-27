const path = require('path');
const { expect } = require('@playwright/test');
const { E2E_PASSWORD, openMomentumMatch, releaseProdCSP } = require('./helpers');

/**
 * What a match unlocked (KAN-181), in one theme. Light runs from
 * unlocked.spec.js, dark and no-JS from its twins.
 *
 * The seeded momentum match is E2E Player's first win, in which E2E Momentum
 * took a game 11-0: both have something to show.
 */
const SEASONS_AUTH = path.join(__dirname, '.auth', 'seasons.json');

module.exports = function unlockedCases(test) {
  test('the match page shows what each player unlocked, one 44px link per row', async ({ page }) => {
    await openMomentumMatch(page);
    const section = page.locator('[data-unlocked]');
    await expect(section.getByRole('heading', { level: 2, name: 'Unlocked' })).toBeVisible();

    const mine = section.locator('[data-unlock]').filter({ hasText: 'E2E Player' });
    const theirs = section.locator('[data-unlock]').filter({ hasText: 'E2E Momentum' });
    await expect(mine.first()).toContainText('First Blood');
    await expect(mine.first()).toContainText('Win your first match');
    await expect(theirs).toContainText('Perfect Game');

    for (const row of await section.locator('[data-unlock]').all()) {
      await expect(row).toBeVisible();
      expect((await row.boundingBox()).height).toBeGreaterThanOrEqual(44);
      // The hue bar really is drawn, in the player's own colour.
      const bar = await row.locator('.hue-bar').evaluate((n) => ({
        height: n.getBoundingClientRect().height,
        colour: getComputedStyle(n).backgroundColor,
      }));
      expect(bar.height).toBeGreaterThan(20);
      expect(bar.colour).not.toBe('rgba(0, 0, 0, 0)');
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test("a row opens that player's achievements", async ({ page }) => {
    await openMomentumMatch(page);
    const row = page.locator('[data-unlock]').filter({ hasText: 'E2E Momentum' });
    await row.evaluate((n) => n.scrollIntoView({ block: 'center' }));
    await row.tap();
    await expect(page).toHaveURL(/\/players\/\d+\/#achievements$/);
    await expect(page.locator('main')).toContainText('E2E Momentum');
  });

  // E2E Reader has played one match, and won it. Not the seeded `e2e` user:
  // other specs finish matches for them, so their newest one varies.
  test.describe('Today', () => {
    test.use({ storageState: { cookies: [], origins: [] } });
    test('the "Play again" card names what your last match unlocked', async ({ page }) => {
      // WebKit cannot follow a redirect answered by the CSP route.
      await releaseProdCSP(page);
      await page.goto('/accounts/login/');
      await page.fill('input[name="username"]', 'e2e-reader');
      await page.fill('input[name="password"]', E2E_PASSWORD);
      await Promise.all([page.waitForURL(/\/pingpong\//), page.click('button[type="submit"]')]);
      const line = page.getByTestId('play-again').getByTestId('play-again-unlocked');
      await expect(line).toBeVisible();
      await expect(line).toHaveText('You unlocked First Blood and 2 more.');
    });
  });

  test.describe('a match that earned nothing', () => {
    test.use({ storageState: SEASONS_AUTH });
    test('has no section at all', async ({ page }) => {
      await page.goto('/pingpong/');
      const row = page.locator('main [data-match-row]').first();
      await page.goto(await row.getAttribute('href'));
      await expect(page.getByRole('heading', { name: 'Games' })).toBeVisible();
      await expect(page.locator('[data-unlocked]')).toHaveCount(0);
    });
  });
};
