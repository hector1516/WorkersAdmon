# AGENTS.md — WorkersAdmon

Repo del contenedor **`workersadmon`**: los workers de fondo de ECCSA + la
página de estado de los mismos. **Independiente de `field`, `admon` y `HUB`.**

## Arquitectura

| Capa | Archivo(s) | Rol |
|---|---|---|
| Imagen | `Dockerfile` | python:3.11-slim + freetds + smbclient + supervisor. Playwright **solo** con `--build-arg WITH_PLAYWRIGHT=1` |
| Arranque | `docker/entrypoint.sh` | genera `secretos_local.py` desde env vars → `/etc/hosts` Fileserver → activa los workers listados en `/data/workers_enabled.txt` → `supervisord` |
| Programas activos | `docker/conf.d/*.conf` | **hoy solo `status_web`** en la imagen; al habilitar uno, `enable_worker` copia aquí su conf desde `conf.d.available/` |
| Plantillas | `docker/conf.d.available/*.conf` | Las 15 confs (10 de HUB/mcp + **4 de Field**: `avisos`, `file_indexer`, `legends_cron`, `legends_audit`, + `mailbox_worker`), **todas habilitadas desde el 2026-09-26** (lista vigente en `/data/workers_enabled.txt`) |
| Código Field | `api/` | snapshot de `field/api` (crons + `db.py`/`config.py`/`auth.py`/`routers/`); los conf de Field usan `directory=/app/api` y `environment=TZ="UTC"` |
| Helpers | `docker/bin/` | `enable_worker`, `disable_worker`, `workers_list` |
| Panel | `status_server.py` → `panel/` | **Interfaz de control** en `STATUS_PORT` (8080): login HUB, pestañas Workers (activar/desactivar/reiniciar/logs), **Configuración** (`panel/spec.py` + `panel/envconf.py`), **Notificaciones** (`panel/views/notifications.py` + `panel/probes.py`) y **Apps** (`panel/views/apps.py`), `GET /api/status` (JSON) |
| Heartbeats | `worker_heartbeat.py` | escribe `/data/heartbeats/<worker>.json` con la última ejecución |
| Datos | `eccsa_db.py`, `config_db.py` | snapshot de la capa de datos de HUB (misma BD `ECCSA_Admon`) |

## Ecosistema sin Streamlit (2026-09-27)

- La app del **HUB (Streamlit) está retirada**: no se toma en cuenta para nada
  (ni para versiones, ni para desplegar, ni para el shell). `hub_python` queda
  apagado salvo que se vuelva a levantar.
- Por lo tanto **esta imagen no lleva Streamlit** (ni `pandas`, `altair` ni
  `openpyxl`): se quitaron de `requirements.txt` tras verificar con un import
  real que ni el panel ni los 14 workers los necesitan. La imagen bajó de
  2.93 GB a 2.45 GB.
- Quedaron 3 imports *tolerantes* (`try/except ImportError`) por si acaso:
  `eccsa_db.py` y `telegram_alerts.py` (ya lo eran: usan `st.session_state` /
  `st.cache_data` con fallback) y `views/vales_oxxogas.py` + `views/utils.py`
  (la UI de HUB que ya no se usa; los workers solo llaman
  `fetch_and_sync_oxxogas_emails`, que no toca `st` cuando recibe `user_id`).
- Ojo: `views/` es carpeta de UI heredada del HUB. La lógica que usan los
  workers (sync de vales) vive ahí; si algún día se quiere limpiar, mover
  `fetch_and_sync_oxxogas_emails` a un módulo sin `views/`.

> Bitácora del 29-sep al 04-oct (retirada del HUB, avisos por WhatsApp con
> OpenWA, el vale perdido, el escáner 5 días ciego y el cambio de servidor):
> **`docs/BITACORA-2026-09-29_10-04.md`**. Para los síntomas y soluciones de las fallas
> de siempre: `docs/TROUBLESHOOTING.md`.

## Infra fuera del contenedor (Aprende de esto)

Lo que vive **fuera** de un contenedor y no está versionado, se pierde cuando se
mueve el stack, y el síntoma es que el consumidor sigue "vivo" mientras nadie
produce. Ya pasó con el escáner: 5 días sin escaneos y el panel mostraba el
latido del worker como señal de que todo bien.

Regla: **si algo produce datos que el panel consume, va versionado**, aunque
corra en el host. `network_scanner_host.py` y su `.service` están en el repo por
eso. Y si un proceso externo puede dejar de generar en silencio, tiene que haber
un indicador que mire **el dato**, no el latido.

## Avisos por WhatsApp (OpenWA)

OpenWA es un gateway de WhatsApp (`whatsapp-web.js`) que corre como `openwa-api`
en la red docker `openwa_default`. La app le pide por HTTP que mande mensajes:
**no** se habla con WhatsApp directamente.

| | |
|---|---|
| Base (dentro de docker) | `http://openwa:2785` — **por hostname**, nunca por IP: OpenWA tiene un guard anti-SSRF que rechaza callbacks a IPs internas |
| Auth | header `X-API-Key` |
| Sesión | `openwa_session_id` en `HUB_Config` (la `principal`, ya conectada) |
| API key | **se pega en la pantalla** (`Notificaciones > Conexion > OpenWA`), en `HUB_Config` como `openwa_api_key`. `OPENWA_API_KEY` del entorno es solo el respaldo para CI/tests |
| Endpoints | `GET /api/health` (publico) · `POST /api/sessions/{id}/messages/send-text` · `.../send-document` · `.../send-image` |

Archivos: `openwa_client.py` (HTTP + normalizacion de numeros) ·
`openwa_alerts.py` (dispatcher) · `cron_sync_openwa.py` (worker, corre como
`openwa_worker`) · `notif_messages.py` (**lo que se dice, compartido con
Telegram**) · migracion `0043_openwa_whatsapp.sql` (`HUB_WhatsappEventos`,
`HUB_WhatsappQueue`).

