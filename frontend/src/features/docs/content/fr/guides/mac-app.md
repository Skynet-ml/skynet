[Voir toutes les plateformes](/download)

L'app Mac Skynet exécute Skynet sur votre propre ordinateur. Lors des exécutions locales, votre propre clé de fournisseur paie les appels de modèle, et Skynet ne facture aucuns frais de modèle. Un agent de code, comme le proposeur, peut s'exécuter sur une CLI de code connectée sur votre Mac, et l'abonnement de votre CLI le paie. Vous pouvez aussi associer l'app à votre compte Skynet hébergé.

## Prérequis

- Un Mac avec Apple silicon et macOS 26 ou plus récent. Il n'existe pas de version pour Intel.
- Pas de Docker. L'app inclut l'environnement `container` d'Apple. Il exécute Postgres et le sandbox de chaque job, chacun dans sa propre VM Linux légère. Vous n'avez pas besoin de mot de passe administrateur.
- Une connexion réseau au premier lancement. L'app télécharge un noyau Linux et l'image Postgres.
- Une CLI de code, connectée :
  - Claude Code (`claude`) 2.1.226 ou plus récent, ou
  - Codex (`codex`) 0.160.0 ou plus récent.

> [!WARNING]
> Codex doit utiliser une connexion ChatGPT. Une connexion avec une clé API ne compte pas. Une connexion conservée dans le trousseau macOS ne compte pas non plus.

### Configurer Codex

Codex doit conserver ses identifiants dans un fichier. Effectuez ces étapes avant le premier lancement :

1. Ouvrez `~/.codex/config.toml` et ajoutez cette ligne :

```toml
cli_auth_credentials_store = "file"
```

2. Connectez-vous avec votre compte ChatGPT :

```bash
codex login
```

## Installer l'app

Les builds sont signés ad hoc et ne sont pas notariés. macOS les bloque tant que vous n'avez pas retiré l'attribut de quarantaine.

1. Ouvrez le fichier `.dmg`.
2. Faites glisser **Skynet** dans **Applications**.
3. Exécutez cette commande dans le Terminal :

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. Ouvrez Skynet depuis **Applications**.

> [!NOTE]
> Le premier lancement prend plusieurs minutes. L'app télécharge le noyau Linux et l'image Postgres, charge l'image du sandbox et installe les paquets Python.

## Ce qui se passe au lancement

L'app effectue ces étapes dans l'ordre :

1. Elle lit le `PATH` de votre shell de connexion, pour trouver votre CLI.
2. Elle vérifie macOS et démarre l'environnement `container` d'Apple inclus. Ensuite, elle vérifie votre CLI de code.
3. Elle démarre une base de données Postgres locale dans sa propre VM Linux.
4. Elle charge l'image de sandbox incluse `skynet-local-sandbox`. Chaque job s'exécute dans sa propre VM Linux.
5. Elle met à jour le schéma de la base de données.
6. Elle démarre l'API locale et l'application web, et affiche l'application web dans la fenêtre.

### Vérifications de démarrage

L'app affiche une liste de vérifications : **Container runtime**, **Coding CLI**, **Signed in**, **Usage limit**, **Local services** et **Account**. Si une vérification échoue, l'app affiche un écran qui vous indique quoi faire :

| Écran                            | Que faire                                                                                             |
| -------------------------------- | ----------------------------------------------------------------------------------------------------- |
| **Update macOS**                 | Passez à macOS 26 ou plus récent.                                                                     |
| **Start the container runtime**  | Vérifiez votre connexion réseau. Le premier démarrage télécharge le noyau Linux.                      |
| **The sandbox image is missing** | Installez une version complète de l'app.                                                              |
| **Install a coding CLI**         | Installez Claude Code ou Codex.                                                                       |
| **Update your coding CLI**       | Mettez à jour la CLI vers la version minimale indiquée plus haut.                                     |
| **Sign in to your CLI**          | Connectez-vous à la CLI dans le Terminal.                                                             |
| **Usage limit reached**          | Attendez l'heure de réinitialisation. De nouvelles tâches peuvent démarrer après la réinitialisation. |

Cliquez sur **Check again** après avoir corrigé le problème. Cliquez sur **Open logs** pour voir les fichiers journaux. Sur l'écran **Usage limit reached**, vous pouvez cliquer sur **Open Skynet anyway**.

## Transférer vos données depuis Docker

Les versions précédentes de l'app gardaient la base de données dans Docker. Au premier lancement d'une nouvelle version, l'app copie ces données une seule fois. Elle ne modifie pas les données dans Docker.

- Si Docker tourne et contient votre ancienne base de données, l'app copie les données dans sa nouvelle base de données.
- Si Docker est arrêté ou n'est pas installé, l'app affiche un avis. Pour copier les données, démarrez Docker Desktop, puis cliquez sur **Try again**. Pour démarrer avec une base de données vide, cliquez sur **Try again** et laissez Docker arrêté.
- Si la copie échoue, corrigez le problème et cliquez sur **Try again**. Ou cliquez sur **Start without old data**. Les anciennes données restent dans Docker.

Si vous avez démarré avec une base de données vide, un lancement ultérieur avec Docker en marche affiche l'écran **Choose your database** :

- **Keep the current database** garde la base de données que vous utilisez maintenant.
- **Replace with the earlier data** la remplace par les données de Docker.

