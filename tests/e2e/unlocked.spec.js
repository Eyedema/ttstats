const { test } = require('@playwright/test');
const { applyProdCSP } = require('./helpers');

test.beforeEach(async ({ page }) => applyProdCSP(page));

require('./unlocked-cases')(test);
