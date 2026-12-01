# Audit de sécurité : Smart Fridge

- **Date :** 1er décembre 2026
- **Cible :** `http://127.0.0.1:8000` (front et API, même application FastAPI), base SQLite de test `pentest.db`
- **Statut : audit partiel.** Les tests dynamiques de force brute n'ont pas été réalisés (voir [Tests non réalisés](#tests-non-réalisés)).

> **Ce document décrit des failles traitées seulement en local et une faille élevée encore ouverte (E1).** Ne le publiez pas et ne le commitez pas dans un dépôt accessible à d'autres. Il ne contient ni secret ni mot de passe.

## Résumé

| Critique | Élevée | Moyenne | Faible |
|:---:|:---:|:---:|:---:|
| 0 | 1 | 5 | 9 |

Les accès entre comptes A et B et les accès admin ont résisté aux tests, hors réutilisation d'id (M1). Les jetons falsifiés ont été refusés et aucune XSS n'a été trouvée avec les entrées testées.

**Le point urgent est E1 :** l'historique git contient une ancienne clé JWT et une base de 67 comptes avec leurs hashs de mot de passe. **Si cette clé sert encore quelque part, E1 devient critique**, car elle permet de se faire passer pour n'importe quel compte, admin compris.

### Suivi des corrections

Les nombres ci-dessus sont ceux de l'audit initial. **M1 à M5 et F1 à F9 ont ensuite été traitées dans le code local**, avec les limites indiquées ci-dessous (F6 et une partie de M5 dépendent des réglages SMTP), sans commit ni déploiement au moment de cette mise à jour. Leurs fiches décrivent l'état et les numéros de ligne d'avant la correction. **E1 n'est pas corrigée** : elle demande des actions sur Scalingo, sur les comptes et sur l'historique partagé.

- **Sessions (M1, M2) :** chaque compte a une clé de session aléatoire (`users.session_key`), copiée dans ses jetons. `app/core/session.py` est le seul endroit du code actif où un jeton est décodé. Il vérifie que le compte existe et que les deux clés correspondent. La déconnexion, la réinitialisation du mot de passe par un admin et le changement de mot de passe avec `create_admin.py` révoquent tous les jetons du compte. Une déconnexion vaut donc pour tous ses appareils.
- **Suppression (M1) :** le compte et ses lignes dans toutes les tables qui ont une colonne `user_id` sont supprimés dans une seule transaction, avec ses ajouts au frigo et ses passages au jour suivant dans le journal. Les entrées de création de compte, qui contiennent l'email, et les actions d'administration sont conservées.
- **Ids sous SQLite :** les nouvelles bases ne réutilisent plus les ids. Les bases existantes peuvent encore le faire, mais les anciens jetons sont refusés.
- **Vérifications de M1 et M2 :** 30 tests passaient après ces corrections, dont 17 nouveaux. Avant, 13 de ces nouveaux tests échouaient. L'ajout de la colonne et la reconnexion d'un compte existant ont été testés sur une base SQLite temporaire à l'ancien format. Pour PostgreSQL, seul le SQL de création de la table a été généré et contrôlé, sans connexion à une base.
- **Mise en service :** la colonne `session_key` est ajoutée au démarrage de l'application. Les anciens jetons sont alors refusés et tous les utilisateurs doivent se reconnecter.
- **Instructions de recette (M4) :** la route exige une session valide (401 sinon) et un id de 1 à 10 chiffres (404 sinon). L'id est aussi vérifié quand les instructions sont chargées depuis le planning. La réponse est 429 si une limite est atteinte.
- **Appels externes (M3) :** la correction a révélé un problème plus large que le constat initial. Chaque affichage de `/recipes` ou `/planner` pouvait lancer jusqu'à 240 recherches USDA, sans compter les nouvelles tentatives, même avec les recettes en cache.
  - **Plafonds :** `app/core/external_limits.py` compte les appels externes par heure glissante, au total et par utilisateur : USDA 800 et 300, TheMealDB 3 000 et 600, MyMemory 300 et 100. Les nouvelles tentatives USDA comptent et les réponses en cache ne comptent pas. Le catalogue du frigo a son propre plafond total de 120. Ces valeurs sont à ajuster selon l'usage réel.
  - **Recherches :** les noms de produits sont limités à 100 caractères et ne sont plus découpés. Les recettes sont cherchées avec 20 ingrédients au maximum, en priorité ceux qui expirent le plus tôt. Chaque ingrédient USDA n'est cherché qu'une fois par page, puis reste en cache 24 h. Les nouveaux caches ont une taille maximale, et une panne n'y est gardée qu'une minute.
  - **Blocages :** dans `/recipes` et `/planner`, les lectures en base et les recherches TheMealDB ne s'exécutent plus dans la boucle async. Les traitements simultanés sont limités à 4 recherches de recettes, 2 chargements d'instructions et 4 passages au jour suivant.
  - **Jour suivant :** 50 produits différents au maximum, et aucune nouvelle recherche après 20 secondes. S'il n'y a plus de place, la journée n'est pas enregistrée et la date ne change pas.
  - **Données :** un total incomplet à cause d'une limite, ou une recette chargée sans ses ingrédients, ne remplace plus les valeurs nutritionnelles enregistrées.
- **Vérifications de M3 et M4 :** 61 tests passent au total, dont 31 nouveaux pour M3 et M4. Avant la correction, 28 des 30 premiers échouaient, certains parce que le module de limites n'existait pas encore. Le 31e reproduit un cas trouvé à la relecture et échouait avant sa correction. Les services sont simulés : rien n'a été testé avec les vrais services ou sous forte charge.
- **Limites de M3 :**
  - Les compteurs, les caches et les limites de traitements simultanés sont propres à chaque processus et remis à zéro au redémarrage. Plusieurs processus multiplient les plafonds. Un compteur partagé, par exemple Redis, serait alors nécessaire.
  - L'inscription reste libre (F6). Une personne qui crée plusieurs comptes peut encore atteindre les plafonds totaux et priver temporairement les autres de nouvelles recherches.
  - La bibliothèque MyMemory ne fixe pas de délai maximal. Deux traductions bloquées peuvent empêcher de charger de nouvelles instructions, mais pas d'afficher les recettes.
  - Lors du passage au jour suivant, les produits non trouvés, non cherchés ou touchés par une limite ou une panne USDA comptent pour 0 dans le total de la journée. Les données ne signalent pas ce total incomplet.
  - Corrigé ensuite : si l'USDA est en panne ou si sa clé manque, l'application n'enregistre plus le total de la recette et ne propose plus de l'ajouter. Un ingrédient refusé par l'USDA (erreur 400 ou 404) ou introuvable est compté comme manquant, et le total reste une estimation.
