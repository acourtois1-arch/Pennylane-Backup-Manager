import os
import tempfile
import io
import json
import time
import shutil
import threading
from datetime import date, datetime
from decimal import InvalidOperation
from hashlib import sha256
import requests
import paramiko
from flask import Flask, render_template, request, jsonify, send_from_directory
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from accounting import archive_period, balance_rows, display_period, download_fec, fec_periods, fiscal_periods
from backup_exports import TABLE_NAMES, build_general_ledger, write_tabular_exports
from consultation_cache import ConsultationCache
from portal_auth import init_portal

app = Flask(__name__)

DATA_DIR = "data"
os.makedirs(DATA_DIR, exist_ok=True)
init_portal(app, DATA_DIR)

CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
os.makedirs(BACKUP_DIR, exist_ok=True)

backup_status = {
    "running": False,
    "progress": 0,
    "message": "Prêt",
    "logs": []
}

backup_lock = threading.Lock()
consultation_cache = ConsultationCache()

scheduler = BackgroundScheduler(timezone="Europe/Paris")
scheduler.start()

def load_config():
    defaults = {
        "api_token": "",
        "download_customer_pdfs": True,
        "download_supplier_pdfs": True,
        "export_csv": True,
        "export_xlsx": True,
        "export_general_ledger": False,
        "export_fec": False,
        "archived_years": [],
        "sftp_enabled": False,
        "sftp_host": "",
        "sftp_port": 22,
        "sftp_user": "",
        "sftp_auth_type": "password",
        "sftp_pass": "",
        "sftp_key": "",
        "sftp_passphrase": "",
        "sftp_path": "/backups/pennylane",
        "schedule_enabled": False,
        "schedule_freq": "weekly",
        "schedule_day": "sun",
        "schedule_time": "02:00",
        "retention_count": 10
    }
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
            defaults.update(saved)
    return defaults

def save_config(data):
    existing = load_config()
    # Préserver la liste des années archivées si non fournie par le formulaire
    if "archived_years" not in data:
        data["archived_years"] = existing.get("archived_years", [])
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def log_msg(msg):
    timestamp = datetime.now().strftime("%H:%M:%S")
    backup_status["message"] = msg
    backup_status["logs"].append(f"[{timestamp}] {msg}")

def cleanup_old_backups(retention_count):
    try:
        retention = int(retention_count)
        if retention <= 0:
            return
        files = sorted(
            [f for f in os.listdir(BACKUP_DIR) if f.startswith("pennylane_backup_") and f.endswith(".zip")],
            reverse=True
        )
        for old_file in files[retention:]:
            os.remove(os.path.join(BACKUP_DIR, old_file))
            log_msg(f"Rotation : ancienne archive supprimée ({old_file})")
    except Exception as e:
        log_msg(f"Avertissement rotation archives : {e}")

class PennylaneRequestError(RuntimeError):
    def __init__(self, endpoint, status_code):
        self.status_code = status_code
        scopes = {
            "ledger_entry_lines": "ledger_entries",
            "ledger_entries": "ledger_entries",
            "ledger_accounts": "ledger_accounts",
            "journals": "journals",
            "trial_balance": "trial_balance",
            "fiscal_years": "fiscal_years",
        }
        hint = ""
        if status_code == 403:
            scope = scopes.get(endpoint.split("/", 1)[0])
            hint = f" Vérifiez le droit {scope}:readonly du jeton." if scope else " Vérifiez les droits en lecture du jeton."
        elif status_code == 401:
            hint = " Vérifiez le jeton Pennylane enregistré."
        super().__init__(f"{endpoint} : erreur Pennylane HTTP {status_code}.{hint}")


