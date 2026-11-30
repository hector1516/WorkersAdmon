"""
panel/workers.py — Estado, control y logs de los workers del contenedor
========================================================================
Responsabilidades:
  * build_status()  → estado consolidado (supervisord + lista persistente +
                      heartbeats) que alimenta la tabla y el JSON /api/status
  * enable/disable/restart → mismas acciones que los scripts CLI
                      (docker/bin/enable_worker, disable_worker)
  * tail_log()      → últimas N líneas de /var/log/supervisor/<prog>.log

Reglas de seguridad:
  * Solo se aceptan nombres que existan como archivo en conf.d.available
    (además del patrón alfanumérico) → no se puede inyectar rutas.
  * `status_web` (este panel) es inmutable: no se puede deshabilitar ni
    reiniciar desde la propia interfaz (rompería la petición en curso).

Estados que pinta la tabla:
  * `NO_HABILITADO` → existe conf en conf.d.available pero el worker NO está
    en /data/workers_enabled.txt. Es el estado normal de un worker que se
    dejó en standby a propósito: no es un error, no está caído y no le falta
    ningún latido. Para encenderlo, `enable` (o `enable_worker`).
  * `UNKNOWN` → está en workers_enabled.txt pero supervisor no lo reporta:
    eso sí es sospechoso (conf ausente o supervisor sin recargar).
"""
import datetime
import json
import os
import re
import subprocess

from . import config

_NAME_RE = re.compile(r"^[a-z0-9_]{2,40}$")

