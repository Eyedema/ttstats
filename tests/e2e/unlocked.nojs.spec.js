const { test } = require('@playwright/test');

// Plain links and text: nothing here may need a script.
require('./unlocked-cases')(test);