- **Limites de M1 :** les données laissées par des comptes supprimés avant la correction sont toujours en base. Dans une base SQLite existante, un nouveau compte qui reprend un ancien id peut encore en hériter. Une requête déjà en cours pendant la suppression d'un compte peut aussi laisser une donnée orpheline, car les tables n'ont pas de clé étrangère.

#### Suivi de M5 et des failles faibles

- **M5 :** un appareil qui s'est déjà connecté au compte a son propre compteur (5 échecs en 15 minutes), grâce à un cookie signé qui ne permet pas de se connecter. Les autres appareils sont limités à 5 échecs par adresse IP et compte, 30 par adresse IP et 50 par compte. Chaque tentative est comptée avant la vérification du mot de passe, ce qui évite les dépassements par des requêtes simultanées. Un nouvel appareil peut encore être bloqué par une attaque répartie sur plusieurs adresses. Les compteurs restent propres à chaque processus.
- **F1 :** le formulaire, l'API et l'administration appliquent les mêmes bornes et listes de choix. Les valeurs infinies déjà enregistrées ne font plus planter les pages. Un ancien profil invalide est traité comme incomplet.
- **F2 :** le nom et les valeurs d'un repas viennent du serveur. Une clé propre à chaque formulaire évite les doubles envois (nouvelle table `processed_requests`). Les anciens apports négatifs ne sont pas modifiés, et il n'existe toujours pas de route pour supprimer un apport.
- **F3 :** les restes, le jour suivant, l'inscription, le planning et les notifications gèrent les requêtes simultanées. La date, le journal et le frigo changent dans une seule transaction. Testé sous SQLite, pas sous PostgreSQL. Supprimer puis recréer un repas planifié permet encore de l'enregistrer de nouveau.
- **F4 :** les quantités, textes, dates et ids sont bornés. Les valeurs invalides testées ne provoquent plus d'erreur 500 : elles sont refusées ou, pour l'affichage du planning et du journal, remplacées par une valeur par défaut. Les erreurs 422 ne renvoient plus les valeurs reçues.
- **F5 :** les règles d'email et de mot de passe sont communes. L'administration et `create_admin.py` exigent 12 caractères pour un compte administrateur. Cette règle ne s'applique pas aux mots de passe existants, ni quand un compte devient administrateur : il faut alors le réinitialiser.
- **F6, en partie :** 20 inscriptions par heure et par adresse IP. L'inscription révèle encore si un email est utilisé. Une réponse neutre n'est utile qu'avec une vérification de l'email, qui demande de choisir un service d'envoi.
- **F7 :** Tailwind 3.4.17 est compilé dans `static/tailwind.css`, et les scripts sont dans `static/`. La CSP bloque les scripts intégrés et externes. Google Fonts reste utilisé pour la police, et les styles intégrés restent autorisés. Les pages et l'API utilisent `no-store`, les erreurs 500 ont les en-têtes de sécurité et CORS est fermé par défaut.
- **F8 :** le journal est paginé et séparé entre l'administration et l'activité des utilisateurs. Les deux types d'entrées restent dans la même table.
- **F9 :** la documentation de l'API est fermée par défaut (`ENABLE_DOCS=1` pour l'ouvrir) et `/redoc` est supprimé. Les redirections de barre oblique qui reprenaient l'en-tête Host sont désactivées. Le filtrage des domaines ne s'active que si `ALLOWED_HOSTS` est défini.
- **Vérifications :** 146 tests passent, trois fois de suite. Parmi eux, 80 sont dans `tests/test_hardening.py`. Sur les 79 premiers, 67 échouaient avant les corrections. Le 80e vérifie la police, bloquée par la première version de la CSP. Cinq autres tests couvrent l'USDA. Quatre d'entre eux échouent quand l'ancien comportement est remis dans une copie temporaire.
- **Navigateur :** sur une base temporaire, les points suivants ont été vérifiés : connexion, thème, menu mobile, onglets et journal admin, confirmation avant suppression, formulaire du frigo, recettes, une image, une préparation traduite et chargement des autres pages principales. Un script injecté a été bloqué. TheMealDB et MyMemory ont répondu. Le calcul USDA n'a pas été testé en conditions réelles. Les derniers changements sur les pannes USDA, faits ensuite, n'ont été vérifiés que par les tests automatiques.
- **À régler sur Scalingo :** `TRUST_PROXY=1`, sinon tous les visiteurs peuvent partager les mêmes limites de connexion et d'inscription, et `ALLOWED_HOSTS` avec le domaine du site. Au démarrage, l'application crée aussi la table `processed_requests`.

#### Dernières corrections (elles remplacent les limites correspondantes indiquées plus haut)

- **Limites partagées (M3, M5, F6) :** les limites de connexion, d'inscription, d'envoi d'emails et d'appels externes sont enregistrées dans la table `rate_counters`. Elles sont partagées entre les processus et conservées après un redémarrage. Les clés sont des empreintes, sans email ni adresse IP en clair. Les fenêtres ont une durée fixe : autour d'un changement de fenêtre, on peut atteindre deux fois la limite. Le plafond USDA passe donc à 500 appels au total et 250 par utilisateur et par fenêtre d'une heure. Les caches et les limites de traitements simultanés restent propres à chaque processus.
- **Emails (F6, M5) :** actifs seulement si `SMTP_HOST`, `SMTP_FROM` et `APP_BASE_URL` sont définis. Des réglages incomplets empêchent l'application de démarrer. **Sans ces réglages, l'inscription révèle encore si un email est utilisé, et une attaque depuis plusieurs adresses peut encore bloquer un nouvel appareil.**
  - **Inscription :** la réponse est la même pour une adresse connue ou inconnue. Le compte n'est créé qu'avec le lien reçu, valable 24 h, et le mot de passe choisi à l'inscription. Seule l'empreinte du jeton est enregistrée.
  - **Nouvel appareil :** un lien valable une heure donne à l'appareil son propre compteur d'échecs. Il ne remplace pas le mot de passe. Les limites d'envoi sont séparées pour les inscriptions et les appareils : 5 emails par heure, par type et par destinataire.
  - **Limites :** une personne qui possède plusieurs adresses email peut encore créer plusieurs comptes. Quelqu'un peut aussi épuiser la limite d'emails d'inscription d'une autre personne et retarder son inscription. Les adresses des anciens comptes et celles modifiées par un admin ne sont pas vérifiées.