def fetch_all_paginated(endpoint, headers, *, filters=None, extra_params=None, on_rate_limit=None):
    url = f"https://app.pennylane.com/api/external/v2/{endpoint}"
    items = []
    params = {"limit": 1000 if endpoint in {"ledger_accounts", "trial_balance"} else 100}
    if extra_params:
        params.update(extra_params)
    if filters:
        params["filter"] = json.dumps(filters, separators=(",", ":"))
    seen_cursors = set()
    retries = 0

    while True:
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=30)
        except requests.RequestException as exc:
            raise RuntimeError(f"{endpoint} : erreur réseau Pennylane.") from exc

        if resp.status_code == 429 and retries < 3:
            retries += 1
            retry_after = resp.headers.get("Retry-After", "")
            delay = min(60, max(1, int(retry_after))) if retry_after.isascii() and retry_after.isdigit() else 5
            if on_rate_limit:
                on_rate_limit(f"Limite API Pennylane sur {endpoint}, nouvel essai dans {delay} s.")
            time.sleep(delay)
            continue
        if resp.status_code != 200:
            raise PennylaneRequestError(endpoint, resp.status_code)

        retries = 0
        try:
            data = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"{endpoint} : Pennylane n'a pas renvoyé du JSON.") from exc
        batch = data.get("items") if isinstance(data, dict) else None
        if not isinstance(batch, list) or not isinstance(data.get("has_more"), bool):
            raise RuntimeError(f"{endpoint} : réponse de pagination Pennylane inattendue.")
        items.extend(batch)
        if not data["has_more"]:
            return items
        cursor = data.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise RuntimeError(f"{endpoint} : curseur de pagination Pennylane manquant ou répété.")
        seen_cursors.add(cursor)
        params["cursor"] = cursor
        time.sleep(0.25)

def extract_record_date(rec):
    date_keys = ("date", "issue_date", "created_at", "deadline")
    for k in date_keys:
        val = rec.get(k)
        if isinstance(val, str):
            try:
                return date.fromisoformat(val[:10])
            except ValueError:
                continue
    return None

def download_file(url, dest_path):
    if not url:
        return
    try:
        r = requests.get(url, stream=True, timeout=15)
        if r.status_code == 200:
            with open(dest_path, "wb") as f:
                for chunk in r.iter_content(1024):
                    f.write(chunk)
        time.sleep(0.15)
    except Exception as e:
        log_msg(f"Échec téléchargement PDF : {e}")

def load_private_key(key_str, passphrase=None):
    pwd = passphrase if passphrase else None
    key_classes = [paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey]
    last_err = None
    for cls in key_classes:
        try:
            return cls.from_private_key(io.StringIO(key_str.strip()), password=pwd)
        except Exception as e:
            last_err = e
    raise ValueError(f"Clé privée SSH invalide ou passphrase incorrecte ({last_err})")

def connect_sftp(config):
    host = config.get("sftp_host", "").strip()
    port = int(config.get("sftp_port") or 22)
    user = config.get("sftp_user", "").strip()
    if not host or not user:
        raise ValueError("Hôte SFTP ou utilisateur manquant.")

    transport = paramiko.Transport((host, port))
    if config.get("sftp_auth_type") == "key":
        key_str = config.get("sftp_key", "")
        if not key_str.strip():
            transport.close()
            raise ValueError("Clé privée SSH manquante.")
        pkey = load_private_key(key_str, config.get("sftp_passphrase"))
        transport.connect(username=user, pkey=pkey)
    else:
        transport.connect(username=user, password=config.get("sftp_pass", ""))

    sftp = paramiko.SFTPClient.from_transport(transport)
    return transport, sftp

def upload_sftp(local_file, config):
    log_msg(f"Connexion SFTP vers {config['sftp_host']}...")
    transport, sftp = connect_sftp(config)
    try:
        remote_dir = config.get("sftp_path", "/backups/pennylane").rstrip("/")
        remote_file = f"{remote_dir}/{os.path.basename(local_file)}"
        try:
            sftp.stat(remote_dir)
        except FileNotFoundError:
            sftp.mkdir(remote_dir)
        sftp.put(local_file, remote_file)
        log_msg(f"Transfert SFTP réussi : {remote_file}")
    finally:
        sftp.close()
        transport.close()

