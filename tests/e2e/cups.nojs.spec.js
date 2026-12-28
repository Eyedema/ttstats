const { test } = require('@playwright/test');
const cupsCases = require('./cups-cases');

// Registering, leaving, the filters and the folded rounds all work with
// scripting off.
cupsCases(test, { js: false });
