const { test } = require('@playwright/test');

require('./calendar-cases').calendarCases(test, 'dark');
