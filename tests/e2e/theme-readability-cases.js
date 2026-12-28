const { test, expect } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

/**
 * KAN-171: the notification settings and the opponent picker follow the theme.
 * Both had hardcoded light colours, so in dark mode -- the base theme -- the
 * cards were white under near-white text. Shared by theme-readability.spec.js
 * (light) and theme-readability.dark.spec.js.
 */

const PUSH_STATES = ['on', 'off', 'denied', 'ios-install', 'unsupported', 'unconfigured'];

/** A palette token as the `rgb(r, g, b)` string getComputedStyle reports. */
async function token(page, name) {
  const triple = await page.evaluate(
    (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim(),
    name,
  );
  return `rgb(${triple.split(/\s+/).join(', ')})`;
}

/** Every visible text under `selector`: how many, and those below 4.5:1.
 *  `skip`: a selector for text that is not measured. */
function lowContrast(page, selector, skip = 'script, style') {
  return page.evaluate(([sel, skipped]) => {
    const parse = (c) => {
      const [r, g, b, a = 1] = c.match(/[\d.]+/g).map(Number);
      return { rgb: [r, g, b], a };
    };
    const over = (top, under) => top.rgb.map((v, i) => v * top.a + under[i] * (1 - top.a));
    const background = (el) => {
      const layers = [];
      for (let e = el; e; e = e.parentElement) {
        const layer = parse(getComputedStyle(e).backgroundColor);
        layers.push(layer);
        if (layer.a === 1) break;
      }
      return layers.reverse().reduce((under, layer) => over(layer, under), [255, 255, 255]);
    };
    const luminance = (rgb) => rgb
      .map((v) => v / 255)
      .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
      .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);

    const root = document.querySelector(sel);
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const bad = [];
    let checked = 0;
    while (walker.nextNode()) {
      const text = walker.currentNode.textContent.trim();
      const el = walker.currentNode.parentElement;
      if (!text || !el.getClientRects().length || el.closest(skipped)) continue;
      checked += 1;
      const bg = background(el);
      const fg = over(parse(getComputedStyle(el).color), bg);
      const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
      const ratio = (hi + 0.05) / (lo + 0.05);
      if (ratio < 4.5) bad.push(`${ratio.toFixed(2)} "${text.slice(0, 40)}"`);
    }
    return { checked, bad };
  }, [selector, skip]);
}

