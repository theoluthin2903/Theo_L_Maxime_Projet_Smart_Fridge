// Génère static/tailwind.css. À relancer depuis la racine du projet après avoir
// ajouté ou modifié des classes Tailwind :
//   npx --yes tailwindcss@3.4.17 -c tools/tailwind/tailwind.config.js -i tools/tailwind/input.css -o static/tailwind.css --minify
//
// Pas de package.json à la racine : Scalingo pourrait croire à un projet Node.js.
module.exports = {
    content: ['./main.py', './app/web/*.py', './app/web/pages/*.py', './static/*.js'],
    darkMode: 'class',
    theme: {
        extend: {
            colors: {
                brand: {
                    50: '#f0fdf4',
                    100: '#dcfce7',
                    600: '#16a34a',
                    700: '#15803d',
                    800: '#166534',
                },
            },
        },
    },
};
