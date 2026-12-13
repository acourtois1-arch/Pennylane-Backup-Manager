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

Les mêmes filtres de dates s’appliquent aux données datées dans tous les formats. Le menu Sauvegardes propose les années civiles. La vue Exercices permet aussi de pré-sélectionner les dates réelles d’un exercice Pennylane pour l’archiver. En cas d’erreur d’extraction API, le journal indique le jeu de données concerné et l’année reste disponible pour retenter l’archivage.

## Consulter le grand livre

Ouvrez **Grand livre** dans l'application, choisissez les dates et cliquez sur **Charger depuis Pennylane**. Filtrez les lignes par compte ou par journal et recherchez un libellé, une pièce ou un numéro d'écriture. Cliquez sur la référence pour ouvrir les lignes de l'écriture chargées sur la période. La consultation interroge le dossier associé au jeton enregistré et reste disponible pour les années archivées.

Le droit `ledger_entries:readonly` est nécessaire. Pour afficher les libellés de comptes et les codes et libellés de journaux, ajoutez `ledger_accounts:readonly` et `journals:readonly`. Si l'un de ces deux droits manque, la consultation indique le droit à vérifier et affiche les références disponibles.

L'option **Inclure le grand livre** dans les sauvegardes ajoute également les colonnes du compte et du journal aux CSV et onglets Excel des lignes d'écritures. Les écritures détaillent leur journal et la liste des comptes mouvementés. Les fichiers JSON bruts restent disponibles.

## Consultation comptable et FEC

Le menu **Comptabilité** donne accès à la balance générale, au plan comptable, aux journaux et aux exercices Pennylane. Les comptes et journaux ouvrent le grand livre sur la période choisie. La balance calcule le solde de la période en soustrayant les crédits des débits transmis par Pennylane. Dans le grand livre, le filtre analytique utilise les catégories attribuées aux lignes et le détail d’une écriture donne accès aux lignes rapprochées par lettrage.

Ajoutez les droits `trial_balance:readonly` et `fiscal_years:readonly` pour accéder à la balance et aux exercices. Les journaux, le plan comptable et les lignes du grand livre utilisent respectivement `journals:readonly`, `ledger_accounts:readonly` et `ledger_entries:readonly`.

Dans **Sauvegardes → Formats de sauvegarde**, cochez **Inclure les FEC générés par Pennylane** avec les droits `exports:fec` et `fiscal_years:readonly`. L’application demande à Pennylane de préparer un fichier par exercice (ou portion d’exercice qui correspond aux dates sauvegardées) et l’ajoute tel quel au ZIP sous `fec/`. Pour une sauvegarde courante, les périodes déjà archivées sont exclues et l’exercice en cours est arrêté à la date du jour. Une période partielle produit un export partiel. Si un FEC demandé ne peut pas être récupéré, le journal affiche l’erreur et aucune nouvelle archive n’est publiée.

### Cache des consultations

Les résultats du grand livre et des vues comptables sont conservés en mémoire du serveur pendant quinze minutes, par jeton et par période lorsque la vue dépend de dates. Les filtres, tris et changements de page dans le grand livre restent locaux au navigateur. Cliquez sur **Actualiser depuis Pennylane** pour interroger l’API immédiatement. Ce cache est vidé au redémarrage et n’est pas utilisé pour les sauvegardes.

## Portail d’authentification

Le portail est désactivé à l’installation. Dans **Authentification**, créez le compte administrateur local et cliquez sur **Activer le portail**. Une fois activé, il protège le grand livre, les réglages, les téléchargements et les actions de sauvegarde. Les sauvegardes planifiées continuent de tourner côté serveur.

Le même menu permet de modifier les identifiants ou de désactiver le portail en confirmant le mot de passe actuel. Le compte et l’état du portail sont conservés dans `data/portal.json`. Le mot de passe y est enregistré sous forme de hachage. Les sessions expirent après huit heures et un changement d’identifiants invalide les anciennes sessions.

Si le site est servi uniquement en HTTPS derrière un reverse proxy, vous pouvez définir `PENNYLANE_AUTH_COOKIE_SECURE=1` dans le fichier `.env` de Compose pour forcer le cookie HTTPS. Relancez ensuite le conteneur avec `docker compose up -d`.

En cas d’oubli du mot de passe, arrêtez l’application et renommez `data/portal.json`. Au redémarrage, l’application recrée un état avec le portail désactivé. Depuis un accès local ou un proxy déjà authentifié, créez un nouveau compte dans **Authentification**.

## SFTP en IPv6