function themeReadabilityCases(scheme) {
  test.beforeEach(async ({ page }) => {
    await applyProdCSP(page);
  });

  test.describe('notification settings', () => {
    test.beforeEach(async ({ page }) => {
      await page.goto('/pingpong/notifications/');
      // push.js reveals one state when it is done; forcing one before that
      // would race it.
      await expect(page.locator('[data-push-state]:not(.hidden)')).toHaveCount(1);
    });

    test('the theme under test reached the page', async ({ page }) => {
      expect(await page.evaluate((s) => matchMedia(`(prefers-color-scheme: ${s})`).matches, scheme))
        .toBe(true);
    });

    test('cards use the theme surface and text colours', async ({ page }) => {
      const panel = page.locator('[data-push-panel]');
      await expect(panel).toHaveCSS('background-color', await token(page, '--court-raised'));
      await expect(panel.getByRole('heading')).toHaveCSS('color', await token(page, '--bone'));
      const form = page.locator('main form').filter({ hasText: 'What to send' });
      await expect(form).toHaveCSS('background-color', await token(page, '--court-raised'));
      await expect(form.locator('label').first()).toHaveCSS('color', await token(page, '--bone'));
    });

    for (const state of PUSH_STATES) {
      test(`all text is readable in the "${state}" state`, async ({ page }) => {
        await page.evaluate((name) => {
          document.querySelectorAll('[data-push-state]').forEach((el) => {
            el.classList.toggle('hidden', el.dataset.pushState !== name);
          });
        }, state);
        await expect(page.locator(`[data-push-state="${state}"]`)).toBeVisible();

        const { checked, bad } = await lowContrast(page, 'main');
        expect(checked).toBeGreaterThan(8);
        expect(bad).toEqual([]);

        // An {% icon %} without a size fills the card and pushes the text out.
        for (const icon of await page.locator('main svg:visible').all()) {
          expect((await icon.boundingBox()).width).toBeLessThanOrEqual(24);
        }
        const spill = await page.locator('[data-push-panel]')
          .evaluate((el) => el.scrollWidth - el.clientWidth);
        expect(spill).toBe(0);
      });
    }

    test('controls are big enough and nothing scrolls sideways', async ({ page }) => {
      for (const label of await page.locator('main form label').all()) {
        expect((await label.boundingBox()).height).toBeGreaterThanOrEqual(44);
      }
      const { scroll, client } = await page.evaluate(() => ({
        scroll: document.documentElement.scrollWidth,
        client: document.documentElement.clientWidth,
      }));
      expect(scroll).toBeLessThanOrEqual(client);
    });
  });

  test.describe('opponent picker', () => {
    let wrapper;
    let control;
    let dropdown;

    test.beforeEach(async ({ page }) => {
      await page.goto('/pingpong/matches/add/?mode=games');
      wrapper = page.locator('#id_player2 + .ts-wrapper');
      control = wrapper.locator('.ts-control');
      dropdown = wrapper.locator('.ts-dropdown');
      await expect(control).toBeVisible();
    });

    test('closed, it matches the fields next to it', async ({ page }) => {
      const field = page.locator('#id_best_of'); // the location is folded away (KAN-178)
      for (const property of ['background-color', 'color', 'border-top-color', 'border-top-width', 'font-size']) {
        const value = await field.evaluate((el, p) => getComputedStyle(el).getPropertyValue(p), property);
        await expect(control).toHaveCSS(property, value);
      }
      await expect(control).toHaveCSS('border-radius', '0px');
      await expect(control).toHaveCSS('background-image', 'none');
      expect((await control.boundingBox()).height).toBe((await field.boundingBox()).height);
    });

    test('open, the list uses the theme colours', async ({ page }) => {
      await control.tap();
      await expect(dropdown).toBeVisible();

      await expect(control).toHaveCSS('background-color', await token(page, '--court-raised'));
      // The focus ring is the app's red one, not Bootstrap's blue glow.
      await expect.poll(() => control.evaluate((el) => getComputedStyle(el).boxShadow))
        .toContain(await token(page, '--paddle'));
      await expect(dropdown).toHaveCSS('background-color', await token(page, '--court-overlay'));
      await expect(dropdown).toHaveCSS('border-radius', '0px');

      const option = dropdown.locator('.option:not(.selected):not(.active)').first();
      await expect(option).toHaveCSS('color', await token(page, '--bone'));
      expect((await option.boundingBox()).height).toBeGreaterThanOrEqual(44);
      // Selected is told by weight and a bar, not by colour alone.
      const selected = dropdown.locator('.option.selected');
      await expect(selected).toHaveCSS('font-weight', '800');
      expect((await lowContrast(page, '#id_player2 + .ts-wrapper')).bad).toEqual([]);
    });

    test('searched and empty, it stays readable', async ({ page }) => {
      await control.tap();
      const input = control.locator('input');
      await input.fill('E2E');
      await expect(dropdown.locator('.highlight').first()).toBeVisible();
      await expect(input).toHaveCSS('color', await token(page, '--bone'));
      expect((await lowContrast(page, '#id_player2 + .ts-wrapper')).bad).toEqual([]);

      await input.fill('zzzz');
      const empty = dropdown.locator('.no-results');
      await expect(empty).toBeVisible();
      await expect(empty).toHaveCSS('color', await token(page, '--bone-muted'));
      expect((await lowContrast(page, '#id_player2 + .ts-wrapper')).bad).toEqual([]);
    });

    test('disabled and in error, it still follows the theme', async ({ page }) => {
      await page.evaluate(() => document.getElementById('id_player2').tomselect.disable());
      await expect(control).toHaveCSS('background-color', await token(page, '--court'));
      expect((await lowContrast(page, '#id_player2 + .ts-wrapper')).bad).toEqual([]);

      await page.evaluate(() => {
        const { tomselect } = document.getElementById('id_player2');
        tomselect.enable();
        tomselect.wrapper.parentElement.classList.add('field-error');
      });
      await expect(control).toHaveCSS('border-top-color', await token(page, '--paddle'));
    });
  });
}

module.exports = { themeReadabilityCases, lowContrast };
