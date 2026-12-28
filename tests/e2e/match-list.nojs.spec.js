const { test } = require('@playwright/test');
const matchListCases = require('./match-list-cases');

// Plain links and server-rendered pages: nothing here needs a script.
matchListCases(test);
