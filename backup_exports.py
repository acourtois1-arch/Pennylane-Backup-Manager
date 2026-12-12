import csv
import json
import re
from decimal import Decimal
from pathlib import Path

from xlsxwriter import Workbook


TABLE_NAMES = {
    "customer_invoices": "Factures clients",
    "supplier_invoices": "Factures fournisseurs",
    "transactions": "Transactions bancaires",
    "ledger_entries": "Écritures comptables",
    "ledger_entry_lines": "Lignes d'écritures",
    "ledger_accounts": "Plan comptable",
    "journals": "Journaux",
    "customers": "Clients",
    "suppliers": "Fournisseurs",
    "products": "Produits",
    "grand_livre": "Grand livre",
}

MONEY_FIELDS = {
    "amount", "currency_amount", "debit", "credit", "Débit", "Crédit",
    "vat_amount", "amount_before_tax", "total_amount", "price", "unit_price",
    "currency_fee", "fee", "outstanding_balance",
}
DECIMAL_AMOUNT = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
LEDGER_COLUMNS = (
    "Compte", "Libellé du compte", "Date", "Journal", "Libellé du journal",
    "Pièce", "Libellé", "Débit", "Crédit", "Devise",
    "ID écriture", "ID ligne", "ID compte", "ID journal",
)
EXCEL_MAX_ROWS = 1_048_576


def related_id(record, key):
    return (record.get(key) or {}).get("id") or record.get(f"{key}_id")


def journal_details(record, journals, fallback=None):
    fallback = fallback or {}
    journal_id = related_id(record, "journal") or related_id(fallback, "journal")
    journal = journals.get(journal_id, {})
    reference = record.get("journal") or {}
    fallback_reference = fallback.get("journal") or {}
    return {
        "Journal": journal.get("code") or reference.get("code") or fallback_reference.get("code"),
        "Libellé du journal": journal.get("label") or reference.get("label") or fallback_reference.get("label"),
        "ID journal": journal_id,
    }


def build_general_ledger(lines, entries, accounts, journals):
    by_entry = {record["id"]: record for record in entries}
    by_account = {record["id"]: record for record in accounts}
    by_journal = {record["id"]: record for record in journals}
    rows = []
    for line in lines:
        entry_id = related_id(line, "ledger_entry")
        entry = by_entry.get(entry_id, {})
        account_id = related_id(line, "ledger_account")
        account_ref = line.get("ledger_account") or {}
        account = by_account.get(account_id, {})
        journal = journal_details(line, by_journal, fallback=entry)
        row = (
            account_ref.get("number") or account.get("number"),
            account.get("label") or account_ref.get("label"),
            line.get("date") or entry.get("date"),
            journal["Journal"], journal["Libellé du journal"],
            entry.get("piece_number") or entry.get("invoice_number"),
            line.get("label") or entry.get("label"),
            line.get("debit"), line.get("credit"),
            line.get("currency") or entry.get("currency"),
            entry_id, line.get("id"), account_id, journal["ID journal"],
        )
        rows.append(dict(zip(LEDGER_COLUMNS, row)))
    rows.sort(key=lambda row: (
        str(row["Compte"] or ""), str(row["Date"] or ""),
        int(row["ID écriture"] or 0), int(row["ID ligne"] or 0),
    ))
    return rows


def accounting_tables(datasets):
    ledger = datasets.get("grand_livre")
    if ledger is None:
        return datasets

    by_line = {row["ID ligne"]: row for row in ledger}
    by_journal = {record["id"]: record for record in datasets["journals"]}
    accounts_by_entry = {}
    for row in ledger:
        number = row["Compte"]
        label = row["Libellé du compte"]
        account = " – ".join(str(value) for value in (number, label) if value)
        if not account and row["ID compte"]:
            account = f"ID {row['ID compte']}"
        if account:
            accounts_by_entry.setdefault(row["ID écriture"], set()).add(account)

    line_fields = (
        "Compte", "Libellé du compte", "Journal", "Libellé du journal", "Pièce",
    )
    return {
        **datasets,
        "ledger_entry_lines": [
            {
                **{field: by_line.get(line["id"], {}).get(field) for field in line_fields},
                **line,
            }
            for line in datasets["ledger_entry_lines"]
        ],
        "ledger_entries": [
            {
                **journal_details(entry, by_journal),
                "Comptes mouvementés": ", ".join(sorted(accounts_by_entry.get(entry["id"], ()))),
                **entry,
            }
            for entry in datasets["ledger_entries"]
        ],
    }


def flatten_record(record, prefix=""):
    for key, value in record.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and value:
            yield from flatten_record(value, name)
        elif isinstance(value, (dict, list)):
            yield name, json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            yield name, value


def table_cell(field, value):
    if isinstance(value, str) and field.rsplit(".", 1)[-1] in MONEY_FIELDS:
        if DECIMAL_AMOUNT.fullmatch(value):
            amount = Decimal(value)
            if len(amount.as_tuple().digits) <= 15:
                return amount
    if isinstance(value, int) and not isinstance(value, bool):
        if abs(value) >= 10**15 or field == "id" or field.endswith((".id", "_id")) or field.startswith("ID "):
            return str(value)
    return value


def csv_cell(value):
    if isinstance(value, Decimal):
        return format(value, "f").replace(".", ",")
    if isinstance(value, str):
        # Les libellés saisis dans Pennylane doivent rester du texte à l'ouverture.
        if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
            return "'" + value
    return value


def write_tabular_exports(directory, datasets, include_csv, include_xlsx):
    if not (include_csv or include_xlsx):
        return

    datasets = accounting_tables(datasets)
    directory = Path(directory)
    csv_directory = directory / "csv"
    if include_csv:
        csv_directory.mkdir()

    if include_xlsx:
        with Workbook(directory / "pennylane.xlsx", {
            "constant_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
        }) as workbook:
            header_style = workbook.add_format({"bold": True, "bg_color": "#DDEBF7"})
            write_tables(datasets, csv_directory if include_csv else None, workbook, header_style)
    else:
        write_tables(datasets, csv_directory)


def write_tables(datasets, csv_directory, workbook=None, header_style=None):
    for name, records in datasets.items():
        rows = [dict(flatten_record(record)) for record in records]
        # Union des colonnes, en conservant l'ordre d'apparition.
        columns = list(LEDGER_COLUMNS) if name == "grand_livre" else list(dict.fromkeys(
            key for row in rows for key in row
        ))
        if csv_directory:
            with (csv_directory / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream, delimiter=";")
                if columns:
                    writer.writerow(columns)
                    writer.writerows(
                        [csv_cell(table_cell(field, row.get(field))) for field in columns]
                        for row in rows
                    )
        if workbook:
            write_worksheets(workbook, header_style, TABLE_NAMES[name], columns, rows)


def write_worksheets(workbook, header_style, title, columns, rows):
    max_data_rows = EXCEL_MAX_ROWS - 1
    for start in range(0, max(1, len(rows)), max_data_rows):
        part = start // max_data_rows + 1
        suffix = f" ({part})" if part > 1 else ""
        sheet = workbook.add_worksheet(title[:31 - len(suffix)] + suffix)
        if not columns:
            continue
        sheet.freeze_panes(1, 0)
        sheet.set_column(0, len(columns) - 1, 20)
        sheet.write_row(0, 0, columns, header_style)
        stop = min(start + max_data_rows, len(rows))
        sheet.autofilter(0, 0, stop - start, len(columns) - 1)
        for offset, row in enumerate(rows[start:stop], start=1):
            sheet.write_row(offset, 0, (table_cell(field, row.get(field)) for field in columns))