**Reglas que ya se aprendieron:**

1. El multimedia va **en base64 dentro del JSON** (campo `base64`), no multipart,
   y `mimetype` es obligatorio cuando se manda base64.
2. `workersadmon` tiene que estar en la red `openwa_default`
   (`docker network connect openwa_default workersadmon`). `build.ps1` ya
   recrea el contenedor en **todas** sus redes, asi que no se pierde al
   redesplegar.
3. Los destinatarios son **telefonos escritos a mano, separados por comas**
   (`Telefonos` del evento). Un numero de 11 digitos que empieza con 1 se
   **rechaza**: es ambiguo entre el formato antiguo de Mexico y uno de EUA, y
   adivinar produce un numero valido que no es de nadie.
4. La API key nunca se loguea: `openwa_client._limpiar_detalle` la tapa antes de
   devolver cualquier error (al log del worker va justo lo que se devuelve).
5. El aviso **no se guarda como evento**: en la cola solo queda el texto ya
   rendido (y se borra a los 30 días). El botón "🧪 Reenviar último" por eso
   reconstruye el caso releyendo el último registro de la tabla del módulo
   (`HUB_RegistroKilometros`, `HUB_OxxoGasTickets` con su foto,
   `ReportesServicio` firmado) en vez de reenviar la fila de la cola. El saldo
   no es un evento: es una revisión periódica, y ahí manda el estado de ahora.
6. Las fotos de los tickets con `IdSolicitudVale` llegan con **16 bytes de
   basura antes del JPEG** (quien las escribe es el flujo de Vale QR de Field).
   PIL no las abre, así que `notif_messages._recuperar_jpeg` recorta el JPEG de
   adentro (`ff d8 ff`). Si se vuelve a topar con basura, es que cambió el
   sobre y hay que ajustar ahí, no en el JPEG.
7. En `oxxogas_vales_automation`, **toda captura de pantalla va por
   `_capturar_debug()`**: peladas, un screenshot lento tumba la generación y el
   vale se pierde (o se cobra dos veces). Hay una prueba que lo vigila.
8. El barrido lo hace `network_scanner_host.py`, que corre **en el HOST**
   (servicio systemd `network-scanner-host`), no en el contenedor: descubrir
   equipos exige ver la tabla ARP y un contenedor solo ve a su gateway. Barre con
   `ping` + `/proc/net/arp` (en WebbApps no hay `arp-scan` ni `pymssql`) y
   guarda los hallazgos por el contenedor. Si el servicio no está, el worker
   sigue "vivo" y no falla nunca: por eso la banda de Asistencia avisa cuando el
   último escaneo real es viejo.
9. La cola reintenta 3 veces y luego marca `FALLADO` con el motivo. Los
   adjuntos pesan, asi que se limpia lo cerrado a mas de 30 dias
   (`limpiar_openwa_historial`), nunca lo pendiente.


## Regla de oro: un worker = 3 cosas

1. **Código**: `<worker>.py` en la raíz (loop infinito con `try/except` + `time.sleep`).
2. **Conf**: `docker/conf.d.available/<worker>.conf` (patrón idéntico a los existentes).
3. **Heartbeat**: llamar `heartbeat("<worker>", detail=..., count=...)` **cada ciclo**
   para que la página de estado muestre la última ejecución.

Nada corre solo por existir: hay que ejecutar
`docker exec workersadmon enable_worker <worker>` (agrega el nombre a
`/data/workers_enabled.txt`, que vive en el **volumen** y sobrevive a recrear
el contenedor).

## Avisos push (`notif_dispatch.py` + `cron_avisos_push.py`)

> **El contrato completo está en `shell/docs/PUSH.md`** (repo ECCSA-Shell):
> las tres condiciones de iOS, el payload, los handlers del service worker, los
> endpoints y la receta para meter push en otra app. Lo de aquí es solo cómo lo
> usa ESTE contenedor.

El canal push de las PWA. La decisión está en `notif_dispatch.py` (biblioteca
sin bucle, probada sin BD) y el turno en `cron_avisos_push.py` (programa
`avisos_push`). Los **cuatro** eventos salen de datos que **otra** app escribió:
el ticket OxxoGas lo captura Field y la firma de la cotización la hace el cliente
desde Field, y el aviso lo tiene que ver quien abre Cotizaciones en Admon.

El **reporte firmado no pasa por este worker**: Field manda un push directo, en
el momento, al creador del reporte y a los técnicos involucrados
(`ReportesServicioTecnicos`), deduplicando y excluyendo a quien firmó. Se retiró
`REPORTE_FIRMADO` de `DETECTORES` para que `encolar` no lo reparta a todos los
usuarios con `AccesoReportes`. En firma remota el técnico está esperando esa
confirmación; la cola central solo entrega de lunes a viernes 09:00-18:30 y
podía avisarle hasta el día siguiente.

| | |
|---|---|
| Worker | `cron_avisos_push.py` + `docker/conf.d.available/avisos_push.conf` + `heartbeat("avisos_push", ...)` |
| Tablas | `HUB_PushSuscripciones` y `HUB_AvisosCola` (migración `0056`) |
| Config | `HUB_Config` (`avisos_push_*`), catalogadas en `HUB_ConfigCatalogo` con `App='admon'` |
| Claves VAPID | `HUB_PushConfig` (las mismas de siempre; se normalizan a 32 bytes crudos) |
| Env | `AVISOS_APP`, `AVISOS_CICLO_SEG`, `AVISOS_LIMPIAR_CADA` |

Reglas que ya se aprendieron:

