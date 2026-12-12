"""Périodes comptables, balance et récupération du FEC Pennylane."""

import re
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import requests
from werkzeug.http import parse_options_header


API_ROOT = "https://app.pennylane.com/api/external/v2"
DAY = timedelta(days=1)


def archive_period(key):
    if re.fullmatch(r"[0-9]{4}", key):
        year = int(key)
        return date(year, 1, 1), date(year, 12, 31)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_a_[0-9]{4}-[0-9]{2}-[0-9]{2}", key):
        raise ValueError("Période d’archivage invalide.")
    start, end = map(date.fromisoformat, key.split("_a_"))
    if start > end:
        raise ValueError("Période d’archivage invalide.")
    return start, end


def period_key(start, end):
    return f"{start}_a_{end}"


def display_period(key):
    if "_a_" not in key:
        return key
    start, end = archive_period(key)
    return f"{start:%d/%m/%Y} – {end:%d/%m/%Y}"


def fiscal_periods(records):
    periods = []
    statuses = {"open": "Ouvert", "closed": "Clos", "reopen": "Rouvert", "frozen": "Gelé"}
    for record in records:
        try:
            key = period_key(record["start"], record["finish"])
            start, end = archive_period(key)
        except (KeyError, ValueError, TypeError) as exc:
            raise RuntimeError("Pennylane a renvoyé un exercice fiscal invalide.") from exc
        status = record.get("status", "")
        periods.append({
            "key": key, "start": start.isoformat(), "finish": end.isoformat(),
            "status": statuses.get(status, status),
        })
    return sorted(periods, key=lambda period: period["start"], reverse=True)


def fec_periods(exercises, requested, excluded, today):
    result = []
    for exercise in exercises:
        start, end = archive_period(exercise["key"])
        if requested:
            start, end = max(start, requested[0]), min(end, requested[1])
        end = min(end, today)
        if start > end:
            continue
        remaining = [(start, end)]
        for cut_start, cut_end in excluded:
            retained = []
            for first, last in remaining:
                if cut_end < first or cut_start > last:
                    retained.append((first, last))
                    continue
                if first < cut_start:
                    retained.append((first, cut_start - DAY))
                if cut_end < last:
                    retained.append((cut_end + DAY, last))
            remaining = retained
        result.extend(remaining)
    return sorted(result)


def balance_rows(records):
    return [
        {**row, "balance": format(Decimal(row["debits"]) - Decimal(row["credits"]), "f")}
        for row in records
    ]


def fec_json(response, expected):
    if response.status_code != expected:
        hint = " Vérifiez le droit exports:fec du jeton." if response.status_code == 403 else ""
        raise RuntimeError(f"FEC : erreur Pennylane HTTP {response.status_code}.{hint}")
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("FEC : réponse JSON invalide.") from exc
    if not isinstance(data, dict):
        raise RuntimeError("FEC : réponse Pennylane inattendue.")
    return data


def download_fec(directory, headers, start, end):
    endpoint = API_ROOT + "/exports/fecs"
    try:
        export = fec_json(requests.post(endpoint, headers=headers, json={
            "period_start": str(start), "period_end": str(end),
        }, timeout=30), 201)
        export_id = export.get("id")
        if type(export_id) is not int or export_id <= 0 or export.get("status") == "error":
            raise RuntimeError("Pennylane n’a pas lancé la génération du FEC.")

        for _ in range(40):
            export = fec_json(requests.get(f"{endpoint}/{export_id}", headers=headers, timeout=30), 200)
            if export.get("status") == "ready":
                break
            if export.get("status") != "pending":
                raise RuntimeError("Pennylane n’a pas pu générer le FEC.")
            time.sleep(3)
        else:
            raise RuntimeError("Pennylane n’a pas terminé la génération du FEC dans le délai imparti.")

        url = export.get("file_url")
        parsed = urlsplit(url) if isinstance(url, str) else None
        if not parsed or parsed.scheme != "https" or not parsed.hostname:
            raise RuntimeError("Pennylane n’a pas fourni de lien HTTPS valide pour le FEC.")

        with requests.get(url, stream=True, timeout=60) as response:
            if response.status_code != 200 or "text/html" in response.headers.get("Content-Type", "").lower():
                raise RuntimeError(f"Le fichier FEC est indisponible (HTTP {response.status_code}).")
            _, options = parse_options_header(response.headers.get("Content-Disposition", ""))
            name = options.get("filename") or Path(parsed.path).name
            if not re.fullmatch(r"[\w. -]{1,160}", name) or "." not in name[1:]:
                name = f"FEC_{start}_{end}.txt"
            target = Path(directory) / "fec" / period_key(start, end) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as stream:
                for chunk in response.iter_content(chunk_size=65536):
                    stream.write(chunk)
            if not target.stat().st_size:
                raise RuntimeError("Pennylane a fourni un fichier FEC vide.")
        return name
    except requests.RequestException as exc:
        raise RuntimeError("FEC : erreur réseau pendant la génération ou le téléchargement.") from exc
