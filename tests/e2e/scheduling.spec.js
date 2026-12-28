const { test } = require('@playwright/test');
const { schedulingCases } = require('./scheduling-cases');

schedulingCases(test, 'light');