1. **Una suscripción push pertenece a un ORIGEN.** Por eso la tabla lleva `App`:
   un endpoint registrado en `admon.ecc-sa.com.mx` lo atiende el service worker de
   ese origen, así que mandarle un aviso de Field lo mostraría Mailbox. Se
   corrigió en la 0056 creando `HUB_PushSuscripciones` en vez de alterar
   `HUB_PushSubscriptions`, que no tiene la columna y sigue en uso por
   `mcp_server` (`/__push_subscribe__`).
2. **La privada VAPID va como base64url de los 32 bytes CRUDOS.** Con una clave en
   PEM o DER, `pywebpush` falla siempre y el error no dice por qué;
   `eccsa_db._normalizar_vapid_privada()` la convierte sola.
3. **`eccsa_db.get_connection()` es una conexión cacheada por hilo.** Abrirla con
   `with` la cierra de verdad: si un detector abre una conexión, la presta a
   alguien que abre la suya, al volver tiene un cursor muerto. Por eso los
   detectores usan **una sola conexión por ciclo** y la pasan a `encolar()`.
4. **El reparto se hace al encolar**, no al enviar (los permisos cambian).
5. **El marcador "ya avisado" avanza en la misma transacción que encola**, o el
   siguiente ciclo repite el aviso.
6. Fuera de lunes a viernes **09:00-18:30** (hora de la Ciudad de México, UTC-6
   fijo: desde 2022 no hay horario de verano) no sale nada; se acumula y al día
   siguiente se entrega **un resumen por usuario**.
7. **La cola no tiene interfaz ni endpoint.** El usuario pidió que Admon no tenga
   historial de avisos, y es lo que hace posible el resumen sin duplicar.

## Panel de control (`panel/`)

Es el **centro de configuración** del ecosistema (workers + notificaciones +
config de apps de HUB/admon/Field/futuras). Fases:

| Fase | Contenido | Estado |
|---|---|---|
| **A** | `panel/` + login HUB + módulos Estado y Logs (acciones y logs) | ✅ |
| **B** | pestaña **Configuración por worker**: `panel/spec.py` (catálogo), `panel/envconf.py` (overrides de entorno persistidos en `/data/worker_env.json` y reaplicados por el entrypoint), edición de `HUB_Config`, constantes solo lectura, bitácora sin valores secretos | ✅ |
| **C** | pestaña Notificaciones (Telegram `HUB_Telegram*` con **5 sub-pestañas** Conexión/Eventos/Destinatarios/Vinculados/Historial iguales a `views/telegram.py` del HUB, **WhatsApp/OpenWA `HUB_Whatsapp*` con 3 sub-pestañas** Conexión/Avisos/Historial, Push `HUB_PushConfig`, SMTP `HUB_EmailConfig`, IA `HUB_AiConfig`) con botón de prueba | ✅ |
| **D** | pestaña Apps: catálogo `HUB_ConfigCatalogo` (metadatos) + valores en `HUB_Config`, agrupados por app; permiso `AccesoAppConfig` | ✅ |
| **E** | subdominio `worker.ecc-sa.com.mx` vía Cloudflare (dashboard Zero Trust → Add public hostname → `http://10.188.141.31:8200`) | ✅ |

Reglas del panel:

- **Auth**: cookie `ecsa_token` + tabla `HUB_Sessions` (mismo mecanismo que el
  HUB; `HUB_Users.Password` está en texto plano y se compara igual). Permiso
  requerido: `AccesoConfiguracion`. CSRF de doble envío en **todo** POST.
  Nunca guardar passwords ni tokens en el repo: se leen de BD/env.
- **Sin dependencias**: solo stdlib + `pymssql`. HTML generado en Python,
  formularios POST + Post/Redirect/Get (sin JS obligatorio).
- **Fuente de verdad de la config**: reusar las tablas existentes
  (`HUB_Config`, `HUB_EmailConfig`, `HUB_AIConfig`, `HUB_PushConfig`,
  `HUB_Telegram*`); **no duplicar valores** en archivos del contenedor. La
  única tabla nueva del panel es `HUB_ConfigCatalogo` (migración `0036` del
  HUB): solo guarda **metadatos**, los valores siempre viven en `HUB_Config`.
- Lee 4 fuentes de estado: `supervisorctl status`, `/data/workers_enabled.txt`,
  `docker/conf.d.available/` y `/data/heartbeats/*.json`.
- `/api/status` debe seguir devolviendo el mismo JSON (contrato de monitoreo).
- UI: **lenguaje Apple/HIG** en `panel/apple.css` (claro y oscuro por
  `prefers-color-scheme`, acento `#0A84FF`). Contrato en `panel/DESIGN.md`.
- Config por worker: agregar/editar campos en **`panel/spec.py`** (origen
  `env` / `hub_config` / `const` / `info`). **NO** editar el código del worker
  para hacerlo configurable: el worker debe seguir siendo idéntico al HUB.
  - Los secretos **nunca** se pintan en el HTML ni se loguean (blanco = no cambiar).
  - `HUB_Config` se escribe con el mismo `MERGE` del HUB y `Valor` admite 500 chars.
  - Los overrides de entorno viven en `/data/worker_env.json` y el entrypoint los
    reaplica antes de arrancar supervisord (`python3 -m panel.envconf --apply`).
- Descripción de cada worker: párrafo en **`panel/workers.py` →
  `CATALOGO[nombre]["descripcion"]`** (se muestra plegado con «ℹ️ Qué hace» en
  la tabla y completo en su tarjeta de Configuración). Mantenerla sincronizada
  con el docstring del script.
- **Telegram del panel = `views/telegram.py` del HUB**: mismas 5 sub-pestañas
  (pestañas `st.tabs` allá, barra `?tg=` aquí) — Conexión, Eventos, Destinatarios
  (resumen con chips por evento + checklist), Vinculados e Historial.
  Si cambia la UX del HUB, reflejarla aquí.