def run_backup_task(fiscal_year=None):
    if not backup_lock.acquire(blocking=False):
        return
    backup_status.update(running=True, progress=5, logs=[])
    try:
        config = load_config()
        token = config["api_token"]
        if not token:
            raise RuntimeError("Token API manquant.")

        archived_years = [str(y) for y in config["archived_years"]]
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        prefix = f"pennylane_archive_{fiscal_year}" if fiscal_year else "pennylane_backup"

        if fiscal_year:
            log_msg(f"Démarrage de l’archivage pour {display_period(fiscal_year)}...")
        else:
            log_msg("Démarrage de la sauvegarde courante Pennylane...")
            if archived_years:
                log_msg(f"Périodes archivées exclues : {', '.join(map(display_period, sorted(archived_years)))}")

        with tempfile.TemporaryDirectory(dir=BACKUP_DIR, prefix="temp_") as temp_dir:
            work_dir = os.path.join(temp_dir, "files")
            os.makedirs(work_dir)
            datasets = collect_backup_data(config, headers, fiscal_year, archived_years)
            for endpoint, records in datasets.items():
                with open(os.path.join(work_dir, f"{endpoint}.json"), "w", encoding="utf-8") as stream:
                    json.dump(records, stream, ensure_ascii=False, indent=2)

            backup_status["progress"] = 82
            if config["export_csv"] or config["export_xlsx"]:
                log_msg("Génération des exports CSV et Excel sélectionnés...")
                write_tabular_exports(work_dir, datasets, config["export_csv"], config["export_xlsx"])

            for endpoint, directory, enabled, progress in (
                ("customer_invoices", "pdf_factures_clients", config["download_customer_pdfs"], 85),
                ("supplier_invoices", "pdf_factures_fournisseurs", config["download_supplier_pdfs"], 90),
            ):
                if not enabled:
                    continue
                backup_status["progress"] = progress
                log_msg(f"Téléchargement des PDF : {TABLE_NAMES[endpoint]}...")
                pdf_dir = os.path.join(work_dir, directory)
                os.makedirs(pdf_dir)
                for invoice in datasets[endpoint]:
                    file_url = invoice.get("public_file_url") or invoice.get("file_url")
                    number = str(invoice.get("invoice_number") or invoice.get("id")).replace("/", "-")
                    if file_url:
                        download_file(file_url, os.path.join(pdf_dir, f"{number}.pdf"))

            if config["export_fec"]:
                backup_status["progress"] = 93
                exercises = fiscal_periods(fetch_all_paginated("fiscal_years", headers, on_rate_limit=log_msg))
                if not exercises:
                    raise RuntimeError("FEC : aucun exercice fiscal renvoyé par Pennylane.")
                requested = archive_period(fiscal_year) if fiscal_year else None
                excluded = [] if requested else [archive_period(key) for key in archived_years]
                periods = fec_periods(exercises, requested, excluded, datetime.now(scheduler.timezone).date())
                if not periods:
                    log_msg("FEC : aucun exercice sur la période à sauvegarder.")
                for start, end in periods:
                    log_msg(f"Génération du FEC Pennylane du {start:%d/%m/%Y} au {end:%d/%m/%Y}...")
                    name = download_fec(work_dir, headers, start, end)
                    log_msg(f"FEC téléchargé : {name}")

            backup_status["progress"] = 95
            log_msg("Compression de l'archive ZIP...")
            temporary_zip = shutil.make_archive(os.path.join(temp_dir, "backup"), "zip", work_dir)
            zip_path = os.path.join(BACKUP_DIR, f"{prefix}_{timestamp}.zip")
            os.replace(temporary_zip, zip_path)

        if config["sftp_enabled"] and config["sftp_host"]:
            upload_sftp(zip_path, config)

        if fiscal_year:
            latest_cfg = load_config()
            years_set = set(str(y) for y in latest_cfg["archived_years"])
            years_set.add(str(fiscal_year))
            latest_cfg["archived_years"] = sorted(years_set)
            save_config(latest_cfg)
            log_msg(f"Période {display_period(fiscal_year)} exclue des futures sauvegardes courantes.")
        else:
            cleanup_old_backups(config["retention_count"])

        backup_status["progress"] = 100
        log_msg(f"Opération terminée avec succès : {os.path.basename(zip_path)}")
    except Exception as exc:
        log_msg(f"Erreur critique : {exc}")
    finally:
        backup_status["running"] = False
        backup_lock.release()


