"""Portail facultatif pour le compte administrateur local."""

import json
import os
import secrets
import tempfile
from collections import deque
from datetime import timedelta
from pathlib import Path
from threading import Lock
from time import monotonic

from flask import abort, jsonify, redirect, render_template, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash, generate_password_hash


class PortalSessionInterface(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        return request.is_secure or super().get_cookie_secure(app)


def save_portal(path, state):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".portal-", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(state, stream, indent=2)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def init_portal(app, data_dir):
    path = Path(data_dir) / "portal.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {
            "enabled": False,
            "secret": secrets.token_hex(32),
            "version": secrets.token_hex(16),
        }
        save_portal(path, state)

    app.config.update(
        SECRET_KEY=state["secret"],
        SESSION_COOKIE_NAME="pennylane_portal",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("PENNYLANE_AUTH_COOKIE_SECURE") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    app.session_interface = PortalSessionInterface()

    lock = Lock()
    failed_logins = deque()
    pages = {"index", "general_ledger", "portal_settings", "download_backup", "accounting_view"}
    destinations = {"general_ledger", "portal_settings", "accounting_view"}

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def csrf_valid():
        expected = session.get("csrf")
        submitted = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
        return bool(expected and submitted.isascii() and secrets.compare_digest(expected, submitted))

    def signed_in():
        version = session.get("portal_version")
        return bool(version and secrets.compare_digest(version, state["version"]))

    def start_session():
        session.clear()
        session.permanent = True
        session["portal_version"] = state["version"]

    def password_matches(password):
        return len(password) <= 1024 and check_password_hash(state["password_hash"], password)

    def verify_login(username, password):
        with lock:
            if not state["enabled"]:
                return False, 401
            now = monotonic()
            while failed_logins and now - failed_logins[0] >= 60:
                failed_logins.popleft()
            if len(failed_logins) >= 5:
                return False, 429
            has_valid_password = password_matches(password)
            if has_valid_password and secrets.compare_digest(username.encode(), state["username"].encode()):
                failed_logins.clear()
                start_session()
                return True, 200
            failed_logins.append(now)
            return False, 401

    @app.context_processor
    def portal_context():
        return {"portal_enabled": state["enabled"], "portal_csrf": csrf_token}

    @app.before_request
    def require_portal_session():
        endpoint = request.endpoint
        if not state["enabled"] and endpoint != "portal_settings":
            return None

        if state["enabled"] and endpoint != "portal_login" and not signed_in():
            destination = endpoint if endpoint in destinations else None
            login_url = url_for("portal_login", destination=destination)
            if request.method in {"GET", "HEAD"} and endpoint in pages:
                return redirect(login_url)
            return jsonify(message="Connectez-vous pour accéder au portail.", login=login_url), 401

        if request.method not in {"GET", "HEAD", "OPTIONS"} and not csrf_valid():
            if endpoint in {"portal_login", "portal_logout", "portal_settings"}:
                abort(403, "Formulaire expiré. Rechargez la page.")
            return jsonify(message="Formulaire expiré. Rechargez la page."), 403
        return None

    @app.after_request
    def prevent_portal_caching(response):
        if state["enabled"] or request.endpoint in {"portal_login", "portal_logout", "portal_settings"}:
            response.cache_control.no_store = True
        return response

    @app.route("/connexion", methods=["GET", "POST"])
    def portal_login():
        destination = request.args.get("destination")
        target = url_for(destination if destination in destinations else "index")
        if not state["enabled"] or signed_in():
            return redirect(target)
        if request.method == "GET":
            return render_template("connexion.html")

        verified, status = verify_login(
            request.form.get("username", ""), request.form.get("password", ""),
        )
        if verified:
            return redirect(target, code=303)
        if status == 429:
            return (
                render_template("connexion.html", error="Trop de tentatives. Réessayez dans une minute."),
                429, {"Retry-After": "60"},
            )
        return render_template("connexion.html", error="Identifiant ou mot de passe incorrect."), 401

    @app.post("/deconnexion")
    def portal_logout():
        session.clear()
        return redirect(url_for("portal_login"), code=303)

    @app.route("/authentification", methods=["GET", "POST"])
    def portal_settings():
        nonlocal state
        if request.method == "GET":
            return render_template("authentification.html", username=state.get("username", ""))

        action = request.form.get("action")
        with lock:
            was_enabled = state["enabled"]
            if was_enabled and not signed_in():
                return redirect(url_for("portal_login", destination="portal_settings"), code=303)
            if action not in ({"update", "disable"} if was_enabled else {"enable"}):
                abort(400, "Action indisponible. Rechargez la page.")
            if was_enabled and not password_matches(request.form.get("current_password", "")):
                return render_template(
                    "authentification.html", username=state["username"], error="Mot de passe actuel incorrect.",
                ), 400

            updated = {
                "enabled": action != "disable",
                "secret": state["secret"],
                "version": secrets.token_hex(16),
            }
            if updated["enabled"]:
                username = request.form.get("username", "").strip()
                password = request.form.get("password", "")
                if not 1 <= len(username) <= 100 or not 1 <= len(password) <= 1024:
                    return render_template(
                        "authentification.html", username=username, error="Renseignez un identifiant et un mot de passe.",
                    ), 400
                if password != request.form.get("confirmation", ""):
                    return render_template(
                        "authentification.html", username=username, error="Les deux mots de passe diffèrent.",
                    ), 400
                updated.update(username=username, password_hash=generate_password_hash(password, method="scrypt"))

            save_portal(path, updated)
            state = updated
            failed_logins.clear()
            if state["enabled"]:
                start_session()
            else:
                session.clear()
        return redirect(url_for("portal_settings"), code=303)