- Notificaciones (Fase C): bloque propio en `panel/views/notifications.py` +
  rutas `POST /notificaciones/<bloque>`; sondas en `panel/probes.py`. Mismas
  tablas que el HUB, secretos nunca pintados, permiso por bloque.
- Apps (Fase D): `panel/views/apps.py` + `GET/POST /apps`, permiso
  `AccesoAppConfig`. Catálogo en `HUB_ConfigCatalogo` (app, título, tipo,
  unidad, orden, descripción) y **valores en `HUB_Config`** (nunca duplicados).
  - **Un formulario por bloque** (uno por app, uno de clasificar y uno de alta):
    los botones se distinguen por su `name` (`save_all`/`edit`/`del`/`add`/
    `clasificar`); no anidar `<form>` (HTML lo invalida).
  - Tipos: `text`/`secret`/`number`/`bool`/`readonly`. El secreto en blanco =
    no cambiar y su valor **jamás se pinta**; las claves sin clasificar tampoco
    muestran valor (pueden ser secretas).
  - `HUB_Config.Clave` es PK global → **una clave pertenece a UNA sola app**;
    para validar se reusa `panel/db._validar_item()` (`_APP_RE`, `_CLAVE_RE`).
  - Borrar una fila solo quita el catálogo: **`HUB_Config` conserva el valor**.
  - Bitácora solo con nombres de clave, nunca con valores.
  - La migración se aplica en el **repo HUB** (`migrations/0036_*.sql`); si
    falta, `/apps` muestra el aviso y el listado de solo lectura.
- Login con passkey: **verificación solamente** en `panel/webauthn.py` (las
  passkeys se crean en HUB/Field). Rutas `POST /passkey/begin|finish` en
  `panel/server.py` (JSON, con su propio CSRF, antes del gate genérico).
  - RP raíz **`ecc-sa.com.mx`**: sirve para `worker.ecc-sa.com.mx`; las
    passkeys con `RpId` `field.`/`hub.` se rechazan con mensaje explícito.
  - Challenge firmado con **HMAC-SHA256 (stdlib)**, TTL 5 min, sin `pyjwt`;
    `_verify_assertion()` envuelve `webauthn.verify_authentication_response`
    (única parte con crypto; los tests la sustituyen).
  - Origen permitido: `https://ecc-sa.com.mx` + subdominios y `localhost`
    (`http://127.0.0.1` para pruebas). Si el proxy tira el `Origin`, se
    reconstruye con `X-Forwarded-Proto` + `Host`.
  - El éxito es idéntico a `_post_login`: cookie `ecsa_token` + `panel_csrf`
    y bitácora; el botón del login solo aparece si hay `isSecureContext` +
    `PublicKeyCredential`.
- PWA (igual que Field y Admon): assets en `static/` (`manifest.webmanifest`,
  `sw.js`, `icons/*`) servidos en la raíz por `panel/server.py`
  (`/manifest.webmanifest`, `/sw.js`, `/offline`, `/icons/<whitelist>`).
  - Meta/registro en `panel/templates.py` → `PWA_HEAD` + `PWA_JS` (se inyectan
    en `page()`, `login_page()` y `offline_page()`); `forbidden_page` hereda de
    `page()`. Si se agrega una página nueva, usar `page()` (no HTML suelto).
  - `sw.js`: **SOLO GET** (nunca responder a POST con la petición de red: se
    pierde el body). Navegaciones = red primero + el `index.html` cacheado del
    SPA como respaldo offline; `/api/*`, `/healthz`, `/login`, `/logout` y
    `/passkey/*` network-only; estáticos caché primero. Al cambiar el SPA, subir
    el `CACHE` de `sw.js` para no servir el index de la versión anterior.
  - Los iconos se generan desde `workers/worker.png` con Pillow (fondo
    `#0F172A`); al cambiar el logo, regenerarlos y subir el `CACHE` de `sw.js`.
  - Instalable solo con HTTPS (`https://worker.ecc-sa.com.mx`).

## Corte final: el panel es un SPA

- La raíz (`/`, `/estado`, `/logs`, …) la sirve el build de `panel_ui/`:
  `npm ci && npm run build` → `panel_ui/dist`. El Dockerfile lo compila en la
  etapa `ui` (Node solo ahí) y copia `dist` a `/app/panel_ui/dist`.
- `panel/server.py` responde en la raíz `/healthz`, la API `/api/panel/*`
  (`panel/api.py`), PWA (`/sw.js`, `/manifest.webmanifest`, `/icons/*`) y
  `/static/*`; `/assets/*` sale de `dist/assets` con caché inmutable e
  `index.html` sin caché. Un GET sin extensión (o `Accept: text/html`) devuelve
  el index; sin build responde **503** con el comando para compilar.
- Las vistas SSR de Python siguen vivas, pero solo bajo **`/clasico/...`**
  (respaldo de emergencia). `/login` y `/logout` siguen en la raíz: el SPA usa
  `/api/panel/login|logout`, y `/logout` cierra la cookie y manda a `/login`.
- UI responsive (móvil): reglas en `panel/apple.css` con cortes en **768px**
  (barra inferior), **899px** (bandeja WhatsApp), **1023px** (rail compacto) y
  **430px** (teléfonos angostos). Al agregar vistas:
  - **Toda tabla** va dentro de `<div class="table-wrap tscroll">…</div>`
    (scroll horizontal en celular); columnas prescindibles con `hide-sm`.
  - No usar anchos fijos (`width:NNNpx`) ni `white-space:nowrap` fuera de
    `.actions-cell`; los botones nuevos reusan `.btn` (44 px táctiles).
  - Nada de `<style>` ni `style=""` en las vistas: las clases viven en
    `panel/apple.css`.
  - Si se agregan campos de formulario, respetar el bloque de `font-size:16px`
    (evita el zoom automático de iOS).
  - HTML vía `page()` (no suelto): hereda head PWA, viewport y el CSS móvil.