- **Comptes supprimés (M1) :** les ajouts faits par l'ORM verrouillent le compte et échouent s'il a été supprimé. Son email est effacé des entrées du journal qui concernent les actions sur son compte. `cleanup_orphans.py` compte les anciennes données sans compte, et ne les supprime qu'avec `--apply`. **Le script n'a été lancé que sur la base de test : les anciennes données sont toujours présentes dans les autres bases.** Dans une ancienne base SQLite, il ne peut pas repérer les données reprises par un nouveau compte qui a le même id.
- **Mots de passe (F5) :** le niveau du mot de passe est calculé à chaque connexion. S'il ne suffit pas, seules la page `/password` et la déconnexion restent utilisables ; l'API protégée répond 403. Un compte ne peut devenir admin que si son mot de passe respecte les règles des admins. Chacun peut maintenant changer son mot de passe.
- **Planning :** un repas déjà mangé ne peut plus être modifié, supprimé puis recréé.
- **Traductions (M3) :** l'application appelle directement MyMemory, avec un délai de 8 secondes pour la connexion et entre deux réceptions de données. Elle ne commence plus de nouvelle partie après 25 secondes. Ce n'est pas une durée totale garantie. Un message d'erreur ou de quota dépassé n'est plus enregistré comme traduction. Les mauvaises traductions déjà enregistrées ne sont pas corrigées. `deep-translator` n'est plus nécessaire.
- **Configuration (F9) :** sans `ALLOWED_HOSTS`, seuls le domaine Scalingo du projet, `localhost` et `127.0.0.1` sont acceptés. Un avertissement apparaît dans les journaux si un proxy semble utilisé sans `TRUST_PROXY=1`, mais **ce réglage reste à faire sur Scalingo**.
- **Vérifications :** 190 tests passent. La suite complète a réussi trois fois de suite, puis une fois après le dernier changement de mise en page. `tests/test_remaining.py` en contient 44. Avant les modifications, 26 échouaient, certains parce que la fonction n'existait pas encore. La mise à jour d'une ancienne base SQLite temporaire a été testée. Le SQL principal pour PostgreSQL a été généré et relu, **sans être exécuté sur PostgreSQL**.
- **Navigateur :** inscription, confirmation, reconnaissance d'un appareil et changement obligatoire du mot de passe ont été vérifiés avec des emails simulés. Les jetons disparaissent de la barre d'adresse. Une capture a montré des couleurs inhabituelles. Le problème n'est pas réapparu après un redémarrage et un rechargement, et sa cause est inconnue. **Aucun vrai serveur SMTP n'a été testé, et les nouveaux appels directs à MyMemory ont seulement été simulés.**
- **Mise en service :** au démarrage, l'application ajoute aussi la colonne `password_level` et les tables `rate_counters` et `pending_registrations`.

#### Failles connues des dépendances (corrigées en local)

Les deux tableaux décrivent l’état **avant** les corrections. Les changements sont indiqués juste après.

Recherche faite sur les versions installées dans le `.venv` local, les versions minimales autorisées par les trois fichiers `requirements` et Tailwind 3.4.17. OSV ne signale rien pour Tailwind. Aucune faille signalée pour les versions installées n'est exploitable dans les usages relus du code local.

| Paquet | Version | Faille | Effet sur le projet |
|---|---|---|---|
| `python-jose` | 3.5.0 installée (dernière publiée) | CVE-2026-85394, critique, aucune version corrigée indiquée | **Non exploitable dans l'usage actuel.** L'attaque demande une clé publique utilisée pour vérifier les jetons et des algorithmes non limités. Le projet utilise une clé secrète et limite les deux décodages à HS256. **À remplacer**, car un changement de code pourrait rendre la faille exploitable. |
| `ecdsa` | 0.19.2 installée par `python-jose` | CVE-2024-23342, élevée, aucun correctif prévu | **Non exploitable dans l'usage actuel.** Elle touche notamment les signatures ECDSA ; le projet utilise seulement HS256. Remplacer `python-jose` permettra de retirer ce paquet. |
| `deep-translator` | 1.11.4 installée | PYSEC-2022-252 | OSV signale toutes les versions depuis 1.8.5, sans version de fin. L'avis parle d'**une** version malveillante publiée en 2022, sans la nommer. Rien ne confirme que 1.11.4 est malveillante, mais OSV ne l'exclut pas. Le code local n'utilise plus ce paquet. Il reste dans `requirements-supabase.txt` et dans le `.venv` : **à retirer des deux**. |

**Versions minimales vulnérables** (les versions installées localement ne sont pas touchées par les failles ci-dessous) :

| Paquet | Minimum actuel | Minimum conseillé | Remarque |
|---|---|---|---|
| `python-multipart` | 0.0.9 | 0.0.31 | **Le plus important :** le site lit des formulaires, et plusieurs de ces failles peuvent le ralentir ou le bloquer. |
| `requests` | 2.31 | 2.33.0 | Les usages touchés n'ont pas été trouvés dans le code : adresses externes choisies par l'utilisateur, `verify=False`, `extract_zipped_paths()`. |
| `python-dotenv` | 1.0 | 1.2.2 | Touche `set_key`, que le projet n'utilise pas. |
| `python-jose` | 3.3 | À remplacer | Deux autres failles touchent JWE, que le projet n'utilise pas. |
| `pytest` (développement) | 8 | 9.0.3 | `requirements-dev.txt` interdit actuellement cette version (`<9`). Pas nécessaire en production. |

**Corrections faites en local (sans commit ni déploiement) :**