IPv4 et IPv6 sont activés par défaut sur le réseau `default` utilisé par `pennylane-backup`. Pour une installation en IPv4 uniquement, remplacez `enable_ipv6: true` par `enable_ipv6: false` dans `docker-compose.yml`. Avec Docker Engine 27 ou ultérieur et les pools par défaut, Docker attribue automatiquement un préfixe IPv6. L’hôte doit disposer d’une sortie IPv6 pour joindre Pennylane ou un serveur SFTP en IPv6.

Pour recréer le réseau d’une installation existante, lancez depuis le dossier du projet :

```bash
docker compose down
docker compose up -d
```

Les réglages et sauvegardes sont conservés dans le dossier `./data`. Côté application, un nom DNS avec uniquement un enregistrement AAAA ou une adresse IPv6 brute sans crochets dans **Hôte SFTP** force l’utilisation d’IPv6. Renseignez le port dans son champ séparé, puis cliquez sur **Tester la connexion SFTP**.

Les requêtes HTTPS vers Pennylane utilisent le DNS et les familles d’adresses disponibles dans le conteneur. En IPv6 uniquement, les hôtes qui servent les PDF et les FEC doivent aussi être accessibles depuis le conteneur.

### Docker ne trouve aucun pool IPv6

Si Docker affiche `could not find an available, non-overlapping IPv6 address pool`, remplacez le bloc `networks` de `docker-compose.yml` par celui-ci pour attribuer un préfixe local explicite :

```yaml
networks:
  default:
    enable_ipv6: true
    ipam:
      config:
        - subnet: fd86:4c2b:1739:a911::/64
```

Choisissez un autre préfixe ULA `/64` si celui de l’exemple est déjà utilisé. Relancez les commandes ci-dessus après ce changement. Avec Compose v1, utilisez `docker-compose` à la place de `docker compose`.

### Sortie IPv6 sur Docker Engine 20.10

Un sous-réseau local (`fd…`) permet d’attribuer des adresses IPv6 aux conteneurs. Pour joindre un serveur SFTP sur Internet, le réseau bridge doit aussi acheminer ces paquets vers l’extérieur. Le cas constaté sur Docker Engine 20.10.24 était le suivant : la création du réseau réussissait avec un préfixe explicite, le port SFTP répondait en IPv6 depuis l’hôte et le même test expirait depuis le conteneur.

Pour reproduire ce diagnostic, remplacez l’adresse et le port ci-dessous puis exécutez le même test sur l’hôte et dans le conteneur :

```bash
SFTP_IPV6='2001:db8::1234' # Exemple à remplacer
SFTP_PORT=22

ip -6 route get "$SFTP_IPV6"
TEST='import socket, sys
with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as conn:
    conn.settimeout(5)
    conn.connect((sys.argv[1], int(sys.argv[2])))
    print("TCP IPv6 OK", conn.getpeername())'
python3 -c "$TEST" "$SFTP_IPV6" "$SFTP_PORT"
docker compose exec -T pennylane-backup python -c "$TEST" "$SFTP_IPV6" "$SFTP_PORT"
```

Sous Docker Engine 20.10, la gestion des règles `ip6tables` par Docker requiert les options `"experimental": true` et `"ip6tables": true` dans la configuration du démon. Cette piste est documentée pour une reprise ultérieure. Sur l’installation testée, les options expérimentales n’ont pas été activées et le transfert SFTP de l’application est resté en IPv4. Docker Engine 27 a rendu `ip6tables` non expérimental et l’a activé par défaut pour les bridges Linux. [Notes de version Docker Engine 27](https://docs.docker.com/engine/release-notes/27/)

Si la route par défaut de l’hôte est apprise via des annonces du routeur (`proto ra`), vérifiez la configuration de l’interface de sortie avant d’activer le transfert IPv6. Sur Linux, `net.ipv6.conf.<interface>.accept_ra=2` permet de continuer à accepter ces annonces lorsque le transfert est actif. Après une reconfiguration, vérifiez la route de l’hôte, les règles de NAT IPv6 du bridge et le test TCP depuis le conteneur. [Documentation réseau du noyau Linux](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)

## Sécurité et persistance

* Toutes vos configurations (`config.json`) et vos archives (`.zip`) sont stockées localement dans le dossier `./data`, ignoré par Git.
* Veillez à restreindre l'accès au port `5000` à votre réseau local (LAN/VPN) ou derrière un reverse-proxy authentifié.

## Licence

Ce projet est distribué sous [licence MIT](LICENSE).