- Tests: `python -m unittest discover -s tests` (58 pruebas; dobles de BD y
  supervisorctl, no requieren SQL Server ni supervisord). Los casos puntuales
  se corren con `python tests/test_panel.py` (55) o `python tests/test_pdf_worker.py` (3).

## Credenciales (CRÍTICO)

- `secretos_local.py` **nunca se sube a Git** (está en `.gitignore` y
  `.dockerignore`); lo genera el entrypoint con `HUB_DB_*` / `HUB_SMTP_PASSWORD`.
- Pasar las credenciales como env vars en `docker run` (mismas que usa HUB).

## El shell (ECCSA-Shell)

El panel sigue siendo una de las **3 apps del ecosistema ECCSA-Shell** (Field,
Admon y este panel), pero desde el rediseño Apple **no usa el look del shell**:
su diseño vive en `panel/apple.css`. Del shell conserva la regla de ubicación,
la versión y la copia vendorizada para el chequeo diario.

| Archivo | Estado |
|---|---|
| `panel/shell.css` | **GENERADO** por `sync_shell.py`. No se edita a mano |
| `panel/lugar.py` | Copia canónica de la regla "IP privada = oficina" |
| `panel/banner.py.html`, `panel/actions.py.html`, `panel/changelog.py.html` | Referencias del markup del shell |
| `ECCSA_SHELL_VERSION`, `ECCSA_SHELL_SHA` | Los estampa `sync_shell.py` |
| `shell/` | Copia vendorizada del repo del shell, para el chequeo diario |
| `panel/apple.css` | **El diseño del panel**: tokens, layout y componentes (ver `panel/DESIGN.md`) |

`check.yml` falla el build si se edita `panel/shell.css` a mano (compara
`ECCSA_SHELL_SHA`). Para cambiar el diseño se edita `tokens.css` o
`src/body.css` en el repo del shell y se propaga.

**Ojo con propagar a mano**: `sync_shell.py`/`propagate.py` actualizan los
archivos de la app (`panel/shell.css`, `ECCSA_SHELL_*` y los artefactos del
banner), **pero no `shell/`**, que es un espejo del repo del shell. Si la
propagación se hace a mano hay que re-vendorizar `shell/` en el mismo commit
(copiar los archivos que cambien desde `hector1516/ECCSA-Shell`) y asegurarse
de que el cambio esté commiteado ALLÁ: `check_daily.py` (`test_60`) compara
`panel/shell.css` contra `shell/dist/shell.plain.css` y `ECCSA_SHELL_VERSION`
contra `shell/VERSION`. Así salió el rojo de `check.yml` del 2026-09-28: la
app corría un shell 1.10.1 que nunca existió en el repo del shell.

`panel/templates.py` **lee los CSS de disco** (`_read_css()`) justamente para
que actualizar el shell no requiera tocar Python.

**El panel sí tiene sus propias piezas del shell**, porque no hay build:

- `shell_banner()` pinta el mismo markup que `banner/SyncHeader.svelte`, con los
  5 estados. Es un `<div>`, no un `<button>`: el banner es de solo lectura acá
  (no hay cola offline que empujar).
- `shell_actions()` solo expone 🚪 Salir y 📋 Novedades: Configuración y
  Notificaciones ya son pestañas de la tab bar, y un botón se pinta solo si su
  manejador existe.
- `changelog_modal()` + el script chico: el popup "salta la primera vez de cada
  versión" con la misma clave de localStorage que las apps Svelte
  (`eccsa:changelog:workersadmon`).
- La **versión sale de `panel/config.py: APP_VERSION`**, no de un literal.
- `.wrap` lleva `shell-below-banner`: sin ese padding el header queda tapado
  por el banner fijo.

**Ojo con la IP**: para el lugar se usa `lugar_de_handler()` de `panel/lugar.py`,
**nunca** `auth.client_ip()`. Esta última mira `X-Real-IP` primero, que el nginx
del ServerVM sobreescribe con el `$remote_addr` del proxy inmediato (la IP del
puente de Docker, privada) → el banner decía "Oficina" para todo el mundo. La
precedencia correcta es `X-Forwarded-For` (primera entrada) → `X-Real-IP` →
socket.

## Convenciones

- **Zona horaria**: usar SIEMPRE `now_mx()` de `tz_mx.py`. Nunca `datetime.now()` sin zona, `utcnow() - N`, ni depender de `TZ`. Ver `ESTANDARIZACION-TZ.md`.
- Español en UI y comentarios; comentarios explicativos en el código.
- **Sin emojis en la interfaz**: se usan iconos (`panel/icons.py` o `lucide-svelte`).
- Estructura de un worker: docstring → imports → constantes con env var →
  `main()` con loop → `if __name__ == "__main__": main()`.
- Sin placeholders `?` en SQL (pymssql/DB-Lib no los soporta) → interpolar `%s`.


## Módulos del panel (shell ECCSA)

El panel se organiza en **módulos**, uno por sección, declarados en
`panel/config.py:TABS`. Cada uno tiene `id`, `label` (sin emoji: el icono lo
pone la navegación con `icono()`), `href`, `modulo` (el título de la página) y
`desc`.

| id | Módulo | Ruta | Permiso |
|---|---|---|---|
| `estado` | Estado | `/` (y `/estado`) | — |
| `logs` | Logs | `/logs` | — |
| `config` | Configuración | `/configuracion` | — |
| `notificaciones` | Notificaciones | `/notificaciones` | AccesoTelegram / AccesoConfigurarCorreo / AccesoConfigAI |
| `apps` | Apps | `/apps` | AccesoAppConfig |
| `avisos` | Avisos | `/avisos` | AccesoAppConfig |