- **Jetons :** PyJWT remplace python-jose. Toutes les vérifications passent par decode_token (app/core/jwt.py), qui accepte uniquement HS256 et exige une date d’expiration. Le format des jetons ne change pas : un jeton fictif créé avec python-jose 3.5.0 est toujours lu.
- **Minimums :** PyJWT 2.15.1, python-multipart 0.0.31, requests 2.33.0, python-dotenv 1.2.2 et pytest 9.0.3.
- **Paquets retirés du .venv :** python-jose, deep-translator et neuf dépendances qui ne servaient qu’à eux, dont ecdsa. deep-translator est aussi retiré de requirements-supabase.txt. Les commandes d’installation des deux documentations V2 en anglais sont à jour.
- **passlib :** limité à la branche 1.7 (1.7.4 au minimum). La version 1.9.5 a été publiée le 23/11/2026, six ans après la 1.7.4. Elle est liée au dépôt notypecheck/passlib et PyPI indique ThirVondukr comme seul propriétaire. **Rien ne prouve qu’elle est malveillante**, mais cette bibliothèque vérifie les mots de passe : sa provenance et ses changements doivent être relus avant de l’autoriser. Elle a été installée et utilisée une fois pour des tests avec des données fictives, dans un environnement séparé, supprimé ensuite. Elle n’a jamais été installée dans le .venv du projet. Cet environnement n’était pas isolé du reste de l’ordinateur.
- **Vérifications :** 207 tests passent trois fois de suite avec PyJWT et passlib 1.7.4, dont 17 dans tests/test_tokens.py. Les 16 premiers échouaient avant les changements, et le dernier vérifie la limite de passlib. Après le remplacement des paquets, OSV n’a rien signalé pour les versions installées dans le .venv, les nouveaux minimums directs et Tailwind.
- **Linux et Python 3.13 :** une simulation, sans installation, choisit passlib 1.7.4. OSV ne signale rien pour les versions choisies, ni pour uvloop et greenlet, vérifiés à part. Les 206 premiers tests sont aussi passés sous Windows avec Python 3.15 et des versions récentes, dont passlib 1.9.5. Ils n’ont pas été lancés sous Linux ou Python 3.13.

**Limites :** les versions installées sur Scalingo restent inconnues. La simulation faite sous Windows ne reproduit pas toutes les règles de Linux, et les résultats changeront avec les prochaines versions, car aucune version exacte n’est fixée. Les versions minimales des dépendances indirectes n’ont pas été vérifiées. app/web/pages/pages contient encore d’anciennes copies inutilisées, dont une avec un import de jose. Dans la copie locale de origin/main, les appels jwt.decode trouvés sont limités à HS256, mais les anciens paquets sont encore demandés ; rien ne confirme que c’est la version en ligne. OSV ne connaît pas forcément toutes les failles.

#### E1 : procédure à suivre (nettoyage essayé sur une copie locale)

Un premier essai avait été refusé par le contrôle automatique des actions de Claude, sans rien exécuter. Avec l'accord de l'utilisateur, un essai plus prudent a ensuite réussi sur une copie jetable du `.git` local, sans dépôt distant. La copie a été supprimée. Les références du vrai dépôt sont inchangées, et GitHub n'a pas été contacté.

| | Commits | Objets | Objets contenant la clé | Bases SQLite |
|---|---:|---:|---:|---:|
| Avant | 166 | 923 | 1 | 35 |
| Après | 134 | 829 | 0 | 0 |

- **Fichiers :** la dernière version des fichiers est identique sur `main`, `authentification` et leurs copies distantes connues localement. Le contrôle d'intégrité `git fsck` a réussi. Les tests n'ont pas été relancés sur la copie.
- **Commits :** 32 commits de moins dans la copie. Par défaut, `git-filter-repo` retire les commits devenus vides ; ils n'ont pas été examinés un par un. Les identifiants des commits réécrits changent.
- **`branche2theo` :** sa dernière version contient **encore** `smartfridge.db` et la clé en dur. Elle est donc modifiée par le nettoyage. Tous ses commits sont déjà dans `origin/main`, d'après les références locales. Le plus sûr est de la supprimer de GitHub, avec l'accord de l'équipe, au lieu de la republier : après nettoyage, son code utiliserait `CLE_SUPPRIMEE` comme clé JWT, une valeur connue. La supprimer ne retire pas les secrets de l'historique de `main`.
- **Limites :** l'essai repose sur les références présentes localement, qui peuvent être différentes de celles de GitHub. Il n'a pas testé le push forcé, les branches protégées, les pull requests, les forks ou les clones des autres membres. Il n'a recherché que l'ancienne clé JWT et les bases SQLite, pas d'autres secrets.
- **Dossier local :** il contient une remise (`git stash`). Elle ne sera pas dans un nouveau clone et doit être vérifiée avant d'abandonner ce dossier.

**L'essai n'a pas corrigé E1 : le vrai historique contient toujours la clé et les bases.** Refaire la vérification sur le nouveau clone avant tout push forcé.

1. **Sans attendre le nettoyage :** remplacer la clé JWT sur Scalingo si elle n'est pas, de façon certaine, différente de l'ancienne. Vérifier si les 67 comptes sont réels, réinitialiser leurs mots de passe si c'est le cas et évaluer les obligations liées au RGPD. Restreindre l'accès au dépôt s'il est public.
2. Prévenir toute l'équipe, arrêter les envois, fusionner ou sauvegarder le travail en cours, puis garder une sauvegarde privée du dépôt.
3. Installer `git-filter-repo`, puis faire un **nouveau** clone avec `git clone --mirror`, séparé du dossier de travail.
4. Créer hors du dépôt un fichier `regles.txt` contenant uniquement la ligne ci-dessous. Elle reconnaît la forme de la ligne et **ne contient pas la clé** :

   ```text
   regex:(SECRET_KEY\s*=\s*)["'][^"'\r\n]{64}["']==>\1"CLE_SUPPRIMEE"
   ```

   Dans le clone, lancer ensuite `git filter-repo --invert-paths --path-glob "*.db" --replace-text <chemin de regles.txt>`. Pour l'essai, l'option `--force` était nécessaire, car la copie n'était pas un nouveau clone. Ne pas l'ajouter pour contourner un refus sur le vrai clone : en chercher d'abord la cause.