def collect_backup_data(config, headers, fiscal_year, archived_years):
    dated_endpoints = (
        "customer_invoices", "supplier_invoices", "transactions", "ledger_entry_lines",
    )
    endpoints = [*dated_endpoints, "customers", "suppliers", "products"]
    if config["export_general_ledger"]:
        endpoints.extend(("ledger_entries", "ledger_accounts", "journals"))

    datasets = {}
    for position, endpoint in enumerate(endpoints):
        backup_status["progress"] = 10 + 70 * position // len(endpoints)
        log_msg(f"Extraction : {TABLE_NAMES[endpoint]}...")
        datasets[endpoint] = fetch_all_paginated(endpoint, headers, on_rate_limit=log_msg)

    if config["export_general_ledger"]:
        datasets["grand_livre"] = build_general_ledger(
            datasets["ledger_entry_lines"], datasets["ledger_entries"],
            datasets["ledger_accounts"], datasets["journals"],
        )
        # Les lignes sans date propre peuvent reprendre celle de l'écriture parente.
        ledger_dates = {row["ID ligne"]: row["Date"] for row in datasets["grand_livre"]}
        dated_endpoints += ("ledger_entries", "grand_livre")
    else:
        ledger_dates = {}

    current_period = archive_period(fiscal_year) if fiscal_year else None
    excluded = [archive_period(key) for key in archived_years] if not current_period else []
    for endpoint in dated_endpoints:
        if not current_period and not excluded:
            continue
        selected = []
        for record in datasets[endpoint]:
            if endpoint == "grand_livre":
                record_date = extract_record_date({"date": record["Date"]})
            elif endpoint == "ledger_entry_lines":
                record_date = extract_record_date({"date": record.get("date") or ledger_dates.get(record.get("id"))})
            else:
                record_date = extract_record_date(record)
            if current_period:
                include = record_date and current_period[0] <= record_date <= current_period[1]
            else:
                include = record_date is None or not any(start <= record_date <= end for start, end in excluded)
            if include:
                selected.append(record)
        datasets[endpoint] = selected

    for endpoint, records in datasets.items():
        log_msg(f"{TABLE_NAMES[endpoint]} : {len(records)} enregistrements conservés.")
    return datasets

def apply_schedule(config):
    if scheduler.get_job("auto_backup"):
        scheduler.remove_job("auto_backup")

    if not config.get("schedule_enabled"):
        return

    time_str = config.get("schedule_time", "02:00")
    try:
        hour, minute = map(int, time_str.split(":"))
    except ValueError:
        hour, minute = 2, 0

    freq = config.get("schedule_freq", "weekly")
    if freq == "daily":
        trigger = CronTrigger(hour=hour, minute=minute, timezone="Europe/Paris")
    elif freq == "monthly":
        trigger = CronTrigger(day=1, hour=hour, minute=minute, timezone="Europe/Paris")
    else:
        day_of_week = config.get("schedule_day", "sun")
        trigger = CronTrigger(day_of_week=day_of_week, hour=hour, minute=minute, timezone="Europe/Paris")

    scheduler.add_job(
        run_backup_task,
        trigger=trigger,
        id="auto_backup",
        replace_existing=True
    )

