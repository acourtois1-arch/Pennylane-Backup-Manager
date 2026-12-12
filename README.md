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
├── .gitignore
├── README.md
└── templates/
    └── index.html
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

## Sécurité et persistance

* Toutes vos configurations (`config.json`) et vos archives (`.zip`) sont stockées localement dans le dossier `./data`, ignoré par Git.
* Veillez à restreindre l'accès au port `5000` à votre réseau local (LAN/VPN) ou derrière un reverse-proxy authentifié.
