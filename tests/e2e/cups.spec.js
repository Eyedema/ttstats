const { test } = require('@playwright/test');
const cupsCases = require('./cups-cases');

cupsCases(test);