- **La raíz `/` ES el Estado**: al abrir el panel se ve el tablero, no una
  grilla de módulos (se retiró; `/estado` se conserva por los enlaces y los
  marcadores viejos). `config.MODULO_RAIZ` marca ese módulo como inicio, así
  que no muestra «Volver al panel».
- El `id` es lo que las vistas pasan a `templates.page(id, ...)` para marcar la
  pestaña activa. **Renombrar un `id` obliga a actualizar las llamadas.**
- La barra inferior (`templates._nav`) tiene **cuatro destinos + «Más»** (cinco
  huecos: Estado, Logs, WhatsApp, Notificaciones y Más). Avisos, Configuración,
  Apps, Asistencia, Correo y Triaje viven en la hoja «Más». Un módulo sin
  permiso o deshabilitado sale como `.nav-item is-off`.
- `views/workers.py` implementa dos módulos: `logs_index()` (el índice de Logs)
  y `logs_page()` (el log crudo de un worker, en `/workers/<nombre>/logs`).

### El panel tiene su propio sistema visual (`panel/apple.css`)

El panel **ya no carga** `shell.css` ni el viejo `panel.css`: todo el diseño
vive en `panel/apple.css`, con el contrato en `panel/DESIGN.md`. Las clases
del shell que todavía usan las vistas (`.card`, `.btn`, `.badge`, `.input`,
`.wcard`, `.cfg-*`…) están **traducidas** en esa hoja; no se copian del shell.
Si una clase del shell aparece duplicada en otro archivo, es una regresión.

`panel/shell.css` se conserva solo como copia vendorizada que valida
`check_daily.py`; el navegador no la recibe.


## Relación con HUB (migración gradual)

- El código de workers y la capa de datos es un **snapshot** de HUB para que el
  contenedor sea autosuficiente (HUB se retirará). Si cambia una función en HUB
  que un worker usa, copiar el cambio aquí (o refactorar para desacoplar).
- **Workers de Field (migrados 2026-09-26)**: `api/` es un snapshot de
  `field/api`; salieron de `field/docker/supervisord.conf` (el repo Field quedó
  con solo `nginx` + `api`, commit `017519d`). Reglas:
  - **`legends_audit` = 1 sola instancia en TODO el entorno** (duplica
    `ScoreLog`); verificar que `field` no lo corre antes de habilitarlo aquí.
  - Los 4 conf fijan `environment=TZ="UTC"` (Field corre con TZ=UTC; no mover
    comportamientos de `datetime.now()` — `cron_avisos` es inmune porque usa
    `utcnow()-6`).
  - Env necesaria: solo `HUB_DB_*` (ya presentes); SMB de `file_indexer` y
    credenciales de push están hardcodeadas/persistidas en `HUB_Config`.
  - Deps nuevas en `requirements.txt`: `fastapi==0.115.0` (lo importa
    `routers/push.py` vía `avisos`) y `pysmb` (file_indexer).
- **Divergencia intencional**: `eccsa_db.get_remisiones_by_range()` (nueva) y el
  5º módulo de `cron_sync_pdf_storage.py` (Remisiones) existen **solo aquí**;
  HUB solo hace 4 módulos. Si HUB vuelve a necesitar el worker, copiar estos
  bloques de vuelta (el resto de los archivos siguen idénticos byte a byte).
- Flujo por worker: **apagar en `hub_python` → verificar → encender aquí →
  verificar**. Nunca los dos a la vez (mensajes/QR duplicados).
- `mcp_server` vive aquí desde 2026-09-26 (puerto 8000 del host: passkeys
  `/__webauthn/*`, push `/__push_subscribe__`, MCP `/message`). El `-p 8000:8000`
  se quitó de `hub_python` (contenedor y `deploy.yml`); `deploy/run_container.ps1`
  lo publica aquí con `-p 8000:8000`.

## Pendientes

- Migración `0036_config_catalogo.sql` del HUB: **ya aplicada** a
  `ECCSA_Admon_Pruebas` y a producción `ECCSA_Admon` (39 claves sembradas y
  registrada en `schema_migrations`), **commiteada** en el repo HUB
  (`00feeca`) y ya desplegada en `hub_python`. Quedan 6 migraciones del HUB
  sin aplicar en producción (0020, 0021, 0031, 0033, 0034, 0035): aplicarlas
  aparte con el runner normal, nunca de golpe.
  - El runner `Admon-Runner` se cayó (servicio `Stopped`) y dejó el deploy en
    cola infinita; se arrancó con `net start actions.runner.hector1516-Admon.Admon-Runner`.
    Si vuelve a pasar: revisar ese servicio Windows en ServerVM.
- ~~CI~~ — **hecho**: `.github/workflows/build-image.yml` construye en
  `ubuntu-latest` y publica en `ghcr.io/hector1516/workersadmon`; el servidor no
  compila ni toca el contenedor, y Arcane aplica el `Update` (estándar de las 6
  apps desde el 2026-10-23).
- ~~Activar el primer worker~~ — los **10** están activos desde 2026-09-26.
- Heartbeats: `telegram_worker` ya llama `worker_heartbeat.heartbeat()` cada
  ciclo; los demás usan su propio mecanismo o todavía no laten.
- Smoke de imports por worker (los 15). La **migración 1-a-1 ya terminó**
  (2026-09-26): los 15 programas (10 de HUB/mcp + 4 de Field + 1 de correo)
  corren aquí, `hub_python` quedó solo con `streamlit`, `field` con `nginx` +
  `api`, los `.conf` de workers se eliminaron de `docker/prod/conf.d/` del repo
  HUB y `-p 8000:8000` se quitó de su `deploy.yml`.

---

<!-- SKILLS-CATALOG:START -->
## Skills disponibles

