# Pennylane Backup Manager

Application web conteneurisée permettant d'exporter automatiquement vos factures, transactions et données comptables depuis l'API V2 de Pennylane (factures PDF clients/fournisseurs, écritures comptables, transactions bancaires, tiers) et de les archiver localement ou vers un serveur SFTP.

## Structure du projet

```text
pennylane-backup/
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── app.py
├── backup_exports.py
├── portal_auth.py
├── .gitignore
├── README.md
└── templates/
    ├── index.html
    ├── grand_livre.html
    └── authentification.html
```

## Démarrage rapide

1. Clonez ce dépôt sur votre serveur ou NAS.
2. Lancez la construction et le démarrage du conteneur :

```bash
docker compose up -d --build
```

3. Ouvrez votre navigateur sur `http://IP-DE-VOTRE-SERVEUR:5000`.
4. Renseignez votre **Token API Pennylane** (Lecture seule V2) et vos paramètres SFTP optionnels, puis cliquez sur **Enregistrer la configuration**.

## Formats et grand livre

Chaque sauvegarde, manuelle ou planifiée, contient les données JSON dans un ZIP. Dans **Formats de sauvegarde**, activez les fichiers CSV (UTF-8 avec BOM, séparateur point-virgule, un fichier par jeu de données sous `csv/`) ou le classeur `pennylane.xlsx` (un onglet filtrable par jeu de données). Les deux options sont cochées par défaut.

Les transactions bancaires comptabilisées et non archivées sont récupérées avec `transactions:readonly`. Le droit `ledger_entries:readonly` permet de lire les lignes d’écritures. Activez **Inclure le grand livre** avec les droits supplémentaires `ledger_accounts:readonly` et `journals:readonly`. L’export de consultation associe les lignes d’écriture aux comptes et aux journaux, les trie par compte puis par date et reprend les références de pièces et les montants débit/crédit fournis par l’API. Pour le FEC réglementaire, utilisez l’export FEC de Pennylane.

Les mêmes filtres par année civile s’appliquent aux données datées dans tous les formats. En cas d’erreur d’extraction API, le journal indique le jeu de données concerné et l’année reste disponible pour retenter l’archivage.

## Consulter le grand livre

Ouvrez **Grand livre** dans l'application, choisissez les dates et cliquez sur **Charger depuis Pennylane**. Filtrez les lignes par compte ou par journal et recherchez un libellé, une pièce ou un numéro d'écriture. Cliquez sur la référence pour ouvrir les lignes de l'écriture chargées sur la période. La consultation interroge le dossier associé au jeton enregistré et reste disponible pour les années archivées.

Le droit `ledger_entries:readonly` est nécessaire. Pour afficher les libellés de comptes et les codes et libellés de journaux, ajoutez `ledger_accounts:readonly` et `journals:readonly`. Si l'un de ces deux droits manque, la consultation indique le droit à vérifier et affiche les références disponibles.

L'option **Inclure le grand livre** dans les sauvegardes ajoute également les colonnes du compte et du journal aux CSV et onglets Excel des lignes d'écritures. Les écritures détaillent leur journal et la liste des comptes mouvementés. Les fichiers JSON bruts restent disponibles.

## Portail d’authentification

Le portail est désactivé à l’installation. Dans **Authentification**, créez le compte administrateur local et cliquez sur **Activer le portail**. Une fois activé, il protège le grand livre, les réglages, les téléchargements et les actions de sauvegarde. Les sauvegardes planifiées continuent de tourner côté serveur.

Le même menu permet de modifier les identifiants ou de désactiver le portail en confirmant le mot de passe actuel. Le compte et l’état du portail sont conservés dans `data/portal.json`. Le mot de passe y est enregistré sous forme de hachage. Les sessions expirent après huit heures et un changement d’identifiants invalide les anciennes sessions.

Si le site est servi uniquement en HTTPS derrière un reverse proxy, vous pouvez définir `PENNYLANE_AUTH_COOKIE_SECURE=1` dans le fichier `.env` de Compose pour forcer le cookie HTTPS. Relancez ensuite le conteneur avec `docker compose up -d`.

En cas d’oubli du mot de passe, arrêtez l’application et renommez `data/portal.json`. Au redémarrage, l’application recrée un état avec le portail désactivé. Depuis un accès local ou un proxy déjà authentifié, créez un nouveau compte dans **Authentification**.

## Sécurité et persistance

* Toutes vos configurations (`config.json`) et vos archives (`.zip`) sont stockées localement dans le dossier `./data`, ignoré par Git.
* Veillez à restreindre l'accès au port `5000` à votre réseau local (LAN/VPN) ou derrière un reverse-proxy authentifié.
