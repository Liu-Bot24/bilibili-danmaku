(() => {
    const menu = document.querySelector('.plugin-nav');
    if (!menu) return;
    const summary = menu.querySelector('summary');
    const hover = window.matchMedia('(hover: hover) and (pointer: fine)');
    let closeTimer;
    menu.addEventListener('pointerenter', () => {
        clearTimeout(closeTimer);
        if (hover.matches) menu.open = true;
    });
    menu.addEventListener('pointerleave', () => {
        if (hover.matches) closeTimer = setTimeout(() => {
            if (!menu.contains(document.activeElement)) menu.open = false;
        }, 100);
    });
    summary.addEventListener('click', event => {
        // Hover already opened it; keep mouse clicks from immediately closing it.
        // Keyboard and touch retain the native details toggle.
        if (hover.matches && event.detail > 0) {
            event.preventDefault();
            menu.open = true;
        }
    });
    menu.addEventListener('focusout', event => {
        if (!menu.contains(event.relatedTarget)) menu.open = false;
    });
    document.addEventListener('click', event => {
        if (!menu.contains(event.target)) menu.open = false;
    });
    menu.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            menu.open = false;
            summary.focus();
            event.preventDefault();
        }
    });
})();
