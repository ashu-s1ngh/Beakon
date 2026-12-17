// Runs before the page draws, so a chosen theme shows from the first frame. The theme button in app.js changes it.
(() => {
    'use strict';
    try {
        const theme = localStorage.getItem('leadsense_theme');
        if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme;
    } catch {
        // storage can be off; the page then follows the device
    }
})();
