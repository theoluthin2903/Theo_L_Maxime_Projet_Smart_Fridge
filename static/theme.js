// Chargé dans <head>, avant l'affichage, pour éviter un flash de thème clair.
(function () {
    var stored = localStorage.getItem('theme');
    var prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    if ((stored || (prefersDark ? 'dark' : 'light')) === 'dark') {
        document.documentElement.classList.add('dark');
    }
})();
