const { test } = require('@playwright/test');
const playerListCases = require('./player-list-cases');

playerListCases(test, { js: false });
