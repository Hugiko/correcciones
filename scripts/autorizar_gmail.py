"""Autoriza (una sola vez) a la app a ENVIAR correos desde tu Gmail mediante la API de Gmail.

1. Lee GMAIL_CLIENT_ID y GMAIL_CLIENT_SECRET de configuracion-nube.env.
2. Abre el navegador para que elijas tu cuenta y aceptes el permiso «Enviar correo en tu nombre»
   (solo enviar: la app no puede leer tu correo).
3. Guarda GMAIL_REFRESH_TOKEN y GMAIL_SENDER en configuracion-nube.env y te manda un correo de prueba.

Uso:  python scripts/autorizar_gmail.py [configuracion-nube.env]   (o doble clic en autorizar_gmail.bat)
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
SCOPE = "https://www.googleapis.com/auth/gmail.send"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"


def read_env(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def set_env_values(path: Path, values: dict[str, str]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    pending = dict(values)
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if key in pending and not line.lstrip().startswith("#"):
            lines[i] = f"{key}={pending.pop(key)}"
    lines += [f"{k}={v}" for k, v in pending.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    env_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "configuracion-nube.env"
    env = read_env(env_path)
    client_id, client_secret = env.get("GMAIL_CLIENT_ID", ""), env.get("GMAIL_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        print(f"Faltan GMAIL_CLIENT_ID y GMAIL_CLIENT_SECRET en {env_path}. Mira el README (sección Correo con Gmail).")
        return 1
    sender = env.get("GMAIL_SENDER") or input("Tu dirección de Gmail (desde la que se enviarán los avisos): ").strip()

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if "code" not in q and "error" not in q:
                self.send_response(404)
                self.end_headers()
                return
            result.update(q)
            ok = "code" in q and q.get("state") == state
            msg = "Autorización completada. Ya puedes cerrar esta pestaña y volver a la ventana negra." if ok else \
                f"No se completó la autorización: {q.get('error', 'respuesta no válida')}"
            body = f"<html><meta charset='utf-8'><body style='font-family:sans-serif;padding:40px'><h2>{msg}</h2></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/"
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state, "login_hint": sender,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    print("\nSe va a abrir el navegador. Elige tu cuenta de Gmail y acepta.")
    print("Si aparece «Google no ha verificado esta aplicación»: pulsa «Configuración avanzada» →")
    print("«Ir a Correcciones (no seguro)» → «Continuar». Es tu propia app, es normal.\n")
    print("Si el navegador no se abre, copia esta dirección:\n" + url + "\n")
    webbrowser.open(url)
    server.serve_forever()

    if "code" not in result or result.get("state") != state:
        print("No se completó la autorización:", result.get("error", "respuesta no válida"))
        return 1
    r = httpx.post(TOKEN_URL, data={
        "code": result["code"], "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier,
    }, timeout=30)
    if r.status_code >= 300:
        print("Google rechazó el intercambio del código:", r.text[:400])
        return 1
    tokens = r.json()
    if "refresh_token" not in tokens:
        print("Google no devolvió refresh_token. Quita el acceso en https://myaccount.google.com/permissions y repite.")
        return 1
    set_env_values(env_path, {"GMAIL_REFRESH_TOKEN": tokens["refresh_token"], "GMAIL_SENDER": sender})
    print(f"Autorización guardada en {env_path.name}.")

    # Correo de prueba a ti mismo
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = f"Correcciones <{sender}>", sender, "Prueba: la app ya envía correos desde tu Gmail"
    msg.set_content("Si lees esto, la app de correcciones ya puede enviar los avisos a tus alumnos desde tu Gmail.")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    s = httpx.post("https://gmail.googleapis.com/gmail/v1/users/me/messages/send", json={"raw": raw},
                   headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=30)
    print("Correo de prueba enviado a " + sender if s.status_code < 300 else f"El correo de prueba falló: {s.text[:300]}")
    return 0 if s.status_code < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