Avant un remplacement, l'app enregistre une sauvegarde de la base de données actuelle dans le dossier `backups/` de `~/Library/Application Support/Skynet`. Si le remplacement échoue, l'app remet la sauvegarde en place. Si l'app s'arrête pendant un remplacement, le lancement suivant remet la sauvegarde en place.

> [!NOTE]
> Après la copie, vous pouvez supprimer les anciennes données avec `docker volume rm skynet-local-pgdata`. Ensuite, vous pouvez désinstaller Docker Desktop.

## Exécutions locales

Lors des exécutions locales, le modèle d'optimisation utilise votre propre clé de fournisseur. Le menu des modèles affiche les modèles des clés que vous avez enregistrées et qui sont vérifiées. La note du budget précise : « Votre clé de fournisseur paie les appels au modèle. Un agent de code sur votre forfait CLI utilise ce forfait. Skynet ne facture rien. » Sans clé vérifiée, le menu est vide et l'indication précise : « Ajoutez une clé de fournisseur pour choisir un modèle. Votre clé paie ; Skynet ne facture rien. » Pour ajouter une clé, sélectionnez le bouton en forme de clé à côté de l'indication (**Gérer les clés**).

Dans l'app, les CLI s'appellent **Claude Code** et **Codex**.

> [!NOTE]
> L'app retire les clés API de l'environnement des processus qu'elle démarre. Ainsi, la CLI utilise votre abonnement, et non une clé API.

### Exécuter le proposeur sur votre CLI

Le paramètre **Exécuter le proposeur sur ma CLI** détermine où s'exécute l'agent proposeur. Les choix sont **Moteur de l'agent (par défaut)** et **Désactivé (proposeur isolé)**.

**Accès du proposeur** définit ce à quoi la CLI peut accéder :

- **Espace de travail uniquement** est la valeur par défaut. Ce mode s'appuie sur la sandbox propre à chaque CLI.
- **Accès complet** exécute la CLI avec vos privilèges d'utilisateur.

> [!WARNING]
> Avec **Accès complet**, la CLI peut lire, modifier et supprimer tous les fichiers auxquels vous avez accès, et accéder au réseau. Le mode acceptEdits de Claude n'isole pas le réseau, même avec **Espace de travail uniquement**.

## Associer votre compte Skynet

Vous avez besoin d'un compte Skynet pour utiliser l'app. Quand vous vous connectez, l'app associe ce Mac à votre compte.

### Se connecter sur ce Mac

1. Cliquez sur **Get started**.
2. À l'étape **Sign in to Skynet**, cliquez sur **Continue with Google** ou **Continue with GitHub**. Votre navigateur par défaut s'ouvre. Connectez-vous-y, puis cliquez sur **Continuer vers l’app Mac**. Le navigateur vous ramène à l'app.
3. Ou saisissez votre adresse e-mail et cliquez sur **Continue with email**. Saisissez le code que Skynet vous envoie, puis cliquez sur **Verify code**. Si votre compte utilise une app d'authentification, saisissez aussi son code.

Si la connexion échoue, l'app affiche l'erreur. Réessayez.

Une fois associé, le Mac peut :

- Voir votre nom et votre e-mail.
- Voir votre solde.
- Synchroniser vos exécutions avec votre compte.
- Utiliser des modèles hébergés, payés sur votre solde.
- Utiliser vos sources de données connectées.
- Rechercher et naviguer sur le web par l'intermédiaire de Skynet.

L'association utilise un parcours de connexion sécurisé (OAuth avec PKCE). L'app stocke ses jetons chiffrés sur votre Mac. Quand vous dissociez le Mac, Skynet révoque les jetons.

### Limites de l'association

| Limite                              | Valeur                                    |
| ----------------------------------- | ----------------------------------------- |
| Mac associés par compte             | 10                                        |
| Durée de vie du jeton d'accès       | 1 heure, puis l'app le renouvelle         |
| Délai d'inactivité de l'association | 30 jours sans utilisation                 |
| Durée maximale de l'association     | 365 jours                                 |

Après le délai d'inactivité ou la durée maximale, associez à nouveau le Mac.

### État de l'association

L'app affiche l'un de ces états : **Mode local**, **Connecté sur cet ordinateur**, **Se connecter pour synchroniser** ou **Connecté (hors ligne)**.

## Services et données locaux

Tous les services locaux n'écoutent que sur `127.0.0.1` :

| Service         | Plage de ports  |
| --------------- | --------------- |
| API             | 48100 à 48119   |
| Application web | 48120 à 48139   |

L'app conserve ses données dans `~/Library/Application Support/Skynet`. Le dossier `logs/` contient `desktop.log`, `api.log`, `frontend.log`, `migrate.log` et `sandbox-build.log`.

Quand vous quittez l'app, elle arrête l'app web, l'API, Postgres et toutes les VM de sandbox des jobs.

### Réinitialiser l'app

> [!WARNING]
> Ces commandes suppriment toutes les données locales, y compris vos exécutions et jeux de données locaux.

Quittez d'abord l'app. Puis exécutez :

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## Étapes suivantes

- [Lancer une exécution](/docs/guides/submit).
- Lisez la page sur la [facturation](/docs/concepts/billing) pour les modèles hébergés.
- Lisez [Sécurité](/docs/security).
