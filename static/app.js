// Scripts des pages. La CSP interdit les scripts et les attributs onclick/onsubmit
// écrits dans le HTML : tout est donc branché ici, selon les éléments présents.
(function () {
    'use strict';

    // ─── Thème, menu mobile et confirmations (toutes les pages) ─────────────

    function updateThemeIcon() {
        const icon = document.getElementById('theme-toggle-icon');
        if (icon) {
            icon.textContent = document.documentElement.classList.contains('dark') ? '🌙' : '☀️';
        }
    }

    function initLayout() {
        const themeButton = document.getElementById('theme-toggle');
        if (themeButton) {
            themeButton.addEventListener('click', () => {
                const isDark = document.documentElement.classList.toggle('dark');
                localStorage.setItem('theme', isDark ? 'dark' : 'light');
                updateThemeIcon();
            });
        }
        updateThemeIcon();

        const menu = document.getElementById('mobile-menu');
        const menuButton = document.getElementById('mobile-menu-toggle');
        if (menu && menuButton) {
            const setOpen = (opened) => {
                menu.classList.toggle('is-open', opened);
                menuButton.classList.toggle('is-open', opened);
                menuButton.setAttribute('aria-expanded', opened ? 'true' : 'false');
            };
            menuButton.addEventListener('click', () => setOpen(!menu.classList.contains('is-open')));
            menu.querySelectorAll('nav a').forEach((link) => {
                link.addEventListener('click', () => {
                    if (window.innerWidth < 768) setOpen(false);
                });
            });
        }

        // <form data-confirm="Question ?"> : demande une confirmation avant l'envoi.
        document.addEventListener('submit', (event) => {
            const question = event.target.dataset.confirm;
            if (question && !window.confirm(question)) event.preventDefault();
        });
    }

    // ─── Connexion et inscription ───────────────────────────────────────────

    function formatErrorMessage(detail) {
        const fallback = 'Une erreur est survenue.';
        if (!detail) return fallback;
        if (typeof detail === 'string') return detail;
        const first = Array.isArray(detail) ? detail[0] : detail;
        if (typeof first === 'string') return first;
        const message = first && (first.msg || first.message);
        return message ? String(message).replace(/^Value error, /, '') : fallback;
    }

    function initAuthForm(form, endpoint, messageBox, successText, redirectTo) {
        const submitButton = form.querySelector('button[type="submit"]');
        const initialLabel = submitButton.textContent;
        const showMessage = (text, kind) => {
            messageBox.textContent = text;
            messageBox.className = 'message message--' + kind;
        };

        form.addEventListener('submit', async (event) => {
            event.preventDefault();
            const payload = Object.fromEntries(new FormData(form).entries());
            const rememberMe = form.querySelector('#remember-me');
            if (rememberMe) {
                payload.remember_me = rememberMe.checked;
            } else if (payload.password && payload.password.length < 8) {
                showMessage('Le mot de passe doit contenir au moins 8 caractères.', 'error');
                return;
            }

            submitButton.disabled = true;
            submitButton.textContent = 'Chargement...';
            messageBox.className = 'message message--hidden';
            try {
                const response = await fetch(endpoint, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                    credentials: 'include',
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(formatErrorMessage(result.detail));

                if (result.message) {
                    // Inscription à confirmer par email : on reste sur la page.
                    showMessage(result.message, 'success');
                    form.reset();
                    return;
                }

                // Le jeton reste uniquement dans le cookie HttpOnly posé par le serveur :
                // il n'est jamais copié là où un script pourrait le lire.
                showMessage(successText, 'success');
                form.reset();
                window.location.href = redirectTo;
            } catch (error) {
                showMessage(error.message, 'error');
            } finally {
                submitButton.disabled = false;
                submitButton.textContent = initialLabel;
            }
        });
    }

    function initAuth() {
        const loginForm = document.getElementById('login-form');
        const registerForm = document.getElementById('register-form');
        if (!loginForm || !registerForm) return;

        document.querySelectorAll('.password-toggle').forEach((button) => {
            const target = document.getElementById(button.dataset.target);
            if (!target) return;
            button.addEventListener('click', () => {
                const show = target.type === 'password';
                target.type = show ? 'text' : 'password';
                button.textContent = show ? 'Masquer' : 'Voir';
            });
        });

        // Efface un jeton laissé par une ancienne version du site.
        localStorage.removeItem('smartfridge_token');
        sessionStorage.removeItem('smartfridge_token');
        const clearForms = () => [loginForm, registerForm].forEach((form) => form.reset());
        clearForms();
        window.addEventListener('pageshow', clearForms);

        initAuthForm(loginForm, '/auth/login', document.getElementById('login-message'),
            'Connexion réussie. Redirection...', '/');
        initAuthForm(registerForm, '/auth/register', document.getElementById('register-message'),
            'Compte créé avec succès. Redirection...', '/login');
    }

    // ─── Formulaires JSON simples (liens reçus par email) ───────────────────

    function initJsonForms() {
        const forms = document.querySelectorAll('form[data-json-form]');
        if (!forms.length) return;

        // Le jeton est après « # ». On le retire ensuite de la barre d'adresse.
        const token = new URLSearchParams(location.hash.slice(1)).get('token');
        if (token) history.replaceState(null, '', location.pathname);

        forms.forEach((form) => {
            const button = form.querySelector('button[type="submit"]');
            const messageBox = form.querySelector('.message');
            const showMessage = (text, kind) => {
                messageBox.textContent = text;
                messageBox.className = 'message message--' + kind;
            };
            const needsToken = 'withToken' in form.dataset;
            if (needsToken && !token) {
                showMessage('Lien incomplet. Rouvrez le lien reçu par email.', 'error');
                button.disabled = true;
                return;
            }

            form.addEventListener('submit', async (event) => {
                event.preventDefault();
                const payload = Object.fromEntries(new FormData(form).entries());
                if (needsToken) payload.token = token;
                button.disabled = true;
                try {
                    const response = await fetch(form.dataset.jsonForm, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(payload),
                    });
                    const result = await response.json().catch(() => ({}));
                    if (!response.ok) throw new Error(formatErrorMessage(result.detail));
                    showMessage(result.message, 'success');
                    form.reset();
                    // Un lien ne sert qu'une fois : le bouton reste alors désactivé.
                    button.disabled = needsToken;
                } catch (error) {
                    showMessage(error.message, 'error');
                    button.disabled = false;
                }
            });
        });
    }

    // ─── Frigo : la catégorie suit le produit choisi ────────────────────────

    function initFridge() {
        const product = document.getElementById('name');
        const category = document.getElementById('category');
        if (!product || !category || !product.options || !category.options) return;
        product.addEventListener('change', () => {
            const selected = product.options[product.selectedIndex];
            const value = selected ? selected.getAttribute('data-category') : '';
            if (value && Array.from(category.options).some((option) => option.value === value)) {
                category.value = value;
            }
        });
    }

    // ─── Recettes : préparation chargée à l'ouverture ───────────────────────

    function initRecipes() {
        document.querySelectorAll('.recipe-preparation').forEach((details) => {
            details.addEventListener('toggle', async () => {
                if (!details.open || details.dataset.loaded === '1' || details.dataset.loading === '1') return;
                const content = details.querySelector('.recipe-preparation__content');
                details.dataset.loading = '1';
                content.textContent = 'Traduction de la préparation en cours…';
                try {
                    const response = await fetch(`/recipes/${encodeURIComponent(details.dataset.mealId)}/instructions`);
                    if (!response.ok) throw new Error('Erreur HTTP ' + response.status);
                    const data = await response.json();
                    content.textContent = data.instructions || 'Préparation non disponible.';
                    details.dataset.loaded = '1';
                } catch (error) {
                    content.textContent = 'Impossible de charger la préparation pour le moment. Réessayez.';
                    console.error(error);
                } finally {
                    details.dataset.loading = '0';
                }
            });
        });
    }

    // ─── Administration : onglets ───────────────────────────────────────────

    function initAdminTabs() {
        const tabs = document.querySelectorAll('[data-admin-tab]');
        const panels = document.querySelectorAll('[data-admin-panel]');
        if (!tabs.length) return;

        const activate = (name) => {
            tabs.forEach((tab) => tab.classList.toggle('is-active', tab.dataset.adminTab === name));
            panels.forEach((panel) => panel.classList.toggle('is-active', panel.dataset.adminPanel === name));
            history.replaceState(null, '', '#admin-' + name);
            window.scrollTo({ top: 0, behavior: 'smooth' });
        };
        tabs.forEach((tab) => tab.addEventListener('click', () => activate(tab.dataset.adminTab)));
        document.querySelectorAll('[data-switch-tab]').forEach((button) => {
            button.addEventListener('click', () => activate(button.dataset.switchTab));
        });
        const initial = location.hash.startsWith('#admin-') ? location.hash.slice(7) : 'overview';
        if ([...tabs].some((tab) => tab.dataset.adminTab === initial)) activate(initial);
    }

    // Le script est chargé avec « defer » : la page est déjà construite.
    initLayout();
    initAuth();
    initJsonForms();
    initFridge();
    initRecipes();
    initAdminTabs();
})();