5. Vérifier que la clé et les bases ont disparu de toutes les branches et étiquettes, que les fichiers de `main` et d'`authentification` sont inchangés et que les tests passent.
6. Après accord de toute l'équipe, remplacer l'historique distant par un push forcé. `git filter-repo` retire normalement l'adresse du dépôt distant : il faudra alors la remettre volontairement. Un push `--mirror` peut aussi supprimer des branches distantes absentes du clone. Vérifier les branches protégées et les pull requests.
7. Chaque membre de l'équipe doit refaire un clone. Réutiliser un ancien clone pourrait remettre les secrets en ligne. Demander à GitHub de purger les caches et les références des pull requests, et vérifier les forks. Les copies déjà téléchargées restent hors de contrôle.

## Périmètre et méthode

- L'agent `pentest-lead` a analysé le code et l'historique git local, puis testé le site local avec deux comptes normaux, un admin et des comptes jetables, tous fictifs. Il n'a utilisé aucun sous-agent.
- Après son interruption, la session principale a rédigé ce rapport à partir de son bilan.
- Hors périmètre : Scalingo, Supabase, TheMealDB, USDA et MyMemory. L'agent n'a relevé aucune requête directe hors périmètre. Quelques requêtes sur `/fridge` ont pu amener l'application à charger le catalogue TheMealDB. Le trafic sortant n'a pas été surveillé.
- Le contenu de `.env` n'a pas été consulté pendant l'audit. Ensuite, un script l'a chargé en mémoire uniquement pour comparer la clé JWT (voir E1), avec l'accord de l'utilisateur. L'application l'a chargé normalement, mais avec `DATABASE_URL` remplacée par la base SQLite de test. Aucune clé réelle n'a servi à créer des jetons.
- Les gravités sont des estimations, sans score CVSS.

**Statuts**
- **Confirmée dynamiquement :** observée sur le site local par l'agent.
- **Constatée dans le code :** repérée à la lecture, sans test dynamique.
- **À vérifier :** non établie par cet audit.

**Revérifications par la session principale**
- **E1 :** littéral de 64 caractères au commit `540af11`, absent en `430f345`, 67 comptes avec hash dans la version `5251c7d` de la base, présence des deux commits dans les références distantes locales.
- **M4 :** réponse 200 sans connexion, avec un id vide.
- **M1, M2, M3 et M5 :** relecture d'une partie du code (suppression de compte, déconnexion, recherches USDA et TheMealDB, calcul du blocage). Leurs scénarios dynamiques n'ont pas été rejoués.
- **F1 à F9 :** résultats de l'agent, non rejoués.

## Tableau des failles