# Metadatos visibles en la tabla.
#   desc        → una línea (se muestra siempre en la columna "Programa")
#   descripcion → párrafo "qué hace" (se pliega con <details> en la tabla y
#                 se muestra completo en la tarjeta del módulo Configuración)
# Fuente de cada texto: el docstring/comentario de cada worker en este repo.
CATALOGO = {
    "status_web": {
        "desc": "Este panel de control",
        "cadencia": "siempre activo",
        "app": "workersadmon",
        "descripcion": (
            "Punto de entrada del panel: servidor HTTP con el módulo estándar "
            "de Python en el 8080 interno (8200 en el host). Sirve el login con "
            "cuenta del HUB, la tabla de estado, los logs y la configuración. "
            "Solo toca SQL Server para el login, la sesión, la bitácora y "
            "HUB_Config."),
    },
    "tipo_cambio_worker": {
        "desc": "Tipo de cambio USD/MXN (Banxico + fallback)",
        "cadencia": "diario 6:00 AM",
        "app": "HUB",
        "descripcion": (
            "Cada mañana consulta el dólar FIX de Banxico (serie SF51158, con "
            "token) y, si falla, la API gratuita open.er-api.com. Guarda el "
            "resultado en HUB_Config.tipo_cambio_usd, que leen Cotizaciones, "
            "Órdenes de Compra y el Dashboard del HUB."),
    },
    "bing_worker": {
        "desc": "Fondos de pantalla de Bing",
        "cadencia": "cada 6 h",
        "app": "HUB",
        "descripcion": (
            "Descarga los wallpapers de Bing y rota los últimos N en la tabla "
            "HUB_BingWallpapers (por defecto 5). La app solo llama a "
            "bing_wallpaper.get_active_background(), que lee la BD: el "
            "descargado ocurre únicamente aquí."),
    },
    "oxxogas_contactos_worker": {
        "desc": "Contactos OxxoGas (playwright)",
        "cadencia": "cada 6 h",
        "app": "HUB",
        "descripcion": (
            "Entra con Playwright a Go Vale y refresca el caché de "
            "empresas/contactos de OxxoGas que usa el HUB como catálogo al "
            "registrar vales. Requiere la imagen con Playwright instalado y "
            "las credenciales govale_user / govale_password."),
    },
    "network_scanner_worker": {
        "desc": "Escaneo de red / inventario de IPs",
        "cadencia": "cada 3 min",
        "app": "HUB",
        "descripcion": (
            "Procesa los ARP scan de la subred (los escribe "
            "network_scanner_host fuera del contenedor), detecta entradas y "
            "salidas exigiendo N escaneos consecutivos, filtra MACs "
            "multicast, marca las IPs ZeroTier, limpia escaneos de más de 7 "
            "días y dispara alertas de presencia por Telegram. Alimenta el "
            "módulo Detección de red del HUB."),
    },
    "telegram_worker": {
        "desc": "Alertas por Telegram (cola outbox)",
        "cadencia": "cada 10 s",
        "app": "HUB",
        "descripcion": (
            "Consume la cola HUB_TelegramQueue: reclama un mensaje por ciclo "
            "(texto con sendMessage o adjunto con sendDocument), espera entre "
            "envíos para no soltar ráfagas, marca ENVIADO o FALLADO con máximo "
            "3 reintentos, respeta el 429 de Telegram sin gastar intento, "
            "recupera las filas que quedaron ENVIANDO si el proceso murió y "
            "late cada ciclo. Un watchdog reinicia el worker si un ciclo se "
            "queda colgado; supervisor lo levanta si se cae. Atiende los "
            "/start entrantes cuando la cola está vacía. Es quien materializa "
            "las alertas de telegram_alerts.py."),
    },
    "pdf_storage_worker": {
        "desc": "Respaldo de PDFs de reportes a SMB",
        "cadencia": "diario 3:00 AM",
        "app": "HUB",
        "descripcion": (
            "Cada madrugada regenera los PDFs del día anterior de los cinco "
            "módulos (Cotizaciones Materiales, CSP, Reportes, Órdenes de "
            "Compra y Remisiones) y los sube al Fileserver con smbclient en "
            "carpetas por año/mes. Deja la fecha de la última corrida en "
            "HUB_Config.pdf_worker_last_run."),
    },
    "oxxogas_worker": {
        "desc": "Vales OxxoGas vía correo IMAP",
        "cadencia": "cada 1 h",
        "app": "HUB",
        "descripcion": (
            "Revisa la bandeja IMAP de cada usuario con AccesoValesOxxoGas y "
            "sincroniza los correos de vales de OxxoGas al HUB (búsqueda "
            "SINCE optimizada + cabecera Message-ID para saltar los ya "
            "guardados). La última sincronización queda en "
            "HUB_GmailTokens.LastSyncTime."),
    },
    "vales_worker": {
        "desc": "Vales autogenerados (playwright)",
        "cadencia": "cada 5 min",
        "app": "HUB",
        "descripcion": (
            "Busca vales en estatus APROBADO que todavía no tienen "
            "CodigoQR —p. ej. los aprobados desde Field— y los genera en Go "
            "Vale con Playwright (crear_vale), guardando el QR en la BD. "
            "Usa las mismas credenciales que govale_vouchers_worker."),
    },
    "govale_vouchers_worker": {
        "desc": "Vouchers GoVale (playwright)",
        "cadencia": "cada 5 min",
        "app": "HUB",
        "descripcion": (
            "Hace login en el portal de Go Vale, extrae de forma incremental "
            "los vales nuevos desde la última sincronización, genera su imagen "
            "QR con la librería qrcode y los vincula con las solicitudes "
            "pendientes del HUB."),
    },
    "mcp_server": {
        "desc": "Servidor MCP (passkeys, push, /message) — puerto 8000",
        "cadencia": "siempre activo",
        "app": "HUB / Field",
        "descripcion": (
            "Servidor HTTP del protocolo MCP en el puerto 8000 del host: "
            "expone run_command, write_file y read_file, resuelve el reto de "
            "passkeys (JWT) y el envío de notificaciones push VAPID. Lo "
            "consumen Field y las integraciones; de aquí sale la ayuda remota "
            "de opencode (http://ServerVM:8000/message)."),
    },
    "avisos_push": {
        "desc": "Avisos push de las apps",
        "cadencia": "cada 5 min",
        "app": "HUB",
        "descripcion": (
            "Detecta cuatro eventos y avisa por push PWA solo a quien tiene "
            "el permiso del módulo: kilometraje sin registrar (uno por "
            "vehículo y semana), ticket OxxoGas capturado en Field, "
            "cotización firmada y cotización facturada. El reporte firmado no "
            "pasa por aquí: Field lo manda directo al creador y a los "
            "técnicos involucrados. Fuera de lunes a viernes 09:00-18:30 "
            "(hora México) nada sale: se acumula y al siguiente día laboral se "
            "entrega UN resumen por usuario. El reparto se hace al detectar el "
            "evento, no al enviar. Lógica en notif_dispatch.py."),
    },
    # ── Worker nuevo: reportes firmados al grupo de WhatsApp ──────────────────
    "wa_firmados": {
        "desc": "Reportes firmados al grupo «Servicios» de WhatsApp",
        "cadencia": "cada 2 min",
        "app": "WhatsApp",
        "descripcion": (
            "Cada ciclo busca en ReportesServicio los firmados cuyo Id sea mayor "
            "al cursor HUB_Config.wa_firmados_ultimo_id (máximo 5 por vuelta) y "
            "manda al grupo whatsapp_grupo_servicios el resumen y el PDF del "
            "reporte, en un solo mensaje y firmado por The Penguin. El PDF y el "
            "texto salen de la misma ruta que el aviso real "
            "(openwa_alerts._datos_reporte_para_reenvio), así que no hay dos "
            "versiones del documento. Destino único: ese grupo; si la clave no "
            "trae un @g.us válido no manda nada. El cursor solo avanza con el "
            "envío bueno, y un fallo deja el reporte para el siguiente ciclo sin "
            "saltarse el orden. En el primer arranque siembra el cursor en el "
            "último firmado para no vaciar todo el historial al grupo."),
    },
    # ── Purga diaria de la bandeja de WhatsApp (OpenWA) ───────────────────────
    "wa_limpieza": {
        "desc": "Purga diaria de la bandeja de WhatsApp",
        "cadencia": "cada 30 min · purga 03:00-03:30",
        "app": "WhatsApp",
        "descripcion": (
            "Borra los mensajes de HUB_WhatsappEntrante y las conversaciones "
            "en estado CERRADA con más de wa_purga_dias días (default 90). "
            "Nunca toca conversaciones en BOT o HUMANO, ni OpenWA, ni ninguna "
            "otra tabla. Borra en lotes de 500 (DELETE TOP en bucle) para no "
            "bloquear la bandeja del panel. Se apaga con wa_purga_activa=0 y "
            "fuera de 03:00-03:30 hora México no hace nada."),
    },
    # ── Índice local para la búsqueda de archivos del bot ─────────────────────
    "wa_indice_busqueda": {
        "desc": "Índice local de archivos para el bot",
        "cadencia": "al arrancar · cada 24 h",
        "app": "WhatsApp",
        "descripcion": (
            "Reconstruye /data/busqueda_archivos.db desde HUB_FileIndex para "
            "que el bot busque archivos sin tocar SQL Server, que se cuelga "
            "con 562 mil filas y sin RAM. Lee por lotes de 2000 paginando por "
            "Id (nunca OFFSET ni ORDER BY de fecha) y escribe en un archivo "
            "temporal con os.replace al final: si un lote falla, el índice "
            "bueno anterior se conserva. Con FTS5 busca por prefijo; si SQLite "
            "no lo trae, queda un índice normal y búsqueda LIKE."),
    },
    # ── Recordatorios proactivos del bot de WhatsApp (fase C) ─────────────────
    "wa_recordatorios": {
        "desc": "Recordatorios de WhatsApp (km, vales y resumen del lunes)",
        "cadencia": "cada 15 min · ventana L-V 09:00-18:30",
        "app": "WhatsApp",
        "descripcion": (
            "El otro sentido del bot: avisa lo que FALTA sin que se lo "
            "pregunten. (1) Un auto asignado lleva wa_rec_km_dias días sin "
            "lectura de odómetro: se le pide al conductor, máximo una vez cada "
            "3 días por auto. (2) Un vale GENERADO lleva más de "
            "wa_rec_vale_horas horas sin comprobante en HUB_OxxoGasTickets: se "
            "le recuerda al solicitante en un solo mensaje con todos sus vales "
            "pendientes, una vez al día y máximo wa_rec_vale_max veces por "
            "persona; un vale con más de govale_recordatorio_dias_max días "
            "(15 por omisión) ya no se recuerda, igual que en "
            "cron_vales_recordatorios. (3) El lunes 09:00-09:30 manda un "
            "resumen con vales pendientes, kilómetros del mes y reportes de la "
            "semana pasada; sin datos no manda nada. Solo a quien tiene "
            "WhatsApp en HUB_UsuariosWhatsapp, fuera de la ventana L-V "
            "09:00-18:30 no sale nada y nunca más de wa_rec_max_dia mensajes "
            "por usuario al día. El dedupe vive en HUB_WaRecordatorios "
            "(también los fallos, Ok=0)."),
    },
    # ── Resumen diario por WhatsApp ──────────────────────────────────────────
    "wa_resumen_diario": {
        "desc": "Resumen diario por WhatsApp (vales, reportes y kilómetros)",
        "cadencia": "cada 5 min · envía desde wa_resumen_hora (18:30)",
        "app": "WhatsApp",
        "descripcion": (
            "A la hora de wa_resumen_hora (18:30 por omisión) manda UN mensaje "
            "corto con el día: vales solicitados, generados y pendientes de "
            "comprobante, tickets OxxoGas sin vale, reportes de servicio sin "
            "firmar, kilómetros de la semana sin registrar y llegadas tarde de "
            "hoy. Solo a los teléfonos de wa_resumen_telefonos (separados por "
            "comas); sin teléfonos no manda nada y lo deja en el log. Una vez "
            "al día: la fecha del último envío vive en HUB_Config "
            "wa_resumen_ultimo, así que un reinicio no lo repite. Respeta el "
            "interruptor del canal WhatsApp y wa_resumen_activo=0. Sin emojis; "
            "incluye enlaces a Field (vales, reportes, kilómetros)."),
    },
    # ── Cumpleaños, aniversarios y cotizaciones listas para facturar ─────────
    "wa_eventos_diarios": {
        "desc": "Cumpleaños, aniversarios y cotizaciones por facturar",
        "cadencia": "cada 5 min · envía a las 09:00 (hora México)",
        "app": "WhatsApp",
        "descripcion": (
            "A las 9:00 manda dos tipos de aviso, una sola vez al día. "
            "Cumpleaños y aniversarios: mensaje personal al festejado y aviso "
            "a los demás colaboradores con WhatsApp. Cotizaciones de "
            "materiales en estado listo para facturar (Color=1): resumen "
            "diario al autor de cada cotización y copia a los ids de "
            "wa_cotiza_copia (Rosy y Priscila por omisión), con folio, cliente, "
            "fecha, días transcurridos, descripción y enlace a Admon. "
            "Se apaga con wa_eventos_activo=0."),
    },
    # ── Avisos de reglas de correo por WhatsApp ─────────────────────────────
    "wa_correo_notificador": {
        "desc": "Avisos de reglas de correo por WhatsApp",
        "cadencia": "cada 60 s",
        "app": "Mailbox",
        "descripcion": (
            "Drena la cola HUB_MailboxAvisosWa. Manda por WhatsApp el correo "
            "que coincide con una regla NOTIFICAR_WA: remitente, asunto, fecha, "
            "texto o resumen y enlace a Mailbox. Si el texto visible pasa de "
            "1200 caracteres lo resume con IA y lo dice explícitamente; si no, "
            "manda el texto tal cual. Adjunta hasta 3 PDF de 10 MB (20 MB en "
            "total), leídos de IMAP sin guardarse en disco."),
    },
    # ── Crónica semanal con IA del grupo ECCSita ────────────────────────────
    "wa_grupo_semana": {
        "desc": "Crónica semanal con IA del grupo ECCSita",
        "cadencia": "cada 1 h · lunes 09:00-09:30 (hora México)",
        "app": "WhatsApp",
        "descripcion": (
            "Cierra la memoria del grupo: el día y la hora configurados "
            "(wa_grupo_semana_dia / _hora, por omisión lunes 09:00) toma la "
            "semana ISO anterior, la resume con IA y guarda Resumen, Temas, "
            "Personajes y Momentos en HUB_GrupoSemanas con GeneradoPor='IA'. "
            "Nunca pisa una semana RESUMIDA o REVISADA. Si la IA falla o está "
            "apagada (wa_grupo_ia), la semana se queda CAPTURADA y se "
            "reintenta en la siguiente ventana; no se guarda una crónica "
            "básica en su lugar. Las citas las valida contra los mensajes "
            "(no se inventan) y filtra salud, dinero personal, familia e "
            "insultos graves."),
    },
    # ── Avisos de asistencia por WhatsApp (solo al propio empleado) ───────────
    "wa_asistencia": {
        "desc": "Avisos de asistencia (entrada, ausencia, salida, resumen)",
        "cadencia": "cada 5 min · ventana 08:00-19:30 (sábado hasta 14:30)",
        "app": "WhatsApp",
        "descripcion": (
            "Convierte los escaneos de red en avisos al PROPIO empleado, nunca "
            "a su jefe. (1) Entrada: primer escaneo del día; texto de puntual, "
            "tarde (con memoria de ayer y de la semana) o temprano. (2) "
            "Ausencia: sin escaneo avisa a los wa_asist_ausencia_min minutos "
            "de la entrada y otra vez a las 13:00. (3) Salida: cuando lleva "
            "wa_asist_salida_gap_min minutos sin escaneo pasadas las 17:00 (el "
            "fin de semana, 30 min antes de la salida del turno); si el último "
            "escaneo fue 15 min o más antes de la salida, lo dice. "
            "(4) Viernes 18:30: días presente, llegadas tarde y racha, si hay "
            "datos. El horario es el turno del usuario (HUB_UsuarioTurno sobre "
            "HUB_Turnos: L-V, sábado y domingo; un fin de semana sin horas es "
            "descanso y no avisa) y solo se escribe a quien tiene WhatsApp en "
            "HUB_UsuariosWhatsapp y un dispositivo activo en "
            "HUB_NetworkDevices. Máximo wa_asist_max_dia avisos por persona al "
            "día (el resumen no cuenta). El dedupe vive en "
            "HUB_WaAsistenciaAvisos (también los fallos, Ok=0)."),
    },
    # ── Workers de Field (migrados de `field` el 2026-09-26, código en api/) ──
    "avisos": {
        "desc": "Avisos Field (push PWA) — APAGADO, muerto",
        "cadencia": "5 min / reportes cada hora / km lunes 8 AM",
        "app": "Field",
        "descripcion": (
            "Obsoleto desde 2026-10-06, sustituido por `avisos_push`. No "
            "envía NADA: api/routers/push.py consulta la columna `userId` "
            "sobre HUB_PushSubscriptions, que está indexada por `UserEmail`, "
            "y el error se traga dentro de send_push_notification, así que el "
            "log decía 'push enviados: 3' con cero enviados. Sus dos trabajos "
            "viven ahora en notif_dispatch.py."),
    },
    "file_indexer": {
        "desc": "Índice de archivos (SMB al Fileserver)",
        "cadencia": "cada 5 min",
        "app": "Field",
        "descripcion": (
            "Recorre Docs/Shared y Docs/Aplicaciones por SMB (FILESERVER "
            "10.188.141.15, pysmb) y escribe el índice en HUB_FileIndex para "
            "la búsqueda de archivos de Field."),
    },
    "legends_cron": {
        "desc": "Sincronización de Legends",
        "cadencia": "cada hora",
        "app": "Field",
        "descripcion": (
            "Sincroniza los datos de Legends cada 3600 s contra la BD "
            "ECCSA_Admon (usa config.load_db_config con las env HUB_DB_*)."),
    },
    "legends_audit": {
        "desc": "Auditoría de Scores de Legends (1 sola instancia)",
        "cadencia": "cada 5 min",
        "app": "Field",
        "descripcion": (
            "Audita Scores/Partidas cada 300 s. REGLA DURA: solo puede existir "
            "1 instancia en todo el entorno (con uvicorn --workers 2 se "
            "duplicaba ScoreLog). Desde 2026-09-26 vive SOLO aquí; `field` "
            "corre únicamente nginx + api."),
    },

    "mailbox_worker": {
        "desc": "Mailbox: sincroniza IMAP → SQL Server y transmite adjuntos",
        "cadencia": "cada 5 min por cuenta",
        "app": "Mailbox",
        "descripcion": (
            "El motor de la PWA ECCSA_Mailbox. Es el ÚNICO que habla IMAP y "
            "SMTP: la app nunca abre un socket de correo ni ve una credencial, "
            "escribe filas y este worker las ejecuta.\n\n"
            "**Los adjuntos no se descargan.** Del ciclo de sincronización solo "
            "sale el índice (cabeceras y BODYSTRUCTURE, que es el manifiesto sin "
            "los bytes). Los bytes se piden por HTTP al servidor interno de "
            "adjuntos (:8201) cuando el usuario abre el archivo, en rangos de "
            "256 KB, así que un adjunto de 300 MB pasa por el proceso sin que la "
            "memoria dependa del tamaño. Antes, BODY[] bajaba los adjuntos con "
            "cada correo nuevo: una bandeja con un correo de 8 MB se descargaba "
            "entera cada 5 minutos.\n\n"
            "**El cache de adjuntos es un coalescador, no un almacén**: cinco "
            "personas abriendo el mismo PDF hacen un solo fetch a IMAP. Vive 6 h "
            "y se autolimita por tamaño.\n\n"
            "Solo puede existir 1 instancia en todo el entorno. Se protege con "
            "sp_getapplock de SQL Server ('mailbox_worker_sync'): si el candado ya "
            "está tomado, el proceso se sale con código 3. Dos workers a la vez "
            "drenarían la misma cola de envío y el cliente recibiría correos "
            "duplicados.\n\n"
            "Llaves de operación: MAILBOX_DRY_RUN=1 lo pone en modo ensayo (lee "
            "IMAP y llena el índice, pero no escribe en el buzón) y "
            "MAILBOX_SYNC_ENABLED=0 lo deja vivo sin sincronizar. Conviven con "
            "durante el corte: los dos pueden leer, lo que no "
            "puede ser es escribir los dos.\n\n"
            "MAILBOX_DATOS_DIR tiene que ser el MISMO volumen montado en la "
            "app de Mailbox. Si no, el worker sincroniza perfecto y el usuario no "
            "ve ningún correo, sin error en ninguna parte."),
    },

    # ── Servicios de infraestructura y workers en standby ────────────────────
    # Ojo: hay trabajos que NO son del contenedor. `docker_cleanup_worker` vive
    # en el HOST (cron de Docker con /usr/local/bin/docker-gc.sh): el contenedor
    # no tiene el socket de Docker, así que su conf se retiró de conf.d.available.
    # Se deja su ficha para que el panel lo nombre si alguien la vuelve a copiar.
    "docker_cleanup_worker": {
        "desc": "Limpieza de Docker — vive en el HOST, no en el contenedor",
        "cadencia": "cada hora (cron del host)",
        "app": "Infraestructura (host)",
        "descripcion": (
            "Purga imágenes colgantes, caché de build y logs de contenedor para "
            "que no se llene el disco. Corre en el HOST con el cron de Docker "
            "(`/usr/local/bin/docker-gc.sh`, `/etc/cron.d/docker-gc`), no bajo "
            "supervisor: el contenedor no tiene montado el socket de Docker, así "
            "que aquí no puede hacer su trabajo. No se habilita desde el panel."),
    },
    "estatus_servicios_worker": {
        "desc": "Estatus de servicios (HTTP/BD) — en standby",
        "cadencia": "cada 5 min (si se habilita)",
        "app": "Infraestructura",
        "descripcion": (
            "Revisa los servicios de HUB_EstatusServicios (HTTP/HTTPS), guarda el "
            "resultado en HUB_EstatusHistorial, actualiza el estatus y abre "
            "incidencias cuando algo cambia. No está habilitado: hoy el panel "
            "cubre la vigilancia con sus propias sondas. Estar en "
            "NO_HABILITADO es normal y no es una falla."),
    },
    "hubmail_worker": {
        "desc": "Correo del HUB — retirado (sin conf, no arranca)",
        "cadencia": "ya no corre",
        "app": "Correo (retirado)",
        "descripcion": (
            "Sincronizaba el correo del HUB (Streamlit), que se retiró en "
            "septiembre de 2026. Sigue en /data/workers_enabled.txt pero ya no "
            "tiene conf en conf.d.available, así que nunca arranca y su latido "
            "quedó viejo: no es una falla, es un worker retirado. Su sustituto "
            "es `mailbox_worker`, que sirve a la PWA ECCSA_Mailbox."),
    },
    "openwa_worker": {
        "desc": "Cola de WhatsApp (OpenWA) → entrega de avisos",
        "cadencia": "cada 20 s",
        "app": "WhatsApp",
        "descripcion": (
            "Consume HUB_WhatsappQueue y entrega los mensajes por la API de "
            "OpenWA: texto, documento (PDF) o imagen (foto), con el texto ya "
            "renderizado al encolar. Marca ENVIADO o reintenta hasta 3 veces; si "
            "OpenWA está caído nada se pierde, queda PENDIENTE. Una vez por hora "
            "borra el historial cerrado de más de 30 días. Late cada ciclo con "
            "cuántos avisos entregó."),
    },

    # ── Vales: vigilancia y recordatorios ────────────────────────────────────
    "vales_recordatorios": {
        "desc": "Recordatorios de vales sin comprobante — apagado a propósito",
        "cadencia": "cada 1 h (si se habilita)",
        "app": "Vales",
        "descripcion": (
            "Recuerda por Telegram los vales GENERADO que llevan horas sin "
            "comprobante en HUB_OxxoGasTickets, con máximo govale_recordatorio_"
            "dias_max. Está deshabilitado a propósito porque Telegram está "
            "apagado: NO_HABILITADO aquí es normal, no un error. Su conf se "
            "conserva para volver a encenderlo cuando Telegram regrese."),
    },
    "vales_watchdog": {
        "desc": "Vigila el latido de vales_worker y lo reinicia si se cuelga",
        "cadencia": "cada 60 s",
        "app": "Vales",
        "descripcion": (
            "Lee /data/vales_worker_heartbeat (lo escribe vales_worker cada ~15 s). "
            "Si el latido supera VALES_WATCHDOG_UMBRAL (600 s por omisión), "
            "reinicia el worker con supervisorctl y avisa a los admins por "
            "Telegram máximo una vez por hora. Si vales_worker está apagado a "
            "propósito, se calla y no lo reinicia. Late cada ciclo con la edad "
            "del latido que vio."),
    },
    "vigilante": {
        "desc": "Reglas que detectan incidentes y avisan en lenguaje humano",
        "cadencia": "cada 10 min",
        "app": "Operación",
        "descripcion": (
            "Corre reglas sobre los vales y el sistema (monto distinto, vale sin "
            "código, duplicados, cola trabada, saldo bajo, errores en el log, base "
            "lenta o caída) y, solo cuando hay hallazgo, avisa por Telegram y a la "
            "pantalla de Volt. La detección es de reglas, no de IA: la IA solo "
            "redacta y, si no contesta, sale la plantilla. No repite la misma "
            "regla antes de vigilante_repetir_horas. Late cada ciclo con lo que "
            "revisó."),
    },
}

