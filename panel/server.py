"""
panel/server.py — Servidor HTTP del panel de control
=====================================================
Routing (HTML puro, formularios POST + Post/Redirect/Get, sin JS obligatorio):

  GET  /healthz                        → "ok" (sondeo, sin auth)
  GET  /api/status                     → JSON de estado (sin secretos, sin auth)
  GET  /login                          → formulario de acceso (+ botón passkey)
  POST /login                          → autentica y crea la sesión (HUB_Sessions)
  POST /passkey/begin                  → options + state del challenge (JSON)
  POST /passkey/finish                 → verifica la passkey y crea la sesión (JSON)
  POST /api/wa/entrante/<token>        → webhook de OpenWA (público, sin sesión)
  POST /logout                         → cierra sesión
  GET  /                               → pestaña Workers (requiere sesión + permiso)
  GET  /workers/<nombre>/logs          → logs de un programa
  POST /workers/<nombre>/enable|disable|restart → acción + redirección
  GET  /configuracion                  → pestaña Configuración (por worker)
  POST /configuracion/<nombre>         → guarda env + HUB_Config de un worker
  POST /configuracion/<nombre>/probar  → prueba un token (bot de Telegram)
  GET  /notificaciones                 → pestaña Notificaciones (Fase C)
  POST /notificaciones/<bloque>[/...]  → guarda / prueba (telegram|push|correo|ia)
  GET  /whatsapp                       → módulo WhatsApp (sub-pestaña en ?wa=)
  POST /whatsapp/<bloque>[/...]        → conexión/avisos/grupos y bandeja
  GET  /apps                           → pestaña Apps (catálogo por app)
  GET  /correo                       → pestaña Correo (cuentas de Mailbox)
  POST /correo                       → alta / edición / asignar / pausar / borrar
  GET  /asistencia                    → pestaña Asistencia (por día, con ventana)
  POST /asistencia                    → calcular y guardar la asistencia del día
  POST /apps                           → alta / editar / borrar / guardar valores

Seguridad: cookie `ecsa_token` (HttpOnly), CSRF de doble envío, límite de
intentos de login, cabeceras anti-clickjacking y permiso `AccesoConfiguracion`.
"""
import importlib
import json
import mimetypes
import os
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import api, auth, config, db, envconf, probes, spec, wa_webhook, webauthn, workers
from .config_form import parse_config_form
import canales
from tz_mx import now_mx
from .templates import (esc, forbidden_page, lugar_de, login_page,
                        offline_page, page)
from .lugar import lugar_de_handler
from .icons import icono
from .views import apps as apps_view
from .views import asistencia as asis_view
from .views import config as config_view
from .views import correo as correo_view

from .views import triaje as triaje_view
from .views import notifications as notif_view
from .views import avisos as avisos_view
from .views import wa_conversaciones as wa_conv_view
from .views import whatsapp as whatsapp_view
from .views import workers as workers_view

MAX_BODY = 64 * 1024          # límite del cuerpo de un POST
LOG_LINES = 300               # líneas de log mostradas



