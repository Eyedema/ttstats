const { test } = require('@playwright/test');
const playerPageCases = require('./player-page-cases');

// Everything but the chart reads with scripting off.
playerPageCases(test, { js: false });