apply_schedule(load_config())

@app.route("/")
def index():
    config = load_config()
    files = sorted(
        [f for f in os.listdir(BACKUP_DIR) if f.endswith(".zip")],
        reverse=True
    )
    job = scheduler.get_job("auto_backup")
    next_run = job.next_run_time.strftime("%d/%m/%Y à %H:%M") if job and job.next_run_time else None
    current_year = datetime.now().year
    years = list(range(current_year, current_year - 7, -1))
    exercise = request.args.get("exercice", "")
    try:
        exercise_label = display_period(exercise) if "_a_" in exercise else ""
    except ValueError:
        exercise_label = ""
    return render_template(
        "index.html", config=config, files=files, next_run=next_run, years=years,
        exercise=exercise if exercise_label else "", exercise_label=exercise_label,
        display_period=display_period,
    )

@app.get("/grand-livre")
def general_ledger():
    today = datetime.now(scheduler.timezone).date()
    try:
        start, end = request_period()
    except ValueError:
        start, end = today.replace(month=1, day=1), today
    return render_template(
        "grand_livre.html", start_date=start, end_date=end,
        account=request.args.get("compte", ""), account_alias=request.args.get("compte_formate", ""),
        account_prefix=request.args.get("prefixe") == "1", journal=request.args.get("journal", ""),
    )


@app.get("/api/grand-livre")
def general_ledger_data():
    response_headers = {"Cache-Control": "no-store"}
    try:
        start_date, end_date = request_period()
    except ValueError:
        return {"error": "Choisissez une période valide."}, 400, response_headers

    token = load_config()["api_token"].strip()
    if not token:
        return {"error": "Enregistrez le jeton API dans Sauvegardes."}, 400, response_headers

    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    try:
        return cached_consultation(
            token, ("grand-livre", start_date, end_date),
            lambda: load_ledger(headers, start_date, end_date),
        )
    except RuntimeError as exc:
        return {"error": str(exc)}, 502, response_headers


def cached_consultation(token, key, load):
    fingerprint = sha256(token.encode()).digest()
    snapshot, hit = consultation_cache.get(
        (fingerprint, *key), lambda: app.json.dumps(load()).encode("utf-8"),
        refresh=request.args.get("actualiser") == "1",
    )
    return app.response_class(snapshot.body, mimetype="application/json", headers={
        "Cache-Control": "no-store",
        "X-Pennylane-Cache": "HIT" if hit else "MISS",
        "X-Pennylane-Fetched-At": snapshot.fetched_at,
    })


def load_ledger(headers, start_date, end_date):
    filters = [
        {"field": "date", "operator": "gteq", "value": start_date.isoformat()},
        {"field": "date", "operator": "lteq", "value": end_date.isoformat()},
    ]
    lines = fetch_all_paginated("ledger_entry_lines", headers, filters=filters)
    if not lines:
        return {"rows": [], "warnings": []}
    entries = fetch_all_paginated("ledger_entries", headers, filters=filters)
    warnings = []
    catalogs = {}
    for endpoint in ("ledger_accounts", "journals"):
        try:
            catalogs[endpoint] = fetch_all_paginated(endpoint, headers)
        except PennylaneRequestError as exc:
            if exc.status_code != 403:
                raise
            catalogs[endpoint] = []
            warnings.append(str(exc))
    rows = build_general_ledger(lines, entries, catalogs["ledger_accounts"], catalogs["journals"])
    return {"rows": browser_ledger_rows(rows, lines), "warnings": warnings}


def request_period():
    start = date.fromisoformat(request.args.get("debut", ""))
    end = date.fromisoformat(request.args.get("fin", ""))
    if start > end:
        raise ValueError
    return start, end