| ID | Gravité | Faille | Statut |
|---|---|---|---|
| E1 | Élevée | Clé JWT et base d'utilisateurs dans l'historique git | Présence confirmée dans l'historique ; validité à vérifier |
| M1 | Moyenne | Compte supprimé : accès et données conservés | **Corrigée en local, avec des limites** (confirmée dynamiquement sous SQLite pendant l'audit) |
| M2 | Moyenne | Jetons non révoqués | **Corrigée en local** (confirmée dynamiquement pendant l'audit) |
| M3 | Moyenne | Appels externes non limités | **Corrigée en local, avec des limites** (constatée dans le code pendant l'audit) |
| M4 | Moyenne | Instructions de recette accessibles sans connexion | **Corrigée en local** (accès confirmé dynamiquement et appels externes constatés dans le code pendant l'audit) |
| M5 | Moyenne | Un tiers peut bloquer la connexion d'un compte | **Corrigée en local, avec des limites** (pendant l’audit : constatée dans le code) |
| F1 | Faible | Profil sans validation | **Corrigée en local** (pendant l’audit : confirmée dynamiquement) |
| F2 | Faible | Apports nutritionnels fournis par le client | **Corrigée en local** (pendant l’audit : confirmée dynamiquement) |
| F3 | Faible | Opérations non atomiques | **Corrigée en local, avec des limites** (pendant l’audit : confirmée dynamiquement (SQLite)) |
| F4 | Faible | Entrées non bornées et erreurs 500 | **Corrigée en local** (pendant l’audit : confirmée dynamiquement) |
| F5 | Faible | Règles plus faibles côté admin | **Corrigée en local, avec des limites** (pendant l’audit : confirmée dynamiquement ; script lu seulement) |
| F6 | Faible | Inscription : énumération, pas de limite ni de vérification | **Corrigée en local si SMTP est configuré, sinon en partie** (pendant l’audit : énumération confirmée dynamiquement ; reste constaté dans le code) |
| F7 | Faible | Défenses navigateur incomplètes | **Corrigée en local, avec des limites** (pendant l’audit : confirmée dynamiquement) |
| F8 | Faible | Journal admin limité à 15 entrées | **Corrigée en local** (pendant l’audit : confirmée dynamiquement) |
| F9 | Faible | Documentation publique et en-tête Host repris | **Corrigée en local, avec des limites** (pendant l’audit : confirmée dynamiquement ; impact en production à vérifier) |

## Faille élevée

### E1. Clé JWT et base d'utilisateurs dans l'historique git

- **Où :** `app/core/jwt.py` au commit `540af11` (clé retirée du fichier en `430f345`) et `smartfridge.db`, dans l'historique à partir de `a29d624`.
- **Preuve :** une clé de 64 caractères est écrite en dur. La version `5251c7d` de la base contient 67 comptes, tous avec un hash de mot de passe. Aucune valeur n'a été affichée ou utilisée.
- **Exposition :** les deux commits figurent dans les références locales `origin/main`, `origin/authentification` et `origin/branche2theo`. Le dépôt distant n'a pas été contacté, et sa visibilité est inconnue.
- **Impact :** une personne qui a accès à l'historique peut tenter de retrouver les mots de passe à partir des hashs. Si la clé est encore utilisée, elle peut aussi créer un jeton pour n'importe quel compte. Retirer la clé du fichier ne l'efface pas de l'historique.
- **Vérification locale après l'audit, avec l'accord de l'utilisateur :** la clé du `.env` local est différente de celle du commit `540af11`. Elle n'apparaît telle quelle dans aucun des 495 fichiers et commits examinés dans l'historique git local. Les clés ont été comparées en mémoire, sans être affichées. Cela ne dit rien de la clé utilisée sur Scalingo.
- **À vérifier :** l'ancienne clé est-elle utilisée sur Scalingo ou dans un autre environnement ? Les comptes correspondent-ils à de vraies personnes ? Le dépôt est-il ou a-t-il été public ?
- **Reproduction sans afficher de contenu :** `git log --all --oneline -- smartfridge.db` et `git branch -r --contains 540af11`.
- **Correction :**
  1. Remplacer `JWT_SECRET_KEY` partout où elle pourrait être l'ancienne clé, Scalingo compris. Cela déconnecte les utilisateurs de l'environnement concerné. Dans le doute, la remplacer.
  2. Si des comptes sont réels, réinitialiser leurs mots de passe, prévenir les personnes concernées et évaluer les obligations liées aux données personnelles (RGPD).
  3. Limiter l'accès au dépôt, puis nettoyer l'historique (par exemple avec `git filter-repo`) en accord avec toute l'équipe. Cette opération réécrit l'historique partagé. Les clones et forks existants garderont les anciennes données : le nettoyage ne remplace donc pas les étapes 1 et 2.

## Failles moyennes

### M1. Un compte supprimé garde un accès et laisse des données

- **Où :** `app/web/pages/admin.py:295-308`, `app/web/pages/fridge.py:28-39`, `app/web/layout.py:23-38`, `app/db/models.py:11`
- **Cause :** plusieurs pages décodent le jeton sans vérifier que le compte existe. La suppression n'efface que l'utilisateur et son frigo.
- **Reproduction (compte jetable) :** se connecter, ajouter des données, faire supprimer le compte par un admin, puis réutiliser l'ancien jeton.
- **Preuve :** `/auth/me` renvoie 401, mais l'ancien jeton lit encore les apports, les notifications et le planning. Il a aussi permis d'ajouter un apport.
- **Aggravation sous SQLite :** le plus grand id de la table, une fois supprimé, a été attribué au compte suivant, qui a vu les données de l'ancien. L'ancien jeton a lu et modifié le profil du nouveau compte. Il a aussi ouvert `/admin` quand ce compte est devenu admin, jusqu'au retrait de ce droit.
- **Prérequis et portée :** il faut un jeton encore valide et, pour l'aggravation, un id réutilisé. Une séquence PostgreSQL ne réutilise normalement pas les ids (non testé). D'après le code, les données orphelines et l'accès restant concernent aussi PostgreSQL.
- **Correction :** utiliser une dépendance commune qui vérifie que le compte existe et que sa session est valide (voir M2). Supprimer toutes ses données dans une seule transaction. Utiliser un identifiant de jeton non réutilisable. Sous SQLite, `AUTOINCREMENT` évite aussi la réutilisation des ids (migration de la table nécessaire).

### M2. Les jetons ne sont pas révoqués

- **Où :** `app/web/pages/authentification.py:184-188`, `app/web/pages/admin.py:275-292`, `app/routers/auth.py:84`
- **Reproduction (compte jetable) :** garder un jeton, se déconnecter ou faire réinitialiser le mot de passe par un admin, puis réutiliser ce jeton.
- **Preuve :** le jeton est accepté dans les deux cas. La déconnexion supprime seulement le cookie du navigateur.
- **Impact :** un jeton volé reste utilisable jusqu'à son expiration : 12 h, ou 30 jours avec « Rester connecté ». L'attaquant doit d'abord obtenir ce jeton.
- **Correction :** ajouter un `token_version` par utilisateur, l'inclure dans le jeton et le vérifier à chaque requête. L'incrémenter à chaque changement de mot de passe et à la déconnexion. Cela déconnecte tous les appareils ; pour révoquer une seule session, il faut un identifiant par session.

### M3. Les appels externes ne sont pas limités

- **Où :** `app/web/data.py:554-616` et `870-986`, `app/web/pages/fridge.py:440-479`, `app/web/pages/planner.py:37-75`
- **Constat :** la longueur du nom d'un produit n'est pas limitée. Ce nom est découpé sur les virgules et les points-virgules, et chaque terme distinct déclenche une recherche TheMealDB. Les threads limitent les appels simultanés, pas leur nombre total. Le calcul nutritionnel ajoute des appels USDA.
- **Impact :** `/recipes` et `/planner` sont des routes `async` qui lancent ces recherches de façon bloquante. Les autres requêtes du même processus peuvent donc attendre, et le quota USDA peut être consommé. Il faut un compte, mais l'inscription est libre.
- **Reproduction :** volontairement non exécutée, car elle solliciterait des services tiers. Constat obtenu par lecture du code.
- **Correction :** limiter la longueur des noms et le nombre de termes, transmettre les ingrédients sous forme de liste au lieu de redécouper un texte, plafonner les appels et le cache, limiter les requêtes par utilisateur et utiliser un client HTTP asynchrone ou `run_in_threadpool`.

### M4. Les instructions de recette sont accessibles sans connexion

- **Où :** `app/web/pages/fridge.py:661-666`, `app/web/layout.py:24`
- **Cause :** `require_auth` laisse passer tous les GET. La réponse 401 prévue pour cette route n'est donc jamais envoyée.
- **Reproduction sans appel externe :** `curl -i "http://127.0.0.1:8000/recipes/%20/instructions"` sans cookie.
- **Preuve :** réponse 200 au lieu de 401.
- **Impact :** d'après le code, un visiteur qui fournit un vrai id peut déclencher des appels à TheMealDB et MyMemory, puis une écriture en base si la traduction n'est pas encore enregistrée. Ce cas n'a pas été exécuté.
- **Correction :** exiger un utilisateur existant sur cette route, n'accepter que des ids numériques de longueur limitée et limiter les requêtes. À terme, protéger les routes par défaut et déclarer explicitement celles qui sont publiques.

### M5. Un tiers peut bloquer la connexion d'un compte

- **Où :** `app/core/rate_limit.py:27-46`, `app/routers/auth.py:68-81`
- **Constat :** le compteur par email est vérifié avant le mot de passe. Cinq échecs provoqués par un tiers bloquent donc aussi le titulaire, même avec le bon mot de passe. Le blocage dure jusqu'à 15 minutes et peut être renouvelé.
- **À vérifier :** le contrôle et l'enregistrement d'un échec sont deux étapes distinctes, donc des requêtes simultanées pourraient dépasser la limite. Les compteurs sont en mémoire, propres à chaque processus et perdus au redémarrage. Sur Scalingo, vérifier aussi `TRUST_PROXY`, sinon les visiteurs pourraient partager l'adresse du proxy.
- **Reproduction :** aucun test dynamique pendant cet audit. Constat obtenu par lecture du code.
- **Correction :** remplacer le blocage strict par email par un ralentissement progressif, garder une limite par IP et utiliser un compteur partagé et atomique, par exemple Redis.

## Failles faibles

### F1. Profil sans validation

- **Où :** `app/models/profile.py:6-12`, `app/web/pages/profile.py:191-226`
- **Reproduction (compte jetable) :** enregistrer un poids négatif, un choix inconnu, puis une valeur infinie.
- **Preuve :** ces valeurs sont acceptées. Une valeur infinie provoque une erreur 500 sur `/profile`, `/nutrition`, `/alerts`, `/notifications` et `/planner` jusqu'à la correction du profil. Seul le compte concerné est touché.
- **Portée :** sous SQLite, NaN est relu comme une valeur vide. PostgreSQL n'a pas été testé.
- **Correction :** utiliser `Field(gt=…, le=…, allow_inf_nan=False)` et des `Literal`, avec les mêmes règles pour l'API, le formulaire et l'administration.

### F2. Apports nutritionnels fournis par le client

- **Où :** `app/web/pages/fridge.py:587-633`
- **Reproduction (compte jetable) :** envoyer à `/recipes/consume` des calories négatives, une valeur infinie ou plusieurs fois la même recette.
- **Preuve :** ces envois sont acceptés. Une valeur infinie provoque une erreur 500 sur `/nutrition`, et aucune route ne permet de supprimer l'apport. Le pourcentage est bien borné. L'effet reste limité au compte.
- **Correction :** retrouver les valeurs côté serveur à partir de `meal_id`, n'accepter que des nombres finis et positifs, et éviter les doubles envois avec une clé d'idempotence. Manger deux fois la même recette peut être normal.

### F3. Opérations non atomiques

- **Où :** `app/web/pages/fridge.py:636-658`, `app/web/data.py:230-308`, `app/routers/auth.py:50-63`
- **Reproduction (comptes jetables) :** envoyer au maximum 10 requêtes simultanées vers chaque opération.
- **Preuves :**
  - Restes : 2, 10 et 10 apports créés lors de trois essais, au lieu d'un seul à chaque fois. L'envoi répété une requête après l'autre ne crée pas de doublon.
  - Jour suivant : après 10 requêtes simultanées puis une autre, la date est au 5 décembre au lieu du 14.
  - Inscription avec le même email : une réponse 200 et quatre erreurs 500.
- **Portée :** observé sous SQLite, à vérifier sous PostgreSQL.
- **Correction :** pour les restes, effectuer la suppression et l'ajout dans une seule transaction, et n'ajouter l'apport que si la suppression a bien touché une ligne. Utiliser un verrou ou une mise à jour conditionnelle pour la date. À l'inscription, intercepter `IntegrityError`, annuler la transaction et renvoyer une erreur 4xx.

### F4. Entrées non bornées et erreurs 500

- **Où :** formulaire du frigo (`app/web/pages/fridge.py:331`), planning (`app/web/pages/planner.py:21-47`), profil et administration (`app/web/pages/admin.py:211-258`)
- **Reproduction (comptes jetables) et preuves :**
  - La quantité -5 est acceptée.
  - Une erreur 500 se produit avec la quantité 2^63, l'âge 10^30, un très grand id dans l'URL admin, `start=0001-01-01` ou `9999-12-31` sur `/planner`, ou un âge ou un poids non numérique côté admin.
- **Portée :** la limite de 2^63 dépend de SQLite. Une colonne `INTEGER` PostgreSQL a une limite plus basse (non testé).
- **Correction :** borner les quantités, les ids et les dates, et renvoyer des erreurs 4xx.

### F5. Règles plus faibles côté admin

- **Où :** `app/web/pages/admin.py:235-292`, `create_admin.py:15-16`
- **Reproduction (compte jetable) :** depuis l'administration, définir un mot de passe de 6 caractères, puis un email invalide et un poids négatif.
- **Preuve :** les trois valeurs sont acceptées et le mot de passe permet de se connecter, alors que l'inscription exige 8 caractères. Il faut être admin. `create_admin.py` accepte aussi 6 caractères (script lu, non exécuté).
- **Correction :** utiliser partout les mêmes règles d'email, de mot de passe et de profil, avec une exigence plus forte pour les admins.

### F6. Inscription : énumération, pas de limite ni de vérification

- **Où :** `app/routers/auth.py:50-54`
- **Reproduction :** inscrire deux fois la même adresse en `@example.test`.
- **Preuve :** le message « Email déjà utilisé » révèle que le compte existe. D'après le code, les inscriptions ne sont pas limitées et l'email n'est pas vérifié.
- **Correction :** limiter les inscriptions. Pour masquer l'existence d'un compte, renvoyer une réponse neutre et passer par une vérification de l'email. Changer seulement le message ne suffit pas, car l'inscription renvoie aujourd'hui un jeton.

### F7. Défenses navigateur incomplètes

- **Où :** `app/web/layout.py:207`, `main.py:28-62`
- **Reproduction :** examiner les en-têtes de `/login`, de `/profile` et d'une page 500 contrôlée, ainsi que le HTML généré.
- **Preuves :**
  - Il n'y a pas de CSP, et le script Tailwind vient d'un CDN sans SRI.
  - `/profile` n'a pas de `Cache-Control`.
  - La page 500 testée n'avait pas les en-têtes de sécurité.
  - CORS accepte toutes les origines, mais sans cookies.
- **Correction :** compiler Tailwind et héberger le CSS localement, ajouter une CSP (les scripts intégrés devront utiliser des nonces ou être déplacés dans des fichiers), envoyer `Cache-Control: no-store` sur les pages privées, restreindre CORS et ajouter les en-têtes aux erreurs 500.

### F8. Journal admin limité à 15 entrées

- **Où :** `app/web/pages/admin.py:85` et `140-144`
- **Reproduction :** effectuer une action admin, puis générer plus de 15 nouvelles entrées.
- **Preuve :** à la fin des tests, les suppressions et réinitialisations n'étaient plus visibles dans l'interface. Les actions des utilisateurs alimentent le même journal. Cela ne prouve pas que les entrées sont effacées de la base.
- **Correction :** ajouter une pagination et des filtres, et séparer le journal des admins de celui des utilisateurs.

### F9. Documentation publique et en-tête Host repris

- **Où :** configuration de `FastAPI` dans `main.py:24`
- **Reproduction :** ouvrir `/docs` sans connexion, puis demander `/admin/` avec un en-tête `Host` fictif, sans suivre la redirection.
- **Preuve :** `/docs`, `/redoc` et `/openapi.json` sont publics. La redirection de `/admin/` reprend le Host reçu. L'effet derrière le proxy de production reste à vérifier.
- **Correction :** désactiver la documentation en production si elle est inutile et utiliser `TrustedHostMiddleware` avec les domaines attendus.

## Protections vérifiées

Sauf mention contraire, ces résultats viennent des tests dynamiques de l'agent. Ils ne couvrent pas toutes les entrées possibles.

- **Jetons :** les 8 jetons falsifiés ou invalides ont été refusés (`alg=none`, contenu modifié, clé faible, clé publique des tests, etc.). Ni la clé actuelle ni celle de l'historique n'ont été utilisées.
- **Isolation A/B :** elle a tenu sur le planning, les restes, les notifications et la suppression dans le frigo. D'après le code, les routes du profil utilisent le compte du jeton. La réutilisation d'id décrite en M1 reste une exception.
- **Droits :** `user_a` n'a pas eu accès aux routes admin testées. Les champs en trop sont ignorés dans `/profile/me`, tout comme `is_admin` à l'inscription.
- **Anciennes failles :** la XSS par `new_date` et `expired` sur l'accueil et la fuite du frigo aux visiteurs sur `/alerts` sont corrigées.
- **Pages visiteur :** `/`, `/planner`, `/notifications` et `/admin` redirigent les visiteurs. Les autres pages testées n'affichent pas de données privées. `/fridge` en visiteur a seulement été vérifiée dans le code. M4 reste une exception.
- **Injections :** aucune charge XSS testée n'apparaît brute. L'essai SQL sur `/planner/delete` n'a rien supprimé. Les requêtes de l'application relues passent par l'ORM. Les retours à la ligne sont encodés dans la redirection testée.
- **Fichiers :** aucun des 8 essais de path traversal n'a abouti. Les 104 chemins sondés n'ont pas révélé de fichier sensible.
- **CSRF et clickjacking :** le cookie est `HttpOnly` et `SameSite=Lax`. Les 5 POST testés sans cookie redirigent vers `/login`. La page normale vérifiée envoie `X-Frame-Options: DENY`. Aucun test CSRF n'a été fait dans un navigateur.
- **SSRF (lecture du code) :** les hôtes externes sont fixes. Aucun choix d'hôte par l'utilisateur n'a été trouvé.
- **`.env` :** il est ignoré par git et n'est pas suivi. La session principale ne l'a pas non plus trouvé dans l'historique local.

## Non applicable

D'après la lecture du code, l'application n'a ni Stripe ou autre paiement, ni upload de fichiers, ni front séparé.

## Tests non réalisés

| Test | Raison |
|---|---|
| Force brute dynamique : échecs de connexion, seuil, blocage, concurrence, `X-Forwarded-For`, temps de réponse | Un filtre de sécurité a interrompu l'agent avant ces tests. Ils n'ont pas été relancés. |
| `/planner/consume` : double consommation et concurrence | Remplir le cache nutritionnel demanderait de nombreux appels USDA. Une contrainte unique protège chaque repas planifié, mais supprimer puis recréer le repas pourrait la contourner (à vérifier). |
| `/recipes` connecté, `/planner` et jour suivant avec un frigo non vide, instructions avec un vrai id de recette | Ces cas peuvent appeler des services externes. |
| Charge et déni de service | Exclus du périmètre. |
| PostgreSQL et Scalingo | Exclus du périmètre. Les résultats sous SQLite ne s'y appliquent pas tous. |
| Recherche de CVE sur Scalingo | Non réalisée pendant l’audit initial. Faite ensuite sur OSV pour le poste local et les versions minimales (voir « Failles connues des dépendances »). Les versions de Scalingo restent à vérifier. |
| Tests dans un navigateur | Non réalisés. |
| Suite pytest | Inutile pour cet audit : elle n'a pas été relancée. |

## Incidents et nettoyage

- Les tests ont provoqué plusieurs erreurs 500. `/openapi.json` répondait encore à la fin des tests de l'agent.
- L'analyse d'une ancienne base illisible a échoué, puis a été relancée. L'agent indique avoir supprimé ses copies temporaires des bases. La vérification finale a relu une version uniquement en mémoire.
- `pentest.db` contient des valeurs négatives ou infinies, des dates modifiées et des données rattachées à un autre compte. Ne pas la réutiliser : repartir d'une nouvelle base pour les prochains tests.
- Le dossier temporaire de l'audit, hors du projet, contient des identifiants et des jetons de test. Le supprimer quand il ne sert plus. Les jetons sont signés avec la clé locale. Si une autre base utilise la même clé, ils pourraient y être acceptés pour un compte ayant le même id. Ne pas les partager.

## Plan de correction

1. **Immédiatement (E1, toujours ouverte) :** remplacer la clé JWT si elle a pu être réutilisée, vérifier si les comptes sont réels et restreindre l'accès au dépôt. Organiser ensuite le nettoyage de l'historique.
2. **Comptes et sessions (M1, M2) :** corrigé en local. Il reste à tester sur un PostgreSQL de test, à déployer, puis à chercher les données laissées par d'anciens comptes supprimés.
3. **Appels externes (M3, M4) :** corrigé en local. Il reste à vérifier avec les vrais services, à déployer et à ajuster les plafonds. Limiter les inscriptions (F6) compléterait cette protection.
4. **Robustesse (M5, F1 à F5) :** traité en local. Il reste à tester les requêtes simultanées sur un PostgreSQL de test.
5. **Emails (F6, M5) :** le code est prêt. Il reste à choisir un service SMTP, à le configurer sur Scalingo et à tester un vrai envoi avant la mise en ligne.
6. **Configuration (F7 à F9) :** traité en local. Il reste à définir TRUST_PROXY=1 sur Scalingo, et ALLOWED_HOSTS seulement si le site utilise un autre domaine.
7. **Anciennes données (M1) :** sauvegarder la base, arrêter le site, lancer cleanup_orphans.py et vérifier les nombres avant de décider d’utiliser --apply.

Ajouter un test de non-régression pour chaque correction, puis refaire les vérifications sur une base neuve et sur un PostgreSQL de test.
