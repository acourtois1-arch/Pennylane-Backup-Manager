# Pennylane Backup Manager

Application web conteneurisée permettant d'exporter automatiquement l'ensemble de vos données comptables depuis l'API V2 de Pennylane (factures PDF clients/fournisseurs, écritures comptables, transactions bancaires, tiers) et de les archiver localement ou vers un serveur SFTP.

## Structure du projet

```text
pennylane-backup/
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── app.py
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

## Sécurité et persistance

* Toutes vos configurations (`config.json`) et vos archives (`.zip`) sont stockées localement dans le dossier `./data`, ignoré par Git.
* Veillez à restreindre l'accès au port `5000` à votre réseau local (LAN/VPN) ou derrière un reverse-proxy authentifié.