PROTECTED = {"status_web"}   # programas que el panel no manipula


def shell_check():
    """Último resultado del chequeo automático de ECCSA-Shell (o None)."""
    import json
    try:
        with open(config.SHELL_CHECK_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def versiones_check():
    """Último resultado del chequeo de versiones de las 3 apps (o None).

    Devuelve el JSON tal cual; el resumen por app (ok/total) lo calcula la
    vista, que es quien sabe cómo se llama cada una.
    """
    import json
    try:
        with open(config.VERSIONES_CHECK_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def now():
    return datetime.datetime.now()


# ─── lectura de fuentes ──────────────────────────────────────────────────────
def parse_uptime(text):
    """'1 day, 2:03:04' / '0:05:33' → segundos."""
    if not text:
        return None
    text = text.strip()
    days = 0
    m = re.match(r"^(\d+)\s+days?,\s*(.+)$", text)
    if m:
        days = int(m.group(1))
        text = m.group(2).strip()
    parts = text.split(":")
    try:
        parts = [int(p) for p in parts]
    except ValueError:
        return None
    if len(parts) == 3:
        h, mi, s = parts
    elif len(parts) == 2:
        h, mi, s = 0, parts[0], parts[1]
    else:
        return None
    return days * 86400 + h * 3600 + mi * 60 + s


def supervisor_status():
    """[(nombre, estado, pid, uptime_texto)] desde supervisord. (filas, error)."""
    try:
        proc = subprocess.run(
            [config.SUPERVISORCTL, "-c", config.SUPERVISOR_CONF, "status"],
            capture_output=True, text=True, timeout=10)
    except Exception as exc:
        return None, str(exc)
    if proc.returncode != 0 and not proc.stdout.strip():
        return None, (proc.stderr or "").strip() or f"rc={proc.returncode}"
    rows = []
    for line in proc.stdout.splitlines():
        m = re.match(r"^(\S+)\s+(\S+)\s*(.*)$", line.strip())
        if not m:
            continue
        name, state, rest = m.group(1), m.group(2).upper(), m.group(3)
        pid = mp = uptime_txt = None
        mp = re.search(r"\bpid\s+(\d+)", rest)
        if mp:
            pid = int(mp.group(1))
        mu = re.search(r"\buptime\s+(.+)$", rest)
        if mu:
            uptime_txt = mu.group(1).strip()
        rows.append((name, state, pid, uptime_txt))
    return rows, None


def read_enabled():
    """Nombres de la lista persistente /data/workers_enabled.txt."""
    names = set()
    try:
        with open(config.ENABLED_FILE, "r", encoding="utf-8") as fh:
            for raw in fh:
                line = raw.split("#", 1)[0].strip()
                if line:
                    names.add(line)
    except FileNotFoundError:
        pass
    return names


def read_available():
    """Nombres con conf en conf.d.available (workers candidatos)."""
    names = set()
    try:
        for fn in os.listdir(config.AVAILABLE_DIR):
            if fn.endswith(".conf"):
                names.add(fn[:-5])
    except FileNotFoundError:
        pass
    return names


def read_heartbeats():
    """{worker: dict} con la última ejecución reportada por worker_heartbeat."""
    out = {}
    try:
        for fn in os.listdir(config.HEARTBEAT_DIR):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(config.HEARTBEAT_DIR, fn), "r",
                          encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    out[data.get("worker") or fn[:-5]] = data
            except Exception:
                continue
    except FileNotFoundError:
        pass
    return out


# ─── estado consolidado ──────────────────────────────────────────────────────
def rel_time(when):
    """Texto relativo ('hace 12 min') para un datetime o None."""
    if when is None:
        return "—"
    secs = int((now() - when).total_seconds())
    if secs < 0:
        secs = 0
    if secs < 60:
        return f"hace {secs} s"
    if secs < 3600:
        return f"hace {secs // 60} min"
    if secs < 86400:
        return f"hace {secs // 3600} h"
    return f"hace {secs // 86400} d"


def parse_dt(text):
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.datetime.strptime(str(text)[:19], fmt)
        except ValueError:
            continue
    return None


def build_status():
    """Estado consolidado → dict (lo consume la tabla y el JSON /api/status)."""
    sup_rows, sup_err = supervisor_status()
    enabled = read_enabled()
    available = read_available()
    beats = read_heartbeats()

    progs = {}
    for name in sorted(available):
        progs[name] = {"name": name, "state": "NO_HABILITADO", "pid": None,
                       "uptime_seconds": None, "enabled": False, "available": True}
    for name, state, pid, uptime_txt in (sup_rows or []):
        entry = progs.setdefault(name, {"name": name, "available": False})
        entry.update({"state": state, "pid": pid,
                      "uptime_seconds": parse_uptime(uptime_txt),
                      "uptime_text": uptime_txt,
                      "enabled": entry.get("enabled") or state in ("RUNNING", "STARTING")})
    for name in enabled:
        entry = progs.setdefault(name, {"name": name, "available": name in available})
        entry["enabled"] = True
        if entry.get("state") in (None, "NO_HABILITADO") and not entry.get("pid"):
            entry["state"] = "UNKNOWN"
    if "status_web" in progs:
        progs["status_web"]["enabled"] = True

    for name, entry in progs.items():
        hb = beats.get(name)
        if hb:
            last = parse_dt(hb.get("last_run"))
            entry.update({"last_run": hb.get("last_run"), "last_run_dt": last,
                          "detail": hb.get("detail") or "",
                          "count": hb.get("count")})
        else:
            entry.update({"last_run": None, "last_run_dt": None,
                          "detail": "", "count": None})
        up = entry.get("uptime_seconds")
        entry["started_at"] = (now() - datetime.timedelta(seconds=up)).strftime(
            "%Y-%m-%d %H:%M:%S") if up is not None else None
        entry["running"] = entry.get("state") in ("RUNNING", "STARTING")
        meta = CATALOGO.get(entry["name"], {})
        entry["desc"] = meta.get("desc", "")
        entry["descripcion"] = meta.get("descripcion", "")
        entry["cadencia"] = meta.get("cadencia", "")
        entry["app"] = meta.get("app", "")
        entry["protected"] = entry["name"] in PROTECTED
        lp = log_path(entry["name"])
        entry["log_ok"] = bool(lp and os.path.exists(lp))

    ordered = sorted(progs.values(), key=lambda e: (not e["running"], e["name"]))
    totals = {
        "running": sum(1 for e in ordered if e["running"]),
        "stopped": sum(1 for e in ordered
                       if e["state"] in ("STOPPED", "EXITED", "NO_HABILITADO", "UNKNOWN")),
        "errors": sum(1 for e in ordered if e["state"] in ("FATAL", "BACKOFF")),
        "enabled": sum(1 for e in ordered if e["enabled"]),
        "available": len(available),
        "total": len(ordered),
    }
    return {
        "title": config.TITLE,
        "now": now().strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": os.environ.get("TZ", "local"),
        "data_dir": config.DATA_DIR,
        "supervisor_error": sup_err,
        "totals": totals,
        "programs": [{k: v for k, v in e.items() if k != "last_run_dt"} for e in ordered],
    }


# ─── acciones ────────────────────────────────────────────────────────────────
def _valid_name(name):
    """True si el nombre es un identificador seguro Y existe en available."""
    if not _NAME_RE.match(name or ""):
        return False
    return os.path.exists(os.path.join(config.AVAILABLE_DIR, f"{name}.conf"))


def _run(argv, timeout=30):
    """Ejecuta un comando (lista, sin shell) y devuelve (ok, salida)."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        return False, f"no se encontró el programa: {exc.filename}"
    except subprocess.TimeoutExpired:
        return False, "timeout: el comando tardó demasiado"
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0, out.strip()


def enable(name):
    """Habilita un worker (mismo camino que el script CLI enable_worker)."""
    if name in PROTECTED:
        return False, f"'{name}' no se puede deshabilitar/habilitar desde el panel"
    if not _valid_name(name):
        return False, f"no existe conf para '{name}'"
    return _run([os.path.join(config.BIN_DIR, "enable_worker"), name])


def disable(name):
    """Deshabilita y detiene un worker."""
    if name in PROTECTED:
        return False, f"'{name}' es el panel y no se puede deshabilitar"
    if not _valid_name(name):
        return False, f"no existe conf para '{name}'"
    return _run([os.path.join(config.BIN_DIR, "disable_worker"), name])


def restart(name):
    """Reinicia un programa en ejecución (debe estar habilitado)."""
    if name in PROTECTED:
        return False, f"'{name}' no se puede reiniciar desde su propia interfaz"
    if not _NAME_RE.match(name or ""):
        return False, "nombre inválido"
    return _run([config.SUPERVISORCTL, "-c", config.SUPERVISOR_CONF,
                 "restart", name])


def start(name):
    """Arranca un programa detenido (supervisorctl start).

    `enable` habilita y arranca (script CLI); `start` solo arranca un programa
    que ya está en la conf activa. Lo usa la API JSON para el botón «Iniciar».
    """
    if name in PROTECTED:
        return False, f"'{name}' no se puede arrancar desde su propia interfaz"
    if not _NAME_RE.match(name or ""):
        return False, "nombre inválido"
    return _run([config.SUPERVISORCTL, "-c", config.SUPERVISOR_CONF,
                 "start", name])


def stop(name):
    """Detiene un programa sin deshabilitarlo (supervisorctl stop).

    `disable` lo apaga y lo saca de la lista persistente; `stop` solo lo
    detiene. Lo usa la API JSON para el botón «Detener».
    """
    if name in PROTECTED:
        return False, f"'{name}' no se puede detener desde su propia interfaz"
    if not _NAME_RE.match(name or ""):
        return False, "nombre inválido"
    return _run([config.SUPERVISORCTL, "-c", config.SUPERVISOR_CONF,
                 "stop", name])


def log_path(name):
    if not _NAME_RE.match(name or ""):
        return None
    return os.path.join(config.SUPERVISOR_LOG_DIR, f"{name}.log")

def tail_log(name, lines=300):
    """Últimas N líneas del log de un programa. Devuelve (texto, error)."""
    path = log_path(name)
    if not path or not os.path.exists(path):
        return "", f"no hay log para '{name}'"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            # Efficientish: leer todo y quedarse con el final (los logs de
            # supervisor están limitados a 10 MB, cabe cómodo en memoria)
            data = fh.read()
    except Exception as exc:
        return "", str(exc)
    rows = data.splitlines()
    return "\n".join(rows[-int(lines):]), ""


def test_openwa(destino=""):
    """
    Prueba la conexion a OpenWA: primero que el gateway responda y despues manda
    un WhatsApp de verdad al numero que se indique (por defecto el primero que
    tenga configurado).

    Son dos pasos a proposito: `health` es publico y dice si el gateway esta
    vivo, y el envio real es el que de verdad prueba la key. Si solo se probara
    el health, una key mal pegada se veria como "todo bien" hasta el primer
    aviso de la noche.

    Devuelve (ok, mensaje). La API key no aparece jamas en el mensaje ni en la
    bitacora: el cliente la tapa antes de devolver el error.
    """
    import importlib
    ow = importlib.import_module("openwa_client")
    from . import db

    cfg = db.get_openwa_config()
    if not cfg.get("api_key"):
        return False, "No hay API key guardada (pégala en el bloque de arriba)."
    if not cfg.get("session_id"):
        return False, "No hay id de sesión configurado."

    ok, detalle = ow.health(base=cfg.get("base_url") or None, clave=cfg.get("api_key"))
    if not ok:
        return False, f"El gateway no responde: {detalle}"

    chat = (destino or "").strip()
    if not chat:
        # Sin destino escrito, se usa el primer número válido de los avisos.
        for ev in db.get_openwa_eventos():
            validos, _ = db.get_openwa_destinatarios_resueltos(ev.get("IdEvento"))
            if validos:
                chat = validos[0]
                break
    chat = ow.normalizar_chat_id(chat) or ""
    if not chat:
        return False, ("No hay a quién mandarlo: escribe un número en la casilla "
                       "de prueba o pega los teléfonos en algún aviso.")

    texto = ("✅ *Prueba de OpenWA*\nSi lees esto, las alertas por WhatsApp "
             "están funcionanando.")
    ok, detalle = ow.enviar_texto(chat, texto, base=cfg.get("base_url") or None,
                                  clave=cfg.get("api_key"),
                                  session_id=cfg.get("session_id"))
    if not ok:
        return False, f"El gateway responde pero el envío falló: {detalle}"
    return True, f"Mensaje de prueba entregado a {chat}."


def test_telegram_bot():
    """
    Comprueba el token guardado contra la API de Telegram (getMe).
    Devuelve (ok, mensaje). El token jamás aparece en el mensaje ni en la
    bitácora: solo se informa si el bot responde.
    """
    from . import db
    token = ((db.get_config_values(["telegram_bot_token"]) or {})
             .get("telegram_bot_token", "") or "").strip()
    if not token:
        return False, "No hay token guardado en HUB_Config (telegram_bot_token)."
    import urllib.request
    try:
        with urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/getMe", timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:                     # noqa: BLE001
        return False, f"Sin respuesta de api.telegram.org ({exc})."
    if not isinstance(data, dict) or not data.get("ok"):
        return False, "Telegram rechazó el token (getMe no responde)."
    user = (data.get("result") or {}).get("username") or "?"
    return True, f"Bot @{user} responde correctamente."