> **Catálogo completo:** `C:\Users\ECCSAia\.config\opencode\SKILLS.md` (global).
> **Regla:** antes de empezar una tarea, si hay un skill que aplique, cárgalo con la herramienta `skill` y síguelo. Los skills son parte del flujo, no adornos.

### RTK — ahorro de tokens (uso obligatorio)

`rtk` está instalado y el plugin de OpenCode reescribe comandos de shell para comprimir su salida. **Úsalo siempre** que aplique:

- Deja que el plugin lo haga, o prefija `rtk`: `rtk git status`, `rtk cargo test`, `rtk npm test`, `rtk ls`, `rtk grep ...`.
- Mide el ahorro con `rtk gain`; para ver la salida completa, `rtk bypass <comando>`.
- Si el comando no está soportado (PowerShell nativo, scripts Python), sigue normal.

### Caveman — modo por defecto (uso obligatorio)

Caveman está activo por defecto en OpenCode (plugin nativo + bloque global). Responde corto, sin fluff; conserva código, comandos, rutas, números y errores. Cambia con `/ultracave` (máxima compresión) o `/megacave` (chino clásico); desactiva con `stop caveman` o `normal mode` solo si el usuario lo pide. Herramientas MCP: `caveman_compress`, `caveman_stats`, `caveman_toon_encode/decode`.

<details>
<summary><strong>Catálogo completo: 92 skills</strong></summary>

### Proceso, calidad y colaboración

| Skill | Para qué sirve |
|---|---|
| `brainstorming` | Explora el problema, requisitos y alternativas antes de crear; convierte una idea vaga en un diseño acordado. |
| `writing-plans` | Convierte una spec en un plan paso a paso con archivos, interfaces, verificación y commits. |
| `executing-plans` | Ejecuta un plan en la sesión actual, tarea por tarea, con checkpoints y verificación. |
| `subagent-driven-development` | Reparte tareas independientes a subagentes y revisa su trabajo antes de integrarlo. |
| `dispatching-parallel-agents` | Lanza varios agentes en paralelo para tareas sin dependencias ni estado compartido. |
| `systematic-debugging` | Diagnostica bugs con hipótesis y evidencia antes de proponer o tocar código. |
| `test-driven-development` | Escribe primero el test que falla y luego la implementación mínima. |
| `verification-before-completion` | Verifica con comandos reales antes de declarar que algo está listo o arreglado. |
| `requesting-code-review` | Prepara el trabajo para revisión con contexto, criterios y evidencia. |
| `receiving-code-review` | Procesa feedback de revisión con rigor, sin aceptar sugerencias a ciegas. |
| `finishing-a-development-branch` | Decide merge, PR, limpieza y cierre de una rama de desarrollo. |
| `using-git-worktrees` | Aísla el trabajo en worktrees de git para no mezclar cambios. |
| `writing-skills` | Crea o edita skills con estructura, disparadores y verificación. |
| `using-superpowers` | Regla base: invocar los skills relevantes antes de responder o actuar. |
| `diagnosing-superpowers` | Investiga por qué una sesión de Superpowers falló o se atascó. |

### Diseño, UI y visual

| Skill | Para qué sirve |
|---|---|
| `apple-design` | Audita UI/UX con las HIG de Apple y criterio de craft para Tauri, Electron, iOS o Android. |
| `frontend-design` | Da dirección visual distintiva a una UI nueva o a un rediseño, sin caer en plantillas. |
| `impeccable` | Diseña, rediseña, audita o pule interfaces: jerarquía, tipo, color, motion y accesibilidad. |
| `unslop` | Quita el look genérico de IA y convierte una pantalla en una interfaz con carácter. |
| `logo-design` | Diseña logos y marcas: brief, conceptos, SVG, pruebas y variantes de entrega. |
| `anatomy` | Crea figuras isométricas SVG interactivas que explican un sistema o componente. |
| `fun-isometric` | Genera stickers isométricos animados con presets de motion estilo Lottie. |
| `pixelfx` | Crea efectos pixel art y sprite sheets con 244 efectos listos y un loop de refinamiento. |
| `react-bits` | Añade componentes React animados de React Bits a un proyecto. |

### Video, media y sonido

| Skill | Para qué sirve |
|---|---|
| `hyperframes` | Produce o edita videos con HTML: launch films, explainers, charts, captions y overlays. |
| `hyperframes-cli` | CLI de HyperFrames: scaffold, preview, render, share e historial de proyecto. |
| `hyperframes-registry` | Unos 450 bloques y componentes HyperFrames listos para usar como fuente editable. |
| `media-use` | Consigue o genera música, SFX, imágenes, voz, video y transcripts para HyperFrames. |
| `reverse-any-video` | Reconstruye un video existente como proyecto HyperFrames editable, frame a frame. |
| `style-sampling` | Haz un episodio nuevo en un estilo de video probado (collage, finance, science, 3D). |
| `youtube` | Extrae transcript, metadata y comentarios de YouTube y los guarda en el vault. |
| `podcast` | Extrae metadata, transcript y resumen de un podcast y los guarda en el vault. |

### Investigación y conocimiento

| Skill | Para qué sirve |
|---|---|
| `research` | Investiga en web con citas: Perplexity si hay key, o fuentes gratuitas si no. |
| `research-deep` | Investigación profunda vault-first: detecta gaps, sintetiza y propaga al vault. |
| `notebooklm` | Investigación grounded con Gemini File Search, sin navegador. |
| `codebase-map` | Mapea un repo: arquitectura, flujos, archivos clave y preguntas abiertas. |
| `x-pulse` | Escanea X para ver tendencias, voces y hooks sobre un tema. |
| `x-read` | Lee a fondo un post o hilo de X: claims, sentimiento y voces a seguir. |
| `idea-discovery` | Propone 3-5 direcciones siguientes leyendo ideas y notas huérfanas del vault. |
| `vault-deep-synthesis` | Cruza todo lo que el vault sabe de un tema: acuerdos, contradicciones y gaps. |