def browser_ledger_rows(rows, lines):
    by_id = {line["id"]: line for line in lines}
    for row in rows:
        line = by_id[row["ID ligne"]]
        row["Analytique"] = [
            {"id": str(category["id"]), "label": category["label"], "weight": category.get("weight")}
            for category in line.get("categories", [])
        ]
        row["Lettrage"] = bool((line.get("lettered_ledger_entry_lines") or {}).get("ids"))
        # Les identifiants int64 doivent rester exacts dans les navigateurs.
        for field in ("ID écriture", "ID ligne", "ID compte", "ID journal"):
            if row[field] is not None:
                row[field] = str(row[field])
    return rows


REPORTS = {
    "balance": "trial_balance", "journaux": "journals",
    "comptes": "ledger_accounts", "exercices": "fiscal_years",
}


@app.get("/comptabilite")
def accounting_view():
    view = request.args.get("vue", "balance")
    today = datetime.now(scheduler.timezone).date()
    try:
        start, end = request_period()
    except ValueError:
        start, end = today.replace(month=1, day=1), today
    return render_template(
        "comptabilite.html", view=view if view in REPORTS else "balance",
        start_date=start, end_date=end,
    )


@app.get("/api/comptabilite/<report>")
def accounting_data(report):
    response_headers = {"Cache-Control": "no-store"}
    endpoint = REPORTS.get(report)
    if not endpoint:
        return {"error": "Vue comptable inexistante."}, 404, response_headers
    token = load_config()["api_token"].strip()
    if not token:
        return {"error": "Enregistrez le jeton API dans Sauvegardes."}, 400, response_headers
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    params = {}
    if report == "balance":
        try:
            start, end = request_period()
        except ValueError:
            return {"error": "Choisissez une période valide."}, 400, response_headers
        params = {
            "period_start": str(start), "period_end": str(end),
            "is_auxiliary": "true" if request.args.get("auxiliaire") == "1" else "false",
        }
    try:
        return cached_consultation(
            token, (report, *params.items()), lambda: load_accounting_report(report, endpoint, headers, params),
        )
    except (RuntimeError, InvalidOperation, KeyError) as exc:
        return {"error": str(exc) if isinstance(exc, RuntimeError) else "Données comptables Pennylane inattendues."}, 502, response_headers


def load_accounting_report(report, endpoint, headers, params):
    rows = fetch_all_paginated(endpoint, headers, extra_params=params)
    if report == "balance":
        rows = balance_rows(rows)
    elif report == "exercices":
        rows = fiscal_periods(rows)
    else:
        rows = [{**row, "id": str(row["id"])} for row in rows]
    return {"rows": rows}


@app.get("/api/grand-livre/lettrage/<int:line_id>")
def ledger_lettering(line_id):
    response_headers = {"Cache-Control": "no-store"}
    token = load_config()["api_token"].strip()
    if not token:
        return {"error": "Enregistrez le jeton API dans Sauvegardes."}, 400, response_headers
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    endpoint = f"ledger_entry_lines/{line_id}/lettered_ledger_entry_lines"
    def load_lettering():
        lines = fetch_all_paginated(endpoint, headers)
        return {"rows": browser_ledger_rows(build_general_ledger(lines, [], [], []), lines)}

    try:
        return cached_consultation(token, ("lettrage", line_id), load_lettering)
    except RuntimeError as exc:
        return {"error": str(exc)}, 502, response_headers


@app.route("/save-config", methods=["POST"])
def update_config():
    data = request.json
    save_config(data)
    apply_schedule(data)
    job = scheduler.get_job("auto_backup")
    next_run = job.next_run_time.strftime("%d/%m/%Y à %H:%M") if job and job.next_run_time else None
    return jsonify({"status": "ok", "next_run": next_run})

