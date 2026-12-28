const { test } = require('@playwright/test');
const cupPlayerFormsCases = require('./cup-player-forms-cases');

cupPlayerFormsCases(test, { theme: 'light', js: false });