### Obsidian / segundo cerebro

| Skill | Para qué sirve |
|---|---|
| `obsidian-architect` | Documenta un codebase en notas de arquitectura dentro del vault. |
| `obsidian-board` | Muestra o actualiza un tablero kanban y marca vencidos. |
| `obsidian-board-hygiene` | Triaje masivo del tablero: archiva, reprograma o marca hecho. |
| `obsidian-brainstorm` | Brainstorm socrático multi-turno que termina en una nota de diseño. |
| `obsidian-capture` | Captura rápida de ideas al vault y a la nota diaria. |
| `obsidian-catchup` | Procesa capturas del bot de Telegram: voz, texto, imágenes, PDFs y links. |
| `obsidian-challenge` | Red-team de una idea contra el historial del vault. |
| `obsidian-checkin` | Revisa notas viejas de personas y proyectos y actualiza lo que ya no aplica. |
| `obsidian-connect` | Conecta dos dominios no relacionados usando el grafo del vault. |
| `obsidian-core` | Motor compartido de los skills Obsidian; solo soporte, no se invoca. |
| `obsidian-daily` | Crea o actualiza la nota diaria con calendario, tareas y contexto. |
| `obsidian-decide` | Registra decisiones: ligero en la nota del proyecto o ADR formal. |
| `obsidian-distill` | Condensa una nota o fuente en claims con procedencia. |
| `obsidian-emerge` | Detecta patrones y temas no nombrados en notas recientes. |
| `obsidian-export` | Exporta el vault a JSON, índice markdown o bundle OKF. |
| `obsidian-find` | Busca en el vault y devuelve resultados con contexto. |
| `obsidian-graduate` | Promueve una idea a spec de proyecto con tareas y tablero. |
| `obsidian-health` | Chequeo de salud del vault: contradicciones, gaps y notas viejas. |
| `obsidian-ingest` | Ingesta una fuente o carpeta por lotes, actualizando entidades y conceptos. |
| `obsidian-init` | Escanea el vault y genera `_CLAUDE.md`, `index.md` y `log.md`. |
| `obsidian-learn` | Revisa y poda aprendizajes del vault; muestra patrones activos. |
| `obsidian-log` | Registra una sesión de trabajo o dev en el vault. |
| `obsidian-merge` | Fusiona notas casi duplicadas y redirige la retirada. |
| `obsidian-panel` | Convoca un panel de perspectivas independientes sobre una decisión. |
| `obsidian-person` | Crea o actualiza una nota de persona desde la conversación. |
| `obsidian-project` | Crea o actualiza una nota de proyecto y la añade al tablero. |
| `obsidian-projects` | Estado de proyectos desde git y docs locales, sin config. |
| `obsidian-recap` | Resume hoy, semana o mes desde el vault. |
| `obsidian-reconcile` | Encuentra y resuelve contradicciones en el vault. |
| `obsidian-recurring` | Sigue obligaciones recurrentes con cadencia y próxima fecha. |
| `obsidian-reindex` | Reconstruye el índice semántico del vault y reporta cobertura. |
| `obsidian-retrieval-eval` | Mide recall@k y MRR de la búsqueda del vault. |
| `obsidian-review` | Genera una revisión semanal o mensual desde el historial. |
| `obsidian-save` | Guarda en el vault lo que valga la pena de la conversación. |
| `obsidian-synthesize` | Síntesis automática: detecta patrones y escribe páginas nuevas. |
| `obsidian-task` | Añade una tarea al tablero con prioridad y fecha inferidas. |
| `obsidian-visualize` | Genera un canvas visual del vault y sus conexiones. |
| `obsidian-world` | Carga identidad, valores, prioridades y estado actual en un solo paso. |
| `create-command` | Crea un comando de obsidian-second-brain mediante entrevista. |
| `crew` | Comparte un logbook de carpeta entre Claude Code, Codex, Cursor y Grok. |

### Caveman / ahorro de tokens (default)

| Skill | Para qué sirve |
|---|---|
| `caveman` | Voz telegráfica por defecto: respuesta corta, sin fluff, hechos técnicos intactos. |
| `ultracave` | Compresión máxima: fragmentos, una palabra si basta, cada hecho una vez. |
| `megacave` | Variante en chino clásico (文言文), términos técnicos verbatim. |
| `caveman-commit` | Mensaje Conventional Commit comprimido a intención. |
| `caveman-review` | Review comprimido: una línea por hallazgo con ubicación, problema y fix. |
| `caveman-compress` | Comprime archivos de memoria (CLAUDE.md, todos) y deja backup. |
| `caveman-help` | Tarjeta de referencia de comandos y modos de Caveman. |
| `caveman-stats` | Uso de tokens de la sesión y reporte nativo del host. |
| `cavecrew` | Delega a subagentes investigator/builder/reviewer con salida comprimida. |

### Plataformas y utilidades

| Skill | Para qué sirve |
|---|---|
| `opencode` | Todo sobre OpenCode: config, agentes, skills, plugins, SDK y troubleshooting. |
| `expo` | Crea y opera apps Expo/React Native por proyecto, sin Expo global. |
| `report` | Reporta un bug de OpenCode con diagnóstico y GitHub CLI. |

</details>
<!-- SKILLS-CATALOG:END -->

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- When graphify-out/graph.json exists, use the graph before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. For a precise structural lookup, run a terse `file:line` command — `graphify def NAME`, `graphify callers NAME` / `graphify callees NAME` (add `--depth 3` for callers of callers), `graphify chain FROM TO`, `graphify importers FILE`, `graphify tests NAME`, or `graphify outline FILE`; `callers` already cross-checks with rg, so do not grep again to confirm. Use `graphify query "<question>"` for a broad question about how a feature spans files. Read raw files only for the lines these commands point to. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.
