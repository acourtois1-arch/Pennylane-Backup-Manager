import os
import io
import json
import time
import shutil
import threading
from datetime import datetime
import requests
import paramiko
from flask import Flask, render_template, request, jsonify, send_from_directory
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

app = Flask(__name__)

DATA_DIR = "data"
os.makedirs(DATA_DIR, exist_ok=True)

CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
os.makedirs(BACKUP_DIR, exist_ok=True)

backup_status = {
    "running": False,
    "progress": 0,
    "message": "Prêt",
    "logs": []
}

scheduler = BackgroundScheduler(timezone="Europe/Paris")
scheduler.start()

def load_config():
    defaults = {
        "api_token": "",
        "download_customer_pdfs": True,
        "download_supplier_pdfs": True,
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

def fetch_all_paginated(endpoint, headers, extra_params=None):
    base_url = f"https://app.pennylane.com/api/external/v2/{endpoint}"
    items = []
    cursor = None
    
    while True:
        params = {"limit": 100}
        if extra_params:
            params.update(extra_params)
        if cursor:
            params["cursor"] = cursor
            
        resp = requests.get(base_url, headers=headers, params=params)
        time.sleep(0.25)
        
        if resp.status_code == 429:
            log_msg("Pause de sécurité (Rate Limit API)...")
            time.sleep(5)
            continue
        elif resp.status_code != 200:
            log_msg(f"Erreur sur {endpoint} (Code {resp.status_code}): {resp.text[:100]}")
            break
            
        data = resp.json()
        batch = data.get("items", [])
        items.extend(batch)
        
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor")
        
    return items

def extract_record_year(rec):
    date_keys = ("date", "issue_date", "created_at", "deadline")
    for k in date_keys:
        val = rec.get(k)
        if isinstance(val, str) and len(val) >= 4 and val[:4].isdigit():
            return val[:4]
    return None

def filter_by_year(records, year_str):
    """Conserve uniquement les enregistrements appartenant à l'année fiscale demandée."""
    if not year_str:
        return records
    target = str(year_str)
    return [rec for rec in records if extract_record_year(rec) == target]

def exclude_archived_years(records, archived_years):
    """Exclut les enregistrements appartenant aux années déjà archivées."""
    if not archived_years:
        return records
    excluded = {str(y) for y in archived_years}
    return [rec for rec in records if extract_record_year(rec) not in excluded]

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
    global backup_status
    if backup_status["running"]:
        return
    backup_status["running"] = True
    backup_status["progress"] = 5
    backup_status["logs"] = []

    config = load_config()
    archived_years = [str(y) for y in config.get("archived_years", [])]

    if fiscal_year:
        log_msg(f"Démarrage de l'archivage fiscal pour l'exercice {fiscal_year}...")
    else:
        log_msg("Démarrage de la sauvegarde courante Pennylane...")
        if archived_years:
            log_msg(f"Exercices archivés exclus automatiquement : {', '.join(sorted(archived_years))}")

    token = config.get("api_token")
    if not token:
        log_msg("Erreur : Token API manquant.")
        backup_status["running"] = False
        return

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    }

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    prefix = f"pennylane_archive_{fiscal_year}" if fiscal_year else "pennylane_backup"
    work_dir = os.path.join(BACKUP_DIR, f"temp_{timestamp}")
    os.makedirs(work_dir, exist_ok=True)

    dl_cust_pdf = config.get("download_customer_pdfs", True)
    dl_supp_pdf = config.get("download_supplier_pdfs", True)

    pdf_clients_dir = os.path.join(work_dir, "pdf_factures_clients")
    pdf_fourn_dir = os.path.join(work_dir, "pdf_factures_fournisseurs")
    if dl_cust_pdf:
        os.makedirs(pdf_clients_dir, exist_ok=True)
    if dl_supp_pdf:
        os.makedirs(pdf_fourn_dir, exist_ok=True)

    dated_endpoints = {"customer_invoices", "supplier_invoices", "transactions", "ledger_entry_lines"}

    endpoints = [
        ("customer_invoices", "Factures clients", 15),
        ("supplier_invoices", "Factures fournisseurs", 30),
        ("transactions", "Transactions bancaires", 45),
        ("ledger_entry_lines", "Écritures comptables", 60),
        ("customers", "Base clients", 70),
        ("suppliers", "Base fournisseurs", 75),
        ("products", "Catalogue produits", 80),
    ]

    extracted_data = {}

    try:
        for ep, label, prog in endpoints:
            backup_status["progress"] = prog
            log_msg(f"Extraction : {label}...")
            records = fetch_all_paginated(ep, headers)
            if ep in dated_endpoints:
                if fiscal_year:
                    records = filter_by_year(records, fiscal_year)
                elif archived_years:
                    records = exclude_archived_years(records, archived_years)
            extracted_data[ep] = records
            with open(os.path.join(work_dir, f"{ep}.json"), "w", encoding="utf-8") as f:
                json.dump(records, f, ensure_ascii=False, indent=2)
            log_msg(f"-> {len(records)} enregistrements conservés pour {label}.")

        backup_status["progress"] = 85
        if dl_cust_pdf:
            log_msg("Téléchargement des justificatifs PDF clients...")
            for inv in extracted_data.get("customer_invoices", []):
                file_url = inv.get("public_file_url") or inv.get("file_url")
                inv_num = str(inv.get("invoice_number") or inv.get("id")).replace("/", "-")
                if file_url:
                    download_file(file_url, os.path.join(pdf_clients_dir, f"{inv_num}.pdf"))
        else:
            log_msg("Téléchargement des PDF clients ignoré.")

        backup_status["progress"] = 90
        if dl_supp_pdf:
            log_msg("Téléchargement des justificatifs PDF fournisseurs...")
            for inv in extracted_data.get("supplier_invoices", []):
                file_url = inv.get("public_file_url") or inv.get("file_url")
                inv_num = str(inv.get("invoice_number") or inv.get("id")).replace("/", "-")
                if file_url:
                    download_file(file_url, os.path.join(pdf_fourn_dir, f"{inv_num}.pdf"))
        else:
            log_msg("Téléchargement des PDF fournisseurs ignoré.")

        backup_status["progress"] = 95
        log_msg("Compression de l'archive ZIP...")
        zip_base = os.path.join(BACKUP_DIR, f"{prefix}_{timestamp}")
        zip_path = shutil.make_archive(zip_base, "zip", work_dir)
        shutil.rmtree(work_dir)

        if config.get("sftp_enabled") and config.get("sftp_host"):
            upload_sftp(zip_path, config)

        if fiscal_year:
            # Marquer l'exercice comme archivé pour l'exclure des futures sauvegardes planifiées
            latest_cfg = load_config()
            years_set = set(str(y) for y in latest_cfg.get("archived_years", []))
            years_set.add(str(fiscal_year))
            latest_cfg["archived_years"] = sorted(years_set)
            save_config(latest_cfg)
            log_msg(f"Exercice {fiscal_year} verrouillé et exclu des futures sauvegardes planifiées.")
        else:
            cleanup_old_backups(config.get("retention_count", 10))

        backup_status["progress"] = 100
        log_msg(f"Opération terminée avec succès : {os.path.basename(zip_path)}")

    except Exception as e:
        log_msg(f"Erreur critique : {str(e)}")
    finally:
        backup_status["running"] = False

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
    return render_template("index.html", config=config, files=files, next_run=next_run, years=years)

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
    if not year:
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
