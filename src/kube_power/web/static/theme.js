// The theme chosen on this device, before the page is drawn.
try { const theme = localStorage.getItem("kp-theme"); if (theme) document.documentElement.dataset.theme = theme; } catch (e) {}