class Handler(BaseHTTPRequestHandler):
    server_version = "WorkersPanel/1.0"

    def log_message(self, fmt, *args):
        """Silencioso: los logs propios viven en /var/log/supervisor/status_web.log"""
        pass

    # ── respuestas ───────────────────────────────────────────────────────────
    def _send(self, code, body, ctype, extra=()):
        data = body.encode("utf-8") if isinstance(body, str) else body
        headers = list(extra) + [
            ("Content-Type", f"{ctype}; charset=utf-8"),
            ("Content-Length", str(len(data))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
            ("Referrer-Policy", "same-origin"),
        ]
        if getattr(self, "_set_csrf", None):
            headers.append(("Set-Cookie", auth.csrf_cookie(
                self._set_csrf, config.is_cookie_secure(self))))
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _html(self, text, code=200, extra=()):
        self._send(code, text, "text/html", extra)

    def _static(self, path, ctype, cache, extra=()):
        """Sirve un archivo estático (PWA) con sus propias cabeceras de caché."""
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return self._send(404, "archivo no encontrado", "text/plain")
        headers = [("Content-Type", ctype),
                   ("Content-Length", str(len(data))),
                   ("Cache-Control", cache),
                   ("X-Content-Type-Options", "nosniff")] + list(extra)
        self.send_response(200)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _png(self, file_path, what="imagen"):
        """Sirve un PNG del repo con caché de un día (logo, textura de fondo)."""
        try:
            with open(file_path, "rb") as fh:
                data = fh.read()
        except OSError:
            return self._send(404, f"{what} no encontrada", "text/plain")
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _logo(self):
        """Sirve el logo del panel (PNG) con caché de un día."""
        return self._png(config.LOGO_FILE, "logo")

    def _json(self, obj, code=200, extra=()):
        self._send(code, json.dumps(obj, ensure_ascii=False, indent=2),
                   "application/json", extra)

    def _redirect(self, url, extra=()):
        self._send(303, "", "text/html", [("Location", url)] + list(extra))

    # ── utilidades de request ────────────────────────────────────────────────
    def _parts(self):
        parts = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parts.path).rstrip("/") or "/"
        return path, urllib.parse.parse_qs(parts.query, keep_blank_values=True)

    def _read_body(self):
        """Bytes del cuerpo POST (SE LEE UNA SOLA VEZ: form y JSON comparten)."""
        if getattr(self, "_body_raw", None) is not None:
            return self._body_raw
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if 0 < length <= MAX_BODY else b""
        self._body_raw = raw
        return raw

    def _read_form(self):
        try:
            return urllib.parse.parse_qs(
                self._read_body().decode("utf-8", "replace"),
                keep_blank_values=True)
        except Exception:
            return {}

    def _read_json(self):
        """Cuerpo JSON de un POST (mismo límite MAX_BODY que los formularios)."""
        try:
            obj = json.loads(self._read_body().decode("utf-8", "replace"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _csrf(self):
        """Token de doble envío: siempre genera uno nuevo para evitar cookies zombie."""
        token = auth.csrf_token()
        self._set_csrf = token
        return token

    def _flash(self, query):
        return (query.get("ok", [""])[0] or "",
                query.get("err", [""])[0] or "")

    def _client_ip(self):
        return auth.client_ip(self)

    def _lugar(self):
        """(modo, ip) del banner — la regla canónica del ECCSA-Shell.

        OJO: no se usa self._client_ip() para esto. auth.client_ip() mira
        X-Real-IP primero, y el nginx del ServerVM la sobreescribe con el
        $remote_addr del proxy inmediato (la IP del puente de Docker, que es
        privada) → el banner decía "Oficina" para todo el mundo.
        lugar_de_handler() usa la precedencia correcta: X-Forwarded-For
        (primera entrada) → X-Real-IP → socket.
        """
        return lugar_de_handler(self)

    def _shell_ctx(self):
        """Contexto del banner común (ECCSA-Shell): ¿oficina o remoto?"""
        lugar, ip = self._lugar()
        return {"lugar": lugar, "ip": ip}

    # ── gate de acceso ───────────────────────────────────────────────────────
    def _user(self):
        """Usuario con sesión válida o None."""
        user, _token = auth.current_user(self)
        return user

    def _require(self):
        """
        Devuelve (user, None) si hay sesión + permiso de panel;
        si no, responde (None, respuesta_ya_enviada=True) y devuelve (None, True).
        """
        user = self._user()
        if not user:
            self._redirect("/login")
            return None, True
        if not auth.has_perm(user, config.PANEL_PERMISSION):
            self._html(forbidden_page(
                "Tu usuario no tiene el permiso AccesoConfiguracion para "
                "entrar al panel de workers. Pídeselo al administrador del HUB."))
            return None, True
        return user, False

    # ── GET ──────────────────────────────────────────────────────────────────
    # Corte final: la raíz es el SPA de Svelte (panel_ui/dist). El servidor
    # sigue atendiendo lo de infraestructura (salud, PWA, sesión) y las vistas
    # de Python quedan de respaldo bajo /clasico/... para emergencias.
    _GET_SERVIDOR = {"/healthz", "/logo.png", "/engrane.png", "/favicon.ico",
                     "/manifest.webmanifest", "/sw.js", "/offline",
                     "/logout", "/api/status", "/api/shell/state"}
    _GET_PREFIJOS = ("/api/", "/passkey/", "/icons/")

    def do_GET(self):
        path, _query = self._parts()

        if path == "/clasico" or path.startswith("/clasico/"):
            self._quitar_clasico()
            return Handler._ssr_get(self)

        if api.atender(self):
            return

        if path in self._GET_SERVIDOR or path.startswith(self._GET_PREFIJOS):
            return Handler._ssr_get(self)

        if path.startswith("/assets/"):
            return self._ui_asset(path[len("/assets/"):])

        if path.startswith("/static/"):
            return self._static_asset(path[len("/static/"):])

        if self._quiere_index(path):
            return self._ui_index()

        return self._send(404, "No encontrado", "text/plain")

    def do_OPTIONS(self):
        """Preflight CORS para /api/panel/..."""
        if api.atender(self):
            return
        # Si no es API, responder 405
        self._send(405, "Método no permitido", "text/plain")

    def _quitar_clasico(self):
        """Deja `self.path` como la ruta vieja (sin el prefijo /clasico)."""
        parts = urllib.parse.urlsplit(self.path)
        resto = parts.path[len("/clasico"):] or "/"
        if not resto.startswith("/"):
            resto = "/" + resto
        self.path = resto + (("?" + parts.query) if parts.query else "")

    def _quiere_index(self, path):
        """True si el GET lo debe resolver el SPA (ruta, no archivo)."""
        ultimo = path.rsplit("/", 1)[-1]
        if "." not in ultimo:
            return True
        return "text/html" in (self.headers.get("Accept") or "")

    def _ui_index(self):
        """index.html del build: sin caché, para que un deploy nuevo se vea ya."""
        ruta = config.UI_INDEX_FILE
        if not os.path.isfile(ruta):
            return self._send(
                503,
                "El panel web todavía no está compilado (falta "
                "panel_ui/dist/index.html). Construye con "
                "`cd panel_ui && npm ci && npm run build`.",
                "text/plain")
        try:
            with open(ruta, "rb") as fh:
                data = fh.read()
        except OSError:
            return self._send(503, "No se pudo leer el panel web compilado.",
                              "text/plain")
        return self._send(200, data, "text/html")

    def _ui_asset(self, rel):
        """Assets con hash del build: inmutables y solo dentro de dist/assets."""
        base = os.path.realpath(os.path.join(config.UI_DIST_DIR, "assets"))
        ruta = os.path.realpath(os.path.join(base, rel))
        if ruta != base and not ruta.startswith(base + os.sep):
            return self._send(404, "No encontrado", "text/plain")
        if not os.path.isfile(ruta):
            return self._send(404, "No encontrado", "text/plain")
        ctype = mimetypes.guess_type(ruta)[0] or "application/octet-stream"
        return self._static(ruta, ctype, "public, max-age=31536000, immutable")

    def _static_asset(self, rel):
        """Archivos de static/ (manifest, iconos sueltos, changelog) por /static/."""
        base = os.path.realpath(config.STATIC_DIR)
        ruta = os.path.realpath(os.path.join(base, rel))
        if ruta != base and not ruta.startswith(base + os.sep):
            return self._send(404, "No encontrado", "text/plain")
        if not os.path.isfile(ruta):
            return self._send(404, "No encontrado", "text/plain")
        ctype = mimetypes.guess_type(ruta)[0] or "application/octet-stream"
        return self._static(ruta, ctype, "public, max-age=3600")

    def _ssr_get(self):
        path, query = self._parts()

        if path == "/healthz":
            return self._send(200, "ok", "text/plain")
        if path == "/logo.png":
            return self._logo()
        if path == "/engrane.png":
            return self._png(config.ENGRANE_FILE, "textura")
        if path == "/favicon.ico":
            return self._redirect("/logo.png")

        # ── PWA: manifest, service worker, iconos y página offline ──────────
        if path == "/manifest.webmanifest":
            return self._static(config.MANIFEST_FILE,
                                "application/manifest+json",
                                "public, max-age=3600")
        if path == "/sw.js":
            # no-cache: una versión nueva del SW debe notificarse en seguida
            return self._static(config.SW_FILE, "application/javascript",
                                "no-cache", extra=[("Service-Worker-Allowed", "/")])
        if path == "/offline":
            return self._html(offline_page())
        if path.startswith("/icons/"):
            name = path.rsplit("/", 1)[-1]
            if name in config.ICONS_WHITELIST:
                return self._static(os.path.join(config.ICONS_DIR, name),
                                    "image/png", "public, max-age=604800")
            return self._send(404, "icono no encontrado", "text/plain")
        if path == "/api/shell/state":
            # Contrato del banner común (ECCSA-Shell · docs/CONTRATO.md)
            user = self._user()
            if not user:
                return self._json({"error": "sin sesión"}, 401)
            lugar, ip = self._lugar()
            try:
                st = workers.build_status()
                progs = st.get("programs", [])
                bad = [e["name"] for e in progs
                       if e.get("state") in ("FATAL", "BACKOFF", "EXITED")]
                if st.get("supervisor_error"):
                    sync = "offline"
                elif bad:
                    sync = "error"
                else:
                    sync = "idle"
            except Exception:
                sync, progs = "offline", []
            return self._json({
                "app": {"id": config.APP_ID, "nombre": config.TITLE,
                        "version": config.APP_VERSION},
                "shell": {"version": config._shell_version()},
                "user": {"nombre": user.get("nombre"), "email": user.get("email"),
                         "rol": "admin" if auth.has_perm(user, "AccesoConfiguracion")
                               else "usuario"},
                "sync": {"estado": sync, "pendientes": 0, "ultimo": None},
                "lugar": {"modo": lugar, "ip": ip},
            })
        if path == "/api/status":
            try:
                return self._json(workers.build_status())
            except Exception as exc:
                return self._json({"error": str(exc)}, 500)
        if path == "/login":
            if self._user():
                return self._redirect("/")
            return self._html(login_page(csrf=self._csrf()))
        if path == "/logout":
            return self._redirect("/login")

        # La raíz ES el estado: al abrir el panel se ve el tablero. `/estado`
        # se conserva porque es el href de la navegación, de los logs y de los
        # marcadores viejos (la grilla de módulos se retiró).
        if path in ("/", "/estado"):
            user, done = self._require()
            if done:
                return
            status = workers.build_status()
            ok, err = self._flash(query)
            return self._html(workers_view.render(
                status, user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                **self._shell_ctx()))

        if path == "/logs":
            user, done = self._require()
            if done:
                return
            status = workers.build_status()
            ok, err = self._flash(query)
            return self._html(workers_view.logs_index(
                status, user, csrf=self._csrf(), flash_ok=ok, flash_err=err,
                **self._shell_ctx()))

        if path.startswith("/workers/") and path.endswith("/logs"):
            user, done = self._require()
            if done:
                return
            name = path[len("/workers/"):-len("/logs")]
            text, error = workers.tail_log(name, LOG_LINES)
            return self._html(workers_view.logs_page(name, text, error, user))

        if path == "/configuracion":
            user, done = self._require()
            if done:
                return
            ok, err = self._flash(query)
            return self._html(config_view.render(
                workers.build_status(), user, flash_ok=ok, flash_err=err,
                csrf=self._csrf(), **self._shell_ctx()))

        if path == "/notificaciones":
            user, done = self._require()
            if done:
                return
            ok, err = self._flash(query)
            # ?wa= era la sub-pestaña de WhatsApp dentro de Notificaciones. Ya es
            # su propio módulo, así que un enlace o marcador viejo se manda allá
            # en vez de dejarlo en una pestaña donde ya no existe.
            if "wa" in query:
                params = {"wa": query.get("wa", [""])[0] or "conexion"}
                for clave in ("ok", "err"):
                    if query.get(clave):
                        params[clave] = query.get(clave)[0]
                return self._redirect("/whatsapp?" + urllib.parse.urlencode(params))
            return self._html(notif_view.render(
                user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                **self._shell_ctx(),
                correo_prueba=query.get("para", [""])[0] or user.get("email", ""),
                vista_tg=query.get("tg", [""])[0] or "conexion"))

        if path == "/whatsapp":
            user, done = self._require()
            if done:
                return
            if not auth.has_perm_whatsapp(user):
                return self._html(forbidden_page(
                    "El módulo WhatsApp requiere el permiso AccesoWhatsapp en "
                    "el HUB. Pídeselo al administrador."), 403)
            ok, err = self._flash(query)
            return self._html(whatsapp_view.render(
                user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                vista=query.get("wa", [""])[0] or "conexion",
                chat=query.get("chat", [""])[0] or "",
                **self._shell_ctx()))

        if path == "/avisos":
            user, done = self._require()
            if done:
                return
            if not auth.has_perm(user, "AccesoAppConfig"):
                return self._html(forbidden_page(
                    "La pestaña Avisos requiere el permiso AccesoAppConfig en el "
                    "HUB. Pídeselo al administrador."), 403)
            ok, err = self._flash(query)
            return self._html(avisos_view.render(
                user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                **self._shell_ctx()))

        if path == "/correo":
            user, done = self._require()
            if done:
                return
            # El permiso es AccesoUsuarios y no AccesoMailbox a propósito: esta
            # vista escribe credenciales de correo reales y decide a quién se le
            # da acceso a ellas. AccesoMailbox es el permiso de USUAR el buzón,
            # y una persona con ese permiso no debe poder crear cuentas ni ver
            # con qué usuario se escriben.
            if not auth.has_perm(user, "AccesoUsuarios"):
                return self._html(forbidden_page(
                    "La pestaña Correo requiere el permiso AccesoUsuarios en el "
                    "HUB. Pídeselo al administrador."), 403)
            ok, err = self._flash(query)
            editar = query.get("editar", [""])[0]
            return self._html(correo_view.render(
                user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                **self._shell_ctx(),
                editando=int(editar) if editar.isdigit() else None))

        if path == "/triaje":
            user, done = self._require()
            if done:
                return
            if not auth.has_perm(user, "AccesoUsuarios"):
                return self._html(forbidden_page(
                    "La pestaña Triaje requiere el permiso AccesoUsuarios en el "
                    "HUB: envía correo en nombre de la empresa."), 403)
            ok, err = self._flash(query)
            return self._html(triaje_view.render(
                user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                **self._shell_ctx()))

        if path == "/asistencia":
            user, done = self._require()
            if done:
                return
            if not auth.has_perm(user, "AccesoDeteccionRed"):
                return self._html(forbidden_page(
                    "La pestaña Asistencia requiere el permiso "
                    "AccesoDeteccionRed en el HUB. Pídeselo al "
                    "administrador."), 403)
            fecha = asis_view._fecha_de_query(query.get("fecha", [""])[0])
            ok, err = self._flash(query)
            # El POST de "calcular" redirige acá con el conteo en la URL (este
            # handler no tiene estado entre peticiones), y la vista lo pinta
            # como "Resultado del cálculo".
            calculado = query.get("calculado", [""])[0]
            resumen = None
            if calculado:
                sin_datos = int(query.get("sin_datos", ["0"])[0] or 0)
                resumen = {"guardados": int(calculado or 0),
                           "por_estado": ({"SIN_DATOS": sin_datos}
                                          if sin_datos else {})}
            return self._html(asis_view.render(
                user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                fecha=fecha, usuario=query.get("usuario", [""])[0] or None,
                resumen=resumen, **self._shell_ctx()))

        if path == "/apps":
            user, done = self._require()
            if done:
                return
            if not auth.has_perm(user, "AccesoAppConfig"):
                return self._html(forbidden_page(
                    "La pestaña Apps requiere el permiso AccesoAppConfig en el "
                    "HUB. Pídeselo al administrador."), 403)
            ok, err = self._flash(query)
            return self._html(apps_view.render(
                user, flash_ok=ok, flash_err=err, csrf=self._csrf(),
                **self._shell_ctx()))

        return self._send(404, "No encontrado", "text/plain")

    # ── POST ─────────────────────────────────────────────────────────────────
    def do_POST(self):
        # La API del SPA (/api/panel/...) manda; el resto es el panel viejo,
        # incluido /login y /logout, que sirven a las páginas clásicas.
        if api.atender(self):
            return
        path, _query = self._parts()
        if path == "/clasico" or path.startswith("/clasico/"):
            self._quitar_clasico()
        return Handler._ssr_post(self)

    def _ssr_post(self):
        path, _query = self._parts()

        form = self._read_form()

        if path == "/login":
            return self._post_login(form)
        if path == "/logout":
            return self._post_logout()

        # Login con passkey: JSON con su propio CSRF (sin sesión todavía)
        if path.startswith("/passkey/"):
            return self._passkey_action(path[len("/passkey/"):].strip("/"),
                                        self._read_json())

        # Webhook de WhatsApp (OpenWA): público, el secreto va en la ruta y no
        # hay sesión ni CSRF. Se atiende ANTES del gate. Token que no coincide
        # = 404 (no 401) para no revelar que la ruta existe.
        if path == "/api/wa/entrante":
            return self._send(404, "No encontrado", "text/plain")
        if path.startswith("/api/wa/entrante/"):
            return wa_webhook.atender(
                self, path[len("/api/wa/entrante/"):].strip("/"))

        # Reportes IT: JSON sin CSRF (el front no tiene el token en el formulario).
        # Requiere sesión activa (se valida abajo).
        _saltar_csrf = (path == "/api/panel/reportes")

        # Todo el resto exige sesión + CSRF
        if not _saltar_csrf and not auth.check_csrf(self, form):
            return self._html(page("error",
                '<div class="panel"><div class="empty">' + icono("alert") +
                ' Token de seguridad '
                'inválido o caducado. <a href="/">Recarga la página</a> e '
                'intenta de nuevo.</div></div>'), 403)
        user, done = self._require()
        if done:
            return

        if path.startswith("/workers/"):
            rest = path[len("/workers/"):]
            name, _, action = rest.partition("/")
            return self._worker_action(user, name, action)

        if path.startswith("/configuracion/"):
            rest = path[len("/configuracion/"):]
            name, _, action = rest.partition("/")
            return self._config_action(user, name, action, form)

        if path == "/correo":
            return self._correo_action(user, form)

        if path == "/triaje":
            return self._triaje_action(user, form)

        if path.startswith("/avisos/"):
            segs = [s for s in path[len("/avisos/"):].split("/") if s]
            return self._avisos_action(user, segs, form)

        if path == "/asistencia":
            return self._asistencia_action(user, form)

        if path == "/apps":
            return self._apps_action(user, form)

        if path.startswith("/whatsapp/"):
            segs = [s for s in path[len("/whatsapp/"):].split("/") if s]
            return self._wa_action(user, segs, form)

        if path.startswith("/notificaciones/"):
            segs = [s for s in path[len("/notificaciones/"):].split("/") if s]
            return self._notif_action(user, segs, form)

        return self._send(404, "No encontrado", "text/plain")

    # ── acciones ─────────────────────────────────────────────────────────────
    def _post_login(self, form):
        ip = self._client_ip()
        if not auth.login_allowed(ip):
            return self._html(login_page(locked=True, csrf=self._csrf()), 429)

        if not auth.check_csrf(self, form):
            return self._html(login_page(
                error="Sesión de formulario caducada, vuelve a intentarlo.",
                csrf=self._csrf()), 403)

        email = (form.get("email", [""])[0] or "").strip().lower()
        password = form.get("password", [""])[0] or ""
        if not auth.valid_email(email) or not password:
            return self._html(login_page(error="Correo o contraseña no válidos.",
                                         csrf=self._csrf()))

        user = db.authenticate(email, password)
        if not user:
            auth.register_login_failure(ip)
            time.sleep(0.6)                       # frena la fuerza bruta
            return self._html(login_page(error="Correo o contraseña incorrectos.",
                                         csrf=self._csrf()))

        token = db.create_session_token(user["email"])
        if not token:
            return self._html(login_page(
                error="No se pudo crear la sesión (¿base de datos?).",
                csrf=self._csrf()), 500)
        auth.clear_login_failures(ip)
        db.log_activity(user["email"], "Panel Workers",
                        "Inicio de sesión en el panel")
        secure = config.is_cookie_secure(self)
        return self._redirect("/", extra=[
            ("Set-Cookie", auth.session_cookie(token, secure)),
            ("Set-Cookie", auth.csrf_cookie(self._csrf(), secure)),
        ])

    def _post_logout(self):
        token = auth.read_cookie(self.headers.get("Cookie"), config.COOKIE_NAME)
        user = self._user()
        if user:
            db.log_activity(user["email"], "Panel Workers",
                            "Cierre de sesión en el panel")
        db.delete_session_token(token)
        secure = config.is_cookie_secure(self)
        return self._redirect("/login", extra=[
            ("Set-Cookie", auth.clear_cookie(config.COOKIE_NAME, secure)),
            ("Set-Cookie", auth.clear_cookie(config.CSRF_COOKIE, secure)),
        ])

    def _passkey_action(self, action, payload):
        """
        Login con passkey (WebAuthn). `begin` emite el challenge firmado y
        `finish` verifica la aserción del navegador y crea la sesión —
        mismo resultado que _post_login, pero en JSON para que lo consuma el
        botón del formulario de acceso.
        """
        # CSRF de doble envío: cookie == campo (mismo helper que los formularios)
        if not auth.check_csrf(self, {"csrf": [str(payload.get("csrf") or "")]}):
            return self._json({"ok": False,
                               "msg": "Sesión de formulario caducada, recarga."},
                              403)
        ip = self._client_ip()
        if not auth.login_allowed(ip):
            return self._json({"ok": False,
                               "msg": "Demasiados intentos. Espera un minuto."},
                              429)

        if action == "begin":
            return self._json({"ok": True, **webauthn.begin_login()})

        if action == "finish":
            # Origin del navegador; si algún proxy lo tira, se reconstruye con
            # el X-Forwarded-Proto + Host que entrega Cloudflare.
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip()
                host = (self.headers.get("Host") or "").strip()
                if proto and host:
                    origin = f"{proto}://{host}"
            ok, res = webauthn.verify_login(payload.get("state") or "",
                                            payload.get("credential") or {},
                                            origin)
            if not ok:
                auth.register_login_failure(ip)
                return self._json({"ok": False, "msg": res}, 401)

            token = db.create_session_token(res["email"])
            if not token:
                return self._json({"ok": False,
                                   "msg": "No se pudo crear la sesión (¿BD?)."},
                                  500)
            auth.clear_login_failures(ip)
            db.log_activity(res["email"], "Panel Workers",
                            "Inicio de sesión con passkey")
            secure = config.is_cookie_secure(self)
            return self._json(
                {"ok": True, "redirect": "/",
                 "nombre": res.get("nombre") or res.get("email", "")},
                200,
                extra=[("Set-Cookie", auth.session_cookie(token, secure)),
                       ("Set-Cookie", auth.csrf_cookie(self._csrf(), secure))])

        return self._json({"ok": False, "msg": "Acción no válida"}, 404)

    def _worker_action(self, user, name, action):
        """Ejecuta enable/disable/restart y redirige con mensaje flash."""
        if not auth.has_perm(user, config.PANEL_PERMISSION):
            return self._html(forbidden_page(
                "Falta el permiso AccesoConfiguracion para cambiar workers."), 403)

        fn = {"enable": workers.enable,
              "disable": workers.disable,
              "restart": workers.restart}.get(action)
        if fn is None:
            return self._send(404, "Acción no válida", "text/plain")

        ok, output = fn(name)
        accion_txt = {"enable": "activado", "disable": "deshabilitado",
                      "restart": "reiniciado"}[action]
        if ok:
            db.log_activity(user["email"], "Panel Workers",
                            f"Worker '{name}' {accion_txt}")
            msg = f"Worker '{name}' {accion_txt}."
            if output:
                msg += " " + output.splitlines()[-1]
            url = "/?" + urllib.parse.urlencode({"ok": msg})
        else:
            url = "/?" + urllib.parse.urlencode(
                {"err": f"No se pudo {accion_txt} '{name}': {output or 'error'}"})
        return self._redirect(url)


    # ── WhatsApp: módulo y bandeja ──────────────────────────────────────────
    def _wa_action(self, user, segs, form):
        """
        POST del módulo WhatsApp.

        `conexion`, `avisos`, `grupos` y la prueba son EXACTAMENTE los mismos
        manejadores que ya usaba `/notificaciones/openwa/...`: aquí solo cambia
        la dirección desde la que se llega. La bandeja sí es propia porque
        escribe en `HUB_WhatsappConversaciones` y `HUB_WhatsappEntrante`, tablas
        que Notificaciones no toca.
        """
        if not auth.has_perm_whatsapp(user):
            return self._html(forbidden_page(
                "El módulo WhatsApp requiere el permiso AccesoWhatsapp."), 403)

        bloque = (segs[0] if segs else "").strip()
        if bloque != "conversaciones":
            return self._notif_action(user, segs, form)

        accion = segs[1] if len(segs) > 1 else ""
        chat = (form.get("chat", [""])[0] or "").strip()
        if not chat or not db.get_wa_conversacion(chat):
            return self._wa_flash("Ese chat no existe en la bandeja.", True)

        if accion == "tomar":
            db.set_wa_estado(chat, "HUMANO", user.get("id"))
            self._notif_log(user, f"Conversación de WhatsApp {chat}: la tomó "
                                  f"{user.get('email')}")
            return self._wa_flash("Tomaste la conversación: el bot ya no "
                                  "contesta.", chat=chat)
        if accion == "devolver":
            db.set_wa_estado(chat, "BOT")
            self._notif_log(user, f"Conversación de WhatsApp {chat}: devuelta "
                                  "al bot")
            return self._wa_flash("La conversación volvió al bot.", chat=chat)
        if accion == "cerrar":
            db.set_wa_estado(chat, "CERRADA")
            self._notif_log(user, f"Conversación de WhatsApp {chat}: cerrada")
            return self._wa_flash("Conversación cerrada. El bot no contestará.",
                                  chat=chat)
        if accion == "enviar":
            texto = (form.get("texto", [""])[0] or "").strip()
            if not texto:
                return self._wa_flash("Escribe el texto antes de enviar.", True,
                                      chat=chat)
            try:
                cliente = importlib.import_module("openwa_client")
                ok, msg = cliente.enviar_texto(chat, texto)
            except Exception as exc:
                ok, msg = False, f"{type(exc).__name__}: {exc}"
            if not ok:
                # No se guarda la salida: el historial no puede decir que salió
                # algo que OpenWA rechazó.
                return self._wa_flash(f"No se pudo enviar: {msg}", True,
                                      chat=chat)
            guardado = db.guardar_wa_salida(
                chat, texto, telefono=wa_conv_view.telefono_de(chat),
                nombre=user.get("nombre"), fecha=now_mx())
            self._notif_log(user, f"Conversación de WhatsApp {chat}: respuesta "
                                  "enviada")
            if not guardado:
                return self._wa_flash(
                    "Respuesta enviada, pero no se pudo guardar en el "
                    "historial (¿falta la migración 0066?).", True, chat=chat)
            return self._wa_flash("Respuesta enviada.", chat=chat)

        return self._send(404, "Acción no válida", "text/plain")

    def _wa_flash(self, message, err=False, chat=""):
        """PRG de la bandeja: vuelve a la conversación con el mensaje."""
        params = {("err" if err else "ok"): message, "wa": "conversaciones"}
        if chat:
            params["chat"] = chat
        return self._redirect("/whatsapp?" + urllib.parse.urlencode(params))

    def _notif_action(self, user, segs, form):
        """Guarda o prueba un bloque de la pestaña Notificaciones."""
        bloque = (segs[0] if segs else "").strip()
        accion = segs[1] if len(segs) > 1 else "guardar"
        perm, perm_label = notif_view.PERMISOS.get(bloque, (None, ""))
        if perm and not auth.has_perm(user, perm):
            return self._html(forbidden_page(
                f"El bloque '{bloque}' requiere el permiso {perm_label}."), 403)

        handler = {
            ("canales", "guardar"): self._notif_canales,
            ("telegram", "guardar"): self._notif_telegram_token,
            ("telegram", "probar"): self._notif_telegram_probar,
            ("telegram", "evento"): self._notif_telegram_evento,
            ("telegram", "destinatarios"): self._notif_telegram_dest,
            ("telegram", "vincular"): self._notif_telegram_vincular,
            ("telegram", "desvincular"): self._notif_telegram_desvincular,
            ("telegram", "limpiar"): self._notif_telegram_limpiar,
            ("openwa", "guardar"): self._notif_openwa,
            ("openwa", "probar"): self._notif_openwa_probar,
            ("openwa", "evento"): self._notif_openwa_evento,
            ("openwa", "grupo"): self._notif_openwa_grupo,
            ("openwa", "reenviar"): self._notif_openwa_reenviar,
            ("push", "guardar"): self._notif_push,
            ("push", "probar"): self._notif_push_probar,
            ("correo", "guardar"): self._notif_correo,
            ("correo", "probar"): self._notif_correo_probar,
            ("ia", "guardar"): self._notif_ia,
            ("ia", "probar"): self._notif_ia_probar,
        }.get((bloque, accion))
        if handler is None:
            return self._send(404, "Bloque/acción no válidos", "text/plain")
        return handler(user, form)

    # ── Apps (Fase D) ──────────────────────────────────────────────────────
    class _CorreoError(Exception):
        """Dato inválido del formulario de cuentas. El mensaje va al usuario."""

    def _correo_action(self, user, form):
        """
        POST de la pestaña Correo. Los botones se distinguen por su `accion`.

        Todas las acciones revalidan el permiso: el handler de GET lo revisa para
        mostrar la vista, pero entre que se ve y se pulsa el botón el permiso pudo
        habérsele quitado. Revisar solo en el GET deja una ventana en la que un
        usuario sin permiso todavía puede escribir.

        El CSRF ya lo validó el handler antes de llegar acá.
        """
        if not auth.has_perm(user, "AccesoUsuarios"):
            return self._html(forbidden_page(
                "La pestaña Correo requiere el permiso AccesoUsuarios."), 403)

        from . import db_correo as correo_db

        accion = form.get("accion", [""])[0]
        id_cuenta = form.get("id_cuenta", [""])[0]
        try:
            id_cuenta = int(id_cuenta)
        except (TypeError, ValueError):
            id_cuenta = 0

        if accion == "crear":
            try:
                datos = self._datos_cuenta(form)
            except self._CorreoError as exc:
                return self._redirect("/correo?err=" + urllib.parse.quote(str(exc)))
            faltan = [k for k in ("alias", "email", "servidor_imap",
                                  "servidor_smtp") if not datos.get(k)]
            if faltan:
                return self._redirect(
                    "/correo?err=" + urllib.parse.quote(
                        "Falta: " + ", ".join(faltan)))
            correo_db.crear_cuenta(datos, form.get("password", [""])[0])
            db.log_activity(user.get("email"), "Correo",
                            f"alta de cuenta {datos['email']}")
            return self._redirect(
                "/correo?ok=" + urllib.parse.quote(
                    f"Cuenta creada. Queda PENDIENTE hasta que el worker la "
                    f"valide (hasta 5 minutos)."))

        if accion == "editar":
            if not id_cuenta:
                return self._redirect("/correo?err=No se sabe qué cuenta editar")
            try:
                datos = self._datos_cuenta(form)
            except self._CorreoError as exc:
                return self._redirect("/correo?err=" + urllib.parse.quote(str(exc)))
            correo_db.actualizar_cuenta(
                id_cuenta, datos, form.get("password", [""])[0])
            db.log_activity(user.get("email"), "Correo",
                            f"edición de cuenta #{id_cuenta}")
            return self._redirect(
                "/correo?ok=" + urllib.parse.quote(
                    "Cuenta actualizada. Si cambió el servidor o la contraseña, "
                    "vuelve a PENDIENTE hasta que el worker la valide."))

        if accion == "estado":
            estado = form.get("estado", [""])[0]
            try:
                correo_db.cambiar_estado(id_cuenta, estado)
                db.log_activity(user.get("email"), "Correo",
                                f"cuenta #{id_cuenta} -> {estado}")
                return self._redirect(
                    "/correo?ok=" + urllib.parse.quote(f"Cuenta: {estado}"))
            except ValueError as exc:
                return self._redirect("/correo?err=" + urllib.parse.quote(str(exc)))

        if accion == "asignar":
            marcados = {int(x) for x in form.get("usuarios", []) if str(x).isdigit()}
            # El conjunto COMPLETO, no solo los marcados: si el formulario llega
            # con una persona desmarcada, hay que QUITAR la asignación. Con un
            # "solo agrega" esa persona nunca podría perder el acceso.
            actuales = set(correo_db.usuarios_con_cuenta(id_cuenta))
            for uid in actuales - marcados:
                correo_db.asignar(id_cuenta, uid, False)
            for uid in marcados - actuales:
                correo_db.asignar(id_cuenta, uid, True)
            db.log_activity(
                user.get("email"), "Correo",
                f"asignación de la cuenta #{id_cuenta}: {len(marcados)} usuario(s)")
            return self._redirect(
                "/correo?ok=" + urllib.parse.quote(
                    f"Asignación guardada ({len(marcados)} usuario(s))."))

        if accion == "borrar":
            cuenta = correo_db.obtener_cuenta(id_cuenta)
            if not cuenta:
                return self._redirect("/correo?err=Esa cuenta ya no existe")
            correo_db.borrar_cuenta(id_cuenta)
            db.log_activity(user.get("email"), "Correo",
                            f"BORRÓ la cuenta {cuenta.get('Email')}")
            return self._redirect(
                "/correo?ok=" + urllib.parse.quote(
                    f"Cuenta {cuenta.get('Email')} borrada, con su índice de "
                    f"mensajes."))

        return self._redirect("/correo?err=Acción desconocida")

    def _triaje_action(self, user, form):
        """
        POST de la pestaña Triaje.

        Aprobar **encola** la respuesta en la misma cola que usa la app de
        Mailbox; el envío lo hace el worker en su próximo ciclo. El panel no
        abre SMTP: si lo hiciera, un error de red dejaría la pantalla colgada y
        el correo a medias.
        """
        if not auth.has_perm(user, "AccesoUsuarios"):
            return self._html(forbidden_page(
                "La pestaña Triaje requiere el permiso AccesoUsuarios."), 403)

        from mailbox_worker import triaje as triaje_mod

        accion = form.get("accion", [""])[0]
        try:
            idc = int(form.get("id", ["0"])[0])
        except (TypeError, ValueError):
            idc = 0
        quien = user.get("email") or ""

        try:
            if accion == "aprobar":
                triaje_mod.aprobar(idc, user.get("id") or 1, quien)
                return self._redirect("/triaje?ok=" + urllib.parse.quote(
                    "Respuesta encolada. El worker la envía en su próximo ciclo."))
            if accion == "rechazar":
                triaje_mod.rechazar(idc, quien)
                return self._redirect("/triaje?ok=" + urllib.parse.quote("Descartado."))
            if accion in ("bloquear_remitente", "bloquear_dominio"):
                tipo = "dominio" if accion == "bloquear_dominio" else "email"
                _, tipo_real, valor = triaje_mod.bloquear_desde_clasificacion(
                    idc, tipo, quien)
                return self._redirect("/triaje?ok=" + urllib.parse.quote(
                    f"Bloqueado {tipo_real}: {valor} (aplica a todas las cuentas)."))
            if accion == "bloquear":
                valor = form.get("valor", [""])[0]
                tipo = form.get("tipo", [""])[0] or None
                _, tipo_real, valor_real = triaje_mod.bloquear(
                    valor, tipo=tipo, quien=quien)
                return self._redirect("/triaje?ok=" + urllib.parse.quote(
                    f"Bloqueado {tipo_real}: {valor_real} (aplica a todas las cuentas)."))
            if accion == "importar":
                lista = form.get("lista", [""])[0]
                n, malas = triaje_mod.importar_bloqueos(lista, quien)
                return self._redirect("/triaje?ok=" + urllib.parse.quote(
                    f"{n} entradas importadas, {malas} ignoradas por no ser correo ni dominio."))
            if accion == "desbloquear":
                triaje_mod.eliminar_bloqueo(idc)
                return self._redirect("/triaje?ok=" + urllib.parse.quote(
                    "Bloqueo quitado; el remitente vuelve a entrar."))
            if accion in ("ia_aprobar", "ia_rechazar"):
                from mailbox_worker import ia_filtros as ia_mod
                if accion == "ia_aprobar":
                    r = ia_mod.aprobar_sugerencia(idc, quien, user.get("id") or 1)
                    msg = f"Sugerencia aprobada ({r.get('accion')})."
                else:
                    ia_mod.rechazar_sugerencia(idc, quien)
                    msg = "Sugerencia rechazada; dominio agregado a permitidos."
                return self._redirect("/triaje?ok=" + urllib.parse.quote(msg))
            if accion == "quitar_permitido":
                from mailbox_worker import ia_filtros as ia_mod
                ia_mod.quitar_permitido(idc)
                return self._redirect("/triaje?ok=" + urllib.parse.quote(
                    "Permitido quitado."))
            if accion == "ia_config":
                from mailbox_worker import ia_filtros as ia_mod
                from mailbox_worker.db import ejecuta as _db_ejecuta
                claves = [k for k in ia_mod._IA_CONFIG_KEYS if k in form]
                for k in claves:
                    valor = (form.get(k, [""])[-1] or "").strip()
                    if k in ("mailbox_ia_activa", "mailbox_ia_auto_aplicar",
                             "mailbox_bulk_auto_spam", "mailbox_permitidos_activo",
                             "mailbox_local_activo"):
                        valor = "1" if valor in ("1", "on", "true", "si", "sí") else "0"
                    _db_ejecuta(
                        "IF EXISTS (SELECT 1 FROM HUB_Config WHERE Clave = %s) "
                        "UPDATE HUB_Config SET Valor = %s, Actualizado = GETDATE() WHERE Clave = %s "
                        "ELSE INSERT INTO HUB_Config (Clave, Valor, Actualizado) "
                        "VALUES (%s, %s, GETDATE())",
                        (k, valor[:500], k, k, valor[:500]),
                    )
                return self._redirect("/triaje?ok=" + urllib.parse.quote(
                    "Configuración de filtros IA guardada."))
        except Exception as exc:
            return self._redirect("/triaje?err=" + urllib.parse.quote(str(exc)))
        return self._redirect("/triaje?err=Acción desconocida")

    def _datos_cuenta(self, form):
        """
        El form → el dict que espera `panel.db_correo`.

        Los enteros se convierten aquí y no allá, para que un campo vacío o con
        letras produzca un error con NOMBRE DE CAMPO y no un `ValueError` de
        `int()` sin contexto, que es el error más inútil de depurar de un
        formulario.

        Lanza `_CorreoError` con un mensaje que sí se puede mostrar. Devolver un
        dict con una clave `_error` sería peor: el llamador tendría que acordarse
        de revisarla, y si no se revisa el error sale como un `KeyError` de
        `datos['alias']`, que no dice nada del puerto que estaba mal.
        """
        def txt(k, dflt=""):
            return (form.get(k, [dflt])[0] or dflt).strip()

        def num(k, dflt):
            crudo = txt(k)
            if not crudo:
                return dflt
            try:
                return int(crudo)
            except ValueError:
                raise self._CorreoError(
                    f"El campo «{k}» debe ser un número, no «{crudo}»")

        return {
            "alias": txt("alias"),
            "email": txt("email"),
            "servidor_imap": txt("servidor_imap"),
            "puerto_imap": num("puerto_imap", 993),
            "servidor_smtp": txt("servidor_smtp"),
            "puerto_smtp": num("puerto_smtp", 587),
            "tipo_auth": txt("tipo_auth", "PASSWORD"),
            # Carpeta de IMAP, no una ubicación de oficina. La columna se
            # llama CarpetaRaiz y no existe "Ubicacion": se descubrió porque el
            # INSERT falló contra el esquema real, con los tests en verde porque
            # todos simulan la base.
            "carpeta_raiz": txt("carpeta_raiz", "INBOX") or "INBOX",
            "icono": txt("icono", "📮") or "📮",
            "color": txt("color", "#FF6B00") or "#FF6B00",
            "ventana_dias": num("ventana_dias", 90),
            "max_mensajes": num("max_mensajes", 5000),
        }

    def _avisos_action(self, user, segs, form):
        """Enciende o apaga un tipo de aviso.

        El nombre del tipo viene de la URL, así que se valida contra el catálogo
        de `notif_dispatch.TIPOS` antes de construir la clave. Escribir
        `avisos_push_<lo que venga en la URL>` en HUB_Config dejaría filas
        basura que nadie limpia y que el worker no lee, pero tampoco avisa.

        Ojo con el valor: en HUB_Config el interruptor es "1"/"0". Vaciar la
        casilla NO lo apaga (lo vacío cae al valor por defecto, que es
        encendido), por eso aquí se escribe siempre un 0 explícito.
        """
        import notif_dispatch as nd
        if not auth.has_perm(user, "AccesoAppConfig"):
            return self._send(403, "Sin permiso para cambiar los avisos", "text/plain")
        if len(segs) < 2:
            return self._redirect("/avisos")
        tipo, accion = segs[0], segs[1]
        if tipo not in nd.TIPOS:
            return self._redirect("/avisos")
        if accion == "encender":
            valor = "1"
        elif accion == "apagar":
            valor = "0"
        else:
            return self._redirect("/avisos")
        clave = f"avisos_push_{tipo.lower()}"
        ok, err = db.set_config_values({clave: valor})
        if not ok:
            return self._redirect("/avisos?e=" + err.replace(" ", "+"))
        db.log_activity(user, "Avisos",
                        f"{tipo} {'encendido' if valor == '1' else 'apagado'}")
        return self._redirect("/avisos?ok=" + tipo.lower() + "+"
                              + ("encendido" if valor == "1" else "apagado"))

    def _asistencia_action(self, user, form):
        """
        POST de la pestaña Asistencia. Es POST (y no GET) porque escribir en
        HUB_AsistenciaDiaria no es una lectura: el token CSRF ya lo validó el
        handler antes de llegar acá.
        """
        if not auth.has_perm(user, "AccesoDeteccionRed"):
            return self._html(forbidden_page(
                "La pestaña Asistencia requiere el permiso "
                "AccesoDeteccionRed."), 403)

        fecha = asis_view._fecha_de_query(form.get("fecha", [""])[0])
        if not form.get("calcular"):
            return self._redirect("/asistencia")

        resumen = db.calcular_y_guardar_asistencias_fecha(fecha)
        # El resumen se pasa por la URL porque el handler de GET no tiene estado
        # entre peticiones; los conteos son lo que hace falta ver de inmediato.
        return self._redirect(
            f"/asistencia?fecha={fecha.isoformat()}"
            f"&calculado={resumen.get('guardados', 0)}"
            f"&sin_datos={(resumen.get('por_estado') or {}).get('SIN_DATOS', 0)}")

    def _apps_action(self, user, form):
        """Dispatch de la pestaña Apps: los botones se distinguen por su name."""
        if not auth.has_perm(user, "AccesoAppConfig"):
            return self._html(forbidden_page(
                "La pestaña Apps requiere el permiso AccesoAppConfig."), 403)

        if form.get("add"):
            return self._apps_alta(user, form)
        if form.get("save_all"):
            return self._apps_guardar_todo(user, form)
        if form.get("edit"):
            return self._apps_editar(user, form)
        if form.get("del"):
            return self._apps_borrar(user, form)
        if form.get("clasificar"):
            return self._apps_clasificar(user, form)
        return self._send(404, "Acción no válida", "text/plain")

    def _apps_flash(self, message, err=False):
        url = "/apps?" + urllib.parse.urlencode({"err" if err else "ok": message})
        return self._redirect(url)

    def _apps_log(self, user, accion):
        db.log_activity(user["email"], "Panel Workers", accion)

    @staticmethod
    def _fila_app(fid):
        """Fila del catálogo con ese Id (None si ya no existe)."""
        try:
            fid = int(fid)
        except (TypeError, ValueError):
            return None
        for fila in db.get_config_catalog():
            if fila["Id"] == fid:
                return fila
        return None

    def _apps_alta(self, user, form):
        """Alta de una clave en el catálogo (+ valor inicial opcional)."""
        app = (form.get("app", [""])[0] or "").strip()
        clave = (form.get("clave", [""])[0] or "").strip()
        titulo = (form.get("titulo", [""])[0] or "").strip()
        desc = (form.get("descripcion", [""])[0] or "").strip()
        unidad = (form.get("unidad", [""])[0] or "").strip()
        tipo = (form.get("tipo", [""])[0] or "").strip()
        valor = (form.get("valor", [""])[0] or "")
        orden = (form.get("orden", ["0"])[0] or "0").strip()
        if not tipo:
            return self._apps_flash("Elige el tipo de la clave.", err=True)
        ok, err = db.add_catalog_item(app, clave, titulo, desc, tipo, unidad, orden)
        if not ok:
            return self._apps_flash(f"No se pudo agregar: {err}", err=True)
        if valor:
            okv, errv = db.set_config_values({clave: valor})
            if not okv:
                return self._apps_flash(
                    f"Catálogo creado, pero no se pudo escribir el valor: {errv}",
                    err=True)
        self._apps_log(user, f"Apps: clave '{clave}' agregada a {app}")
        return self._apps_flash(f"Clave '{clave}' agregada a {app}.")

    def _apps_guardar_todo(self, user, form):
        """Guarda de una vez todos los valores del formulario de una app."""
        app = (form.get("app", [""])[0] or "").strip()
        filas = [f for f in db.get_config_catalog() if f["App"] == app]
        por_id = {str(f["Id"]): form.get(f"val{f['Id']}", [None])[0]
                  for f in filas}
        valores, claves = apps_view.valores_del_bloque(filas, por_id)
        if not valores:
            return self._apps_flash("Sin cambios: no hay valores que guardar.")
        ok, err = db.set_config_values(valores)
        if not ok:
            return self._apps_flash(f"No se pudieron guardar: {err}", err=True)
        extra = ", ".join(claves[:5]) + ("…" if len(claves) > 5 else "")
        self._apps_log(user, f"Apps: {len(valores)} valor(es) de {app} "
                             f"guardados ({extra})")
        return self._apps_flash(f"{len(valores)} valor(es) de {app} guardados.")

    def _apps_editar(self, user, form):
        """Guarda título/tipo/descripción y el valor de UNA fila."""
        fid = (form.get("edit", [""])[0] or "").strip()
        fila = self._fila_app(fid)
        if not fila:
            return self._apps_flash("Esa clave ya no está en el catálogo.", err=True)
        titulo = (form.get(f"t{fid}", [fila["Titulo"]])[0] or "").strip()
        desc = (form.get(f"d{fid}", [fila["Descripcion"]])[0] or "").strip()
        tipo = (form.get(f"tipo{fid}", [fila["Tipo"]])[0] or fila["Tipo"]).strip()
        ok, err = db.update_catalog_item(fila["Id"], titulo, desc, tipo,
                                         fila["Unidad"], fila["Orden"])
        if not ok:
            return self._apps_flash(f"No se pudo guardar: {err}", err=True)
        incluir, raw = apps_view.valor_editable(
            tipo, form.get(f"val{fid}", [None])[0])
        if incluir:
            okv, errv = db.set_config_values({fila["Clave"]: raw})
            if not okv:
                return self._apps_flash(
                    f"Metadatos guardados; el valor no: {errv}", err=True)
        self._apps_log(user, f"Apps: '{fila['Clave']}' ({fila['App']}) actualizada")
        return self._apps_flash(f"Clave '{fila['Clave']}' guardada.")

    def _apps_borrar(self, user, form):
        """Quita la fila del catálogo (HUB_Config conserva el valor)."""
        fid = (form.get("del", [""])[0] or "").strip()
        fila = self._fila_app(fid)
        if not fila:
            return self._apps_flash("Esa clave ya no está en el catálogo.", err=True)
        ok, err = db.delete_catalog_item(fila["Id"])
        if not ok:
            return self._apps_flash(f"No se pudo borrar: {err}", err=True)
        self._apps_log(user, f"Apps: '{fila['Clave']}' quitada del catálogo")
        return self._apps_flash(f"Clave '{fila['Clave']}' fuera del catálogo.")

    def _apps_clasificar(self, user, form):
        """Mueve una clave de 'sin clasificar' al catálogo de una app."""
        idx = (form.get("clasificar", [""])[0] or "").strip()
        clave = (form.get(f"k{idx}", [""])[0] or "").strip()
        app = (form.get(f"app{idx}", [""])[0] or "").strip()
        titulo = (form.get(f"tit{idx}", [""])[0] or "").strip() or clave
        tipo = (form.get(f"tipo{idx}", [""])[0] or "text").strip()
        if not clave:
            return self._apps_flash("No se reconoció la clave.", err=True)
        if not app:
            return self._apps_flash("Indica la app a la que pertenece la clave.",
                                    err=True)
        ok, err = db.add_catalog_item(app, clave, titulo, "", tipo, "", 0)
        if not ok:
            return self._apps_flash(f"No se pudo clasificar: {err}", err=True)
        self._apps_log(user, f"Apps: '{clave}' clasificada en {app}")
        return self._apps_flash(f"'{clave}' ahora vive en {app}.")

    # ── Telegram ───────────────────────────────────────────────────────────
    def _notif_canales(self, user, form):
        """Guarda los tres interruptores maestros de canales."""
        fallidos = []
        for canal in canales.CANALES:
            valores = form.get(canal)
            if not valores:
                continue
            valor = str(valores[-1]).strip().lower() in (
                "1", "true", "on", "si", "sí")
            try:
                canales.guardar(canal, valor)
            except Exception:
                fallidos.append(canal)

        if fallidos:
            return self._notif_flash(
                "No se pudieron guardar: " + ", ".join(fallidos), err=True)
        self._notif_log(user, "Interruptores de canales actualizados")
        return self._notif_flash("Canales guardados.")

    def _notif_telegram_token(self, user, form):
        token = (form.get("telegram_bot_token", [""])[0] or "").strip()
        if not token:
            return self._notif_flash("Sin cambios: el token quedó vacío (no se borra lo guardado).")
        ok, err = db.set_config_values({"telegram_bot_token": token})
        if not ok:
            return self._notif_flash(f"No se pudo guardar el token: {err}", err=True)
        self._notif_log(user, "Token de Telegram actualizado")
        return self._notif_flash("Token de Telegram guardado.")

    def _notif_openwa(self, user, form):
        """
        Guarda la conexion a OpenWA. Solo se escribe lo que venga en el
        formulario: la casilla de la API key se deja en blanco a proposito (es
        un campo password) y vacio significa "no la toques", no "borrala". Para
        borrarla de verdad se manda el texto `BORRAR`.
        """
        api_key = (form.get("openwa_api_key", [""])[0] or "").strip()
        base_url = (form.get("openwa_base_url", [""])[0] or "").strip()
        session_id = (form.get("openwa_session_id", [""])[0] or "").strip()

        valores = {}
        if api_key:
            if api_key.strip().upper() == "BORRAR":
                valores["openwa_api_key"] = ""
            else:
                valores["openwa_api_key"] = api_key
        if base_url:
            valores["openwa_base_url"] = base_url
        if session_id:
            valores["openwa_session_id"] = session_id

        if not valores:
            return self._notif_flash("Sin cambios: no se envió ningún valor.",
                                     vista_wa="conexion")
        ok, err = db.set_config_values(valores)
        if not ok:
            return self._notif_flash(f"No se pudo guardar la conexión: {err}", err=True,
                                     vista_wa="conexion")
        self._notif_log(user, "Conexión de OpenWA (WhatsApp) actualizada")
        return self._notif_flash("Conexión de OpenWA guardada.", vista_wa="conexion")

    def _notif_openwa_grupo(self, user, form):
        """
        Agrega un grupo al `Telefonos` de un aviso.

        El id NO se escribe a mano: sale de la lista de la sesion en la
        sub-pestaña Grupos, asi que se valida que sea un `@g.us` completo antes
        de guardarlo. Se conserva el resto del aviso (plantilla, adjunto,
        activo): solo cambia la lista de destinatarios.
        """
        import importlib
        eid = (form.get("IdEvento", [""])[0] or "").strip()
        chat = (form.get("ChatId", [""])[0] or "").strip()
        if not eid:
            return self._notif_flash("Elige el aviso al que se agrega el grupo.",
                                     err=True, vista_wa="grupos")
        try:
            chat = importlib.import_module("openwa_client").normalizar_chat_id(chat)
        except Exception:
            chat = None
        if not chat or not chat.endswith("@g.us"):
            return self._notif_flash(
                f"Ese id no es un grupo de WhatsApp: {chat or '(vacío)'}.",
                err=True, vista_wa="grupos")

        evento = db.get_openwa_evento(eid)
        if not evento:
            return self._notif_flash(f"El aviso '{eid}' no existe.", err=True,
                                     vista_wa="grupos")
        actuales = [t.strip() for t in (evento.get("Telefonos") or "")
                    .replace("\n", ",").replace(";", ",").split(",") if t.strip()]
        if chat in actuales:
            return self._notif_flash(f"El grupo ya estaba en {eid}.",
                                     vista_wa="avisos")
        ok, err = db.update_openwa_evento(
            eid, evento.get("PlantillaMensaje") or "",
            ", ".join(actuales + [chat]), evento.get("AdjuntarArchivo"),
            evento.get("Activo"))
        if not ok:
            return self._notif_flash(f"No se pudo agregar el grupo: {err}",
                                     err=True, vista_wa="grupos")
        self._notif_log(user, f"Grupo agregado al aviso de WhatsApp {eid}")
        return self._notif_flash(f"Grupo agregado al aviso {eid}.",
                                 vista_wa="avisos")

    def _notif_openwa_reenviar(self, user, form):
        """
        Manda el último caso real de un aviso a los teléfonos de ese aviso, para
        probar que el texto y el adjunto salen bien sin esperar a que algo pase.

        Se encola (no se manda directo) a propósito: así recorre el mismo camino
        que un aviso de verdad y aparece en el Historial, que es donde se
        comprueba si llegó.
        """
        import importlib
        eid = (form.get("IdEvento", [""])[0] or "").strip()
        if not eid:
            return self._notif_flash("Falta el aviso.", err=True, vista_wa="avisos")
        try:
            alertas = importlib.import_module("openwa_alerts")
            ok, msg = alertas.reenviar_ultimo(eid)
        except Exception as exc:
            self._notif_log(user, f"Reenvío del aviso {eid}: ERROR")
            return self._notif_flash(f"No se pudo reenviar: {exc}", err=True,
                                     vista_wa="avisos")
        self._notif_log(user, f"Reenvío del aviso {eid}: {'OK' if ok else 'sin envío'}")
        return self._notif_flash(msg, err=not ok, vista_wa="avisos")

    def _notif_openwa_probar(self, user, form):
        destino = (form.get("openwa_prueba_numero", [""])[0] or "").strip()
        ok, msg = workers.test_openwa(destino)
        self._notif_log(user, f"Prueba de OpenWA: {'OK' if ok else 'ERROR'}")
        return self._notif_flash(f"OpenWA: {msg}", err=not ok, vista_wa="conexion")

    def _notif_openwa_evento(self, user, form):
        eid = (form.get("IdEvento", [""])[0] or "").strip()
        plantilla = (form.get("PlantillaMensaje", [""])[0] or "")
        telefonos = (form.get("Telefonos", [""])[0] or "")
        adjunto = (form.get("AdjuntarArchivo", ["0"])[0] or "0") == "1"
        activo = (form.get("Activo", ["0"])[0] or "0") == "1"
        if not eid:
            return self._notif_flash("Falta el evento.", err=True, vista_wa="avisos")

        # Avisa antes de guardar si hay numeros que no son validos: es mas util
        # saberlo al pegar que descubrir que a medias llego el aviso.
        import importlib
        try:
            validos, rechazados = importlib.import_module(
                "openwa_client").normalizar_chat_ids(telefonos)
        except Exception:
            validos, rechazados = [], []
        if rechazados:
            return self._notif_flash(
                f"No se guardó: no son números → {', '.join(rechazados)}. "
                f"Escríbelos con clave de país (ej. 5218123211516).", err=True,
                vista_wa="avisos")

        ok, err = db.update_openwa_evento(eid, plantilla, telefonos, adjunto, activo)
        if not ok:
            return self._notif_flash(f"No se pudo guardar el evento: {err}", err=True,
                                     vista_wa="avisos")
        a_donde = (f" a {len(validos)} número(s)" if validos
                   else " (sin números: no se enviará nada)")
        self._notif_log(user, f"Aviso de WhatsApp {eid} actualizado")
        return self._notif_flash(f"Aviso {eid} guardado{a_donde}.", vista_wa="avisos")

    def _notif_telegram_probar(self, user, form):
        ok, msg = workers.test_telegram_bot()
        self._notif_log(user, f"Prueba de token de Telegram: {'OK' if ok else 'ERROR'}")
        return self._notif_flash(f"Token de Telegram: {msg}", err=not ok)

    def _notif_telegram_evento(self, user, form):
        eid = (form.get("IdEvento", [""])[0] or "").strip()
        plantilla = (form.get("PlantillaMensaje", [""])[0] or "")
        adjunto = (form.get("AdjuntarArchivo", ["0"])[0] or "0") == "1"
        activo = (form.get("Activo", ["0"])[0] or "0") == "1"
        if not eid:
            return self._notif_flash("Falta el evento.", err=True, vista_wa="avisos")
        ok, err = db.update_telegram_evento(eid, plantilla, adjunto, activo)
        if not ok:
            return self._notif_flash(f"No se pudo guardar el evento: {err}", err=True)
        self._notif_log(user, f"Plantilla del evento '{eid}' actualizada")
        return self._notif_flash(f"Evento '{eid}' guardado.", vista="eventos")

    def _notif_telegram_dest(self, user, form):
        eid = (form.get("IdEvento", [""])[0] or "").strip()
        ids = [i for i in form.get("ids", []) if str(i).isdigit()]
        if not eid:
            return self._notif_flash("Falta el evento.", err=True, vista_wa="avisos")
        ok, err = db.set_telegram_destinatarios(eid, ids)
        if not ok:
            return self._notif_flash(f"No se pudieron guardar los destinatarios: {err}", err=True)
        self._notif_log(user, f"Destinatarios de '{eid}' actualizados ({len(ids)})")
        return self._notif_flash(
            f"Destinatarios de '{eid}' guardados ({len(ids)}).",
            vista="destinatarios")

    def _notif_telegram_vincular(self, user, form):
        """Vincula manualmente un usuario del HUB con su chat de Telegram."""
        uid = (form.get("IdUsuario", [""])[0] or "").strip()
        chat = (form.get("ChatId", [""])[0] or "").strip()
        nombre = (form.get("NombreTelegram", [""])[0] or "").strip()
        if not (uid.isdigit() and chat.isdigit() and int(chat) > 0):
            return self._notif_flash(
                "Selecciona un usuario y un Chat ID mayor a 0.", err=True,
                vista="vinculados")
        ok, err = db.add_telegram_usuario(int(uid), int(chat), nombre, "")
        if not ok:
            return self._notif_flash(f"No se pudo vincular: {err}", err=True,
                                     vista="vinculados")
        self._notif_log(user, f"Usuario {uid} vinculado a Telegram "
                              f"(ChatId {chat})")
        return self._notif_flash(f"Usuario vinculado a Telegram "
                                 f"(ChatId {chat}).", vista="vinculados")

    def _notif_telegram_desvincular(self, user, form):
        """Quita la vinculación de un usuario con Telegram."""
        uid = (form.get("IdUsuario", [""])[0] or "").strip()
        if not uid.isdigit():
            return self._notif_flash("Falta el usuario.", err=True,
                                     vista="vinculados")
        ok, err = db.unlink_telegram_usuario(int(uid))
        if not ok:
            return self._notif_flash(f"No se pudo desvincular: {err}", err=True,
                                     vista="vinculados")
        self._notif_log(user, f"Usuario {uid} desvinculado de Telegram")
        return self._notif_flash(f"Usuario {uid} desvinculado.",
                                 vista="vinculados")

    def _notif_telegram_limpiar(self, user, form):
        """Borra el historial de envíos con más de 30 días."""
        ok, err = db.limpiar_telegram_historial(30)
        if not ok:
            return self._notif_flash(f"No se pudo limpiar: {err}", err=True,
                                     vista="historial")
        self._notif_log(user, "Historial de Telegram limpiado (>30 días)")
        return self._notif_flash("Historial limpiado (>30 días).",
                                 vista="historial")

    # ── Push ───────────────────────────────────────────────────────────────
    def _notif_push(self, user, form):
        cfg = db.get_push_config()
        public = (form.get("VapidPublicKey", [""])[0] or "").strip()
        privada = (form.get("VapidPrivateKey", [""])[0] or "").strip()
        email = (form.get("VapidEmail", [""])[0] or "").strip()
        if not privada:
            privada = cfg.get("private", "")          # en blanco = no cambiar
        if not public:
            public = cfg.get("public", "")
        ok, err = db.save_push_config(public, privada, email)
        if not ok:
            return self._notif_flash(f"No se pudieron guardar las claves VAPID: {err}", err=True)
        self._notif_log(user, "Claves VAPID actualizadas")
        return self._notif_flash("Claves VAPID guardadas.")

    def _notif_push_probar(self, user, form):
        ok, msg = probes.probe_push()
        self._notif_log(user, f"Push de prueba: {'OK' if ok else 'ERROR'}")
        return self._notif_flash(msg, err=not ok)

    # ── Correo SMTP ────────────────────────────────────────────────────────
    def _notif_correo(self, user, form):
        puerto = (form.get("port", [""])[0] or "").strip()
        try:
            puerto = int(puerto)
            if not 1 <= puerto <= 65535:
                raise ValueError
        except ValueError:
            return self._notif_flash("El puerto debe estar entre 1 y 65535.", err=True)
        cfg = db.get_email_config()
        password = (form.get("password", [""])[0] or "").strip()
        if not password:
            password = cfg.get("password", "")        # en blanco = no cambiar
        ok, err = db.save_email_config(
            (form.get("smtp_server", [""])[0] or "").strip(),
            puerto,
            (form.get("username", [""])[0] or "").strip(),
            password,
            (form.get("use_ssl", ["0"])[0] or "0") == "1",
            (form.get("use_tls", ["0"])[0] or "0") == "1",
            (form.get("require_auth", ["0"])[0] or "0") == "1")
        if not ok:
            return self._notif_flash(f"No se pudo guardar la config SMTP: {err}", err=True)
        self._notif_log(user, "Configuración SMTP actualizada")
        return self._notif_flash("Configuración SMTP guardada.")

    def _notif_correo_probar(self, user, form):
        destino = (form.get("destino", [""])[0] or "").strip()
        ok, msg = probes.probe_smtp(db.get_email_config(), destino)
        self._notif_log(user, f"Prueba de correo a '{destino}': {'OK' if ok else 'ERROR'}")
        url = "/notificaciones?" + urllib.parse.urlencode(
            {("ok" if ok else "err"): msg, "para": destino})
        return self._redirect(url)

    # ── IA ─────────────────────────────────────────────────────────────────
    def _notif_ia(self, user, form):
        cfg = db.get_ai_config()
        api_key = (form.get("api_key", [""])[0] or "").strip()
        if not api_key:
            api_key = cfg.get("api_key", "")          # en blanco = no cambiar
        ok, err = db.save_ai_config(
            (form.get("provider", [""])[0] or "").strip() or "google_gemini",
            api_key,
            (form.get("model", [""])[0] or "").strip() or "gemini-2.0-flash")
        if not ok:
            return self._notif_flash(f"No se pudo guardar la config de IA: {err}", err=True)
        self._notif_log(user, "Configuración de IA actualizada")
        return self._notif_flash("Configuración de IA guardada.")

    def _notif_ia_probar(self, user, form):
        ok, msg = probes.probe_ai(db.get_ai_config())
        self._notif_log(user, f"Prueba de IA: {'OK' if ok else 'ERROR'}")
        return self._notif_flash(msg, err=not ok)

    # ── utilidades comunes ─────────────────────────────────────────────────
    def _notif_flash(self, message, err=False, vista="", vista_wa=""):
        """
        PRG: vuelve a la pagina de Notificaciones con el mensaje, conservando la
        sub-pestaña en la que se estaba (?tg= de Telegram, ?wa= de WhatsApp).
        """
        params = {("err" if err else "ok"): message}
        if vista:
            params["tg"] = vista
        if vista_wa:
            # WhatsApp ya es su propio módulo: el aviso vuelve ahí aunque la
            # acción venga de un enlace viejo de /notificaciones.
            params["wa"] = vista_wa
            return self._redirect("/whatsapp?" + urllib.parse.urlencode(params))
        url = "/notificaciones?" + urllib.parse.urlencode(params)
        return self._redirect(url)

    def _notif_log(self, user, accion):
        db.log_activity(user["email"], "Panel Workers", accion)

    def _config_action(self, user, name, action, form):
        """
        Guarda la configuración de un worker (o ejecuta una prueba).
        Los valores secretos en blanco significan "no cambiar" y por eso
        nunca se registran en la bitácora ni en el mensaje flash.
        """
        if not auth.has_perm(user, config.PANEL_PERMISSION):
            return self._html(forbidden_page(
                "Falta el permiso AccesoConfiguracion para editar la "
                "configuración de los workers."), 403)
        if not spec.spec_for(name):
            return self._send(404, "Worker sin configuración declarada", "text/plain")

        if action == "probar":
            if name != "telegram_worker":
                return self._send(404, "Prueba no disponible", "text/plain")
            ok, msg = workers.test_telegram_bot()
            db.log_activity(user["email"], "Panel Workers",
                            f"Prueba de token de Telegram: {'OK' if ok else 'ERROR'}")
            url = "/configuracion?" + urllib.parse.urlencode(
                {"ok" if ok else "err": f"Token de Telegram: {msg}"})
            return self._redirect(url)

        if action:
            return self._send(404, "Acción no válida", "text/plain")

        env_updates, cfg_updates, error = parse_config_form(name, form)
        if error:
            url = "/configuracion?" + urllib.parse.urlencode({"err": error})
            return self._redirect(url)

        detalles = []
        if env_updates:
            ok, out = envconf.write_env(name, env_updates)
            if not ok:
                url = "/configuracion?" + urllib.parse.urlencode(
                    {"err": f"No se pudo guardar la configuración de '{name}': "
                            f"{out or 'error'}"})
                return self._redirect(url)
            detalles.append(f"{len(env_updates)} variable(s) de entorno")
        if cfg_updates:
            ok, out = db.set_config_values(cfg_updates)
            if not ok:
                url = "/configuracion?" + urllib.parse.urlencode(
                    {"err": f"HUB_Config rechazó los valores: {out}"})
                return self._redirect(url)
            detalles.append(f"{len(cfg_updates)} clave(s) HUB_Config")

        if not detalles:
            msg = f"Sin cambios en '{name}' (campos vacíos)."
        else:
            msg = f"Configuración de '{name}' guardada: {' + '.join(detalles)}."
            db.log_activity(user["email"], "Panel Workers",
                            f"Config '{name}' actualizada: "
                            f"{', '.join(sorted(list(env_updates) + list(cfg_updates)))}")
        url = "/configuracion?" + urllib.parse.urlencode({"ok": msg})
        return self._redirect(url)


def run_server(host="0.0.0.0", port=None):
    """Arranca el panel (lo invoca status_server.py bajo supervisord)."""
    port = port or config.PANEL_PORT
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"[panel] Panel de control en http://{host}:{port}/  "
          f"(datos: {config.DATA_DIR})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    run_server()