@app.route("/toggle-archived-year", methods=["POST"])
def toggle_archived_year():
    data = request.json or {}
    year = str(data.get("year", "")).strip()
    try:
        archive_period(year)
    except ValueError:
        return jsonify({"status": "error"}), 400
    cfg = load_config()
    years_set = set(str(y) for y in cfg.get("archived_years", []))
    if year in years_set:
        years_set.remove(year)
    else:
        years_set.add(year)
    cfg["archived_years"] = sorted(years_set)
    save_config(cfg)
    return jsonify({"status": "ok", "archived_years": cfg["archived_years"]})

@app.route("/test-api", methods=["POST"])
def test_api():
    data = request.json or {}
    token = (data.get("api_token") or load_config().get("api_token", "")).strip()
    if not token:
        return jsonify({"status": "error", "message": "Veuillez saisir un Token API Pennylane."}), 400
    try:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        resp = requests.get("https://app.pennylane.com/api/external/v2/me", headers=headers, timeout=10)
        if resp.status_code == 200:
            info = resp.json()
            company_name = (
                info.get("company", {}).get("name")
                or info.get("name")
                or "Entreprise connectée"
            )
            return jsonify({"status": "ok", "message": f"Connexion API V2 réussie ({company_name}) !"})
        elif resp.status_code == 401:
            return jsonify({"status": "error", "message": "Token API invalide ou expiré (Erreur 401)."}), 400
        elif resp.status_code == 403:
            return jsonify({"status": "error", "message": "Accès refusé (Erreur 403) : vérifiez que votre forfait Pennylane inclut l'API."}), 400
        else:
            return jsonify({"status": "error", "message": f"Réponse inattendue de Pennylane (Code {resp.status_code})."}), 400
    except Exception as e:
        return jsonify({"status": "error", "message": f"Erreur réseau : {str(e)}"}), 400

@app.route("/test-sftp", methods=["POST"])
def test_sftp():
    data = request.json or load_config()
    try:
        transport, sftp = connect_sftp(data)
        remote_dir = data.get("sftp_path", "/backups/pennylane").rstrip("/")
        dir_exists = True
        try:
            sftp.stat(remote_dir)
        except FileNotFoundError:
            dir_exists = False
        sftp.close()
        transport.close()
        msg = f"Connexion SFTP réussie vers {data.get('sftp_host')} !"
        if not dir_exists:
            msg += f" (Note : le dossier '{remote_dir}' sera créé automatiquement lors du premier transfert)."
        return jsonify({"status": "ok", "message": msg})
    except Exception as e:
        return jsonify({"status": "error", "message": f"Échec de connexion SFTP : {str(e)}"}), 400

@app.route("/start-backup", methods=["POST"])
def start_backup():
    if backup_status["running"]:
        return jsonify({"status": "already_running"}), 400
    payload = request.json if request.is_json else {}
    fiscal_year = payload.pop("fiscal_year", None) if isinstance(payload, dict) else None
    if fiscal_year is not None:
        fiscal_year = str(fiscal_year)
        try:
            archive_period(fiscal_year)
        except ValueError:
            return jsonify({"status": "error", "message": "Période d’archivage invalide."}), 400
    if payload:
        save_config(payload)
        apply_schedule(payload)
    threading.Thread(target=run_backup_task, args=(fiscal_year,), daemon=True).start()
    return jsonify({"status": "started"})

@app.route("/status")
def status():
    return jsonify(backup_status)

@app.route("/download/<filename>")
def download_backup(filename):
    safe_name = os.path.basename(filename)
    return send_from_directory(BACKUP_DIR, safe_name, as_attachment=True)

@app.route("/delete/<filename>", methods=["POST"])
def delete_backup(filename):
    safe_name = os.path.basename(filename)
    if not safe_name.endswith(".zip"):
        return jsonify({"status": "error", "message": "Fichier non valide"}), 400
    target = os.path.join(BACKUP_DIR, safe_name)
    if os.path.exists(target):
        os.remove(target)
        return jsonify({"status": "ok"})
    return jsonify({"status": "error", "message": "Fichier introuvable"}), 404

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
