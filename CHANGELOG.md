# Historial de cambios â€” WorkersAdmon

> Contenedor `workersadmon`: los workers en background, el servidor
> MCP/passkeys/push y el panel de control. VersiÃ³n y novedades visibles en
> `static/changelog.json` y en el popup ðŸ“‹ del shell.

## [No publicado] - 2026-12-29

### Cambiado
- **Avisos de WhatsApp sin ruido: una notificaciÃ³n por evento.**
  - **Reporte firmado**: un solo PDF al grupo Servicios. Se quitaron la lista
    de telÃ©fonos del evento y el mensaje personal a cada tÃ©cnico.
  - **Resumen diario 18:30**: ahora es el Ãºnico digest e incluye saldo GoVale,
    cotizaciones listas para facturar y guardias de maÃ±ana ademÃ¡s de los
    conteos de vales, tickets, reportes, kilÃ³metros y llegadas tarde. Se quitÃ³
    el aviso diario de saldo de las 9:00 y las cotizaciones diarias de las 9:00.
  - **Recordatorios (`wa_recordatorios`)**: todos los pendientes de una persona
    salen en un solo mensaje al dÃ­a (KM semanal, vales, reportes agrupados por
    tÃ©cnico y guardia directa al ingeniero). Se quitÃ³ el resumen aparte del
    lunes y el aviso de guardia al grupo.
  - **Correo (`wa_correo_notificador`)**: un solo mensaje compacto por correo,
    o un resumen Ãºnico si al mismo usuario le tocan varios en un ciclo. Ya no
    se mandan PDFs automÃ¡ticos.
  - **Asistencia**: por omisiÃ³n solo avisa excepciones (llegada tarde, salida
    temprana, ausencia larga) y el resumen del viernes. La entrada/salida
    normales se reactivan con `wa_asist_rutina=1`.
  - **Dedupe central**: migraciÃ³n `0083_wa_dedupe.sql` (`HUB_WaDedupe`) y
    `eccsa_db.reclamar_wa_dedupe`; los avisos inmediatos llevan clave de
    negocio por evento y destinatario.
  - **Resumen diario retirado**: `wa_resumen_diario` ya no envÃ­a nada.
  - **KM y saldo GoVale**: un solo aviso por episodio pendiente (KM hasta
    registrar lectura; saldo bajo hasta recargar), sin repetir aunque pasen
    dÃ­as o entren mÃ¡s transacciones.
  - **Resumen de asistencia retirado**: el viernes ya no se manda resumen por
    WhatsApp.

## [1.9.1] - 2026-10-14

### Corregido
- **Un vale ya creado se reportaba como fallido.** Tras pulsar *Generar Vale*,
  Go Vale muestra el **listado** (no una confirmaciÃ³n), asÃ­ que la detecciÃ³n por
  texto/URL daba falso negativo aunque el folio SÃ estuviera en la lista. El
  resultado: el vale existÃ­a en Go Vale pero se revertÃ­a a `PENDIENTE`, la barra
  de progreso quedaba trabada en 95 % y no salÃ­a el aviso de Telegram. Ahora el
  **folio extraÃ­do del listado ES la confirmaciÃ³n** (`success = bool(folio)`).

## [1.9.0] - 2026-10-14

### Agregado
- **Los vales se generan casi al instante y en orden (FIFO).** `vales_worker`
  revisaba la cola cada **5 minutos** y sin `ORDER BY`. Ahora el intervalo es
  `VALES_INTERVALO` (por omisiÃ³n **15 s**) y la consulta lleva `ORDER BY Id ASC`,
  asÃ­ que un vale reciÃ©n aprobado se toma en segundos y los pendientes salen en
  orden de llegada. Sigue siendo **un solo worker** que los genera **uno por
  uno**: el intervalo no era un candado de concurrencia, era solo cada cuÃ¡nto
  encuestaba.
- **Progreso de la generaciÃ³n.** El worker escribe en `HUB_SolicitudVales`
  `Progreso` (0 en cola, 1â€“99 generÃ¡ndose, 100 listo), `PasoVale` (la etapa) y
  `ProgresoFecha` (migraciÃ³n `0062`). Field lo pinta como barra de espera.

## [1.8.2] - 2026-10-12

### Corregido
- **Los vales de gasolina dejaron de generarse (6 seguidos).** Desde el
  4-oct, cada solicitud aprobada se intentaba una sola vez y, al fallar la
  navegaciÃ³n a Go Vale, se revertÃ­a a `PENDIENTE` â€” que es justo lo que el
  worker NO vuelve a mirar. SÃ­ntoma real: el usuario pedÃ­a el vale en Field y
  nunca llegaba. Causa: tras la renovaciÃ³n de la plataforma de Go Vale, el login
  no esperaba a que el SPA terminara el redirect de Microsoft, y `/vouchers/1`
  rebotaba al home; el formulario nunca cargaba.
  - `_launch_browser_and_login` ahora espera el dashboard (`_esperar_dashboard`)
    y reintenta la lectura del token si el SPA todavÃ­a navega.
  - `crear_vale` abre el formulario con `_abrir_formulario_generar_vale` (cierra
    el aviso de "renovando plataforma" y hace click en *Generar Vale*) y **espera
    los selectores** del formulario, en vez de 8 s fijos y buscar el texto
    (que tambiÃ©n estÃ¡ en el menÃº y daba falso positivo).
  - Un fallo **antes** de pulsar *Generar Vale* (login/navegaciÃ³n) ya no revierte
    a `PENDIENTE`: se deja `APROBADO` para que el worker lo reintente. Los fallos
    **despuÃ©s** del click sÃ­ revierten (reintentar a ciegas cobrarÃ­a dos veces).

## [1.8.1] - 2026-10-10

### Corregido
- **El worker de Go Vale se quedaba muerto tras un `goto` que expiraba.**
  `_launch_browser_and_login` hacÃ­a `page.goto(...)` **fuera** de todo `try`: si
  el SPA de Go Vale no llegaba a `networkidle` en 60s (le pasÃ³ a
  `govale_vouchers_worker` el 2026-10-10 a las 13:39), la excepciÃ³n subÃ­a sin
  soltar Playwright. Un `sync_playwright().start()` que no se detiene **envenena
  el proceso**: el siguiente `start()` falla con *"It looks like you are using
  Playwright Sync API inside the asyncio loop"* y el worker no vuelve a hacer
  login nunca mÃ¡s (hasta reiniciarlo), asÃ­ que los vales dejaron de
  sincronizarse. Ahora cualquier fallo al abrir el navegador o al navegar pasa
  por `_cerrar_playwright()`, que cierra el navegador y detiene el driver antes
  de dejar subir el error. AdemÃ¡s la navegaciÃ³n inicial reintenta con
  `domcontentloaded` si `networkidle` expira.

## [1.8.0] - 2026-10-10

### Agregado
- **El aviso del ticket de OxxoGas lleva el saldo del monedero.** Cuando se
  registra un ticket, el aviso ahora muestra cuÃ¡nto queda en el monedero
  OxxoGas/Go Vale (`HUB_Config.govale_saldo`, el mismo dato del aviso de saldo).
  Sale por los tres canales del ticket: **WhatsApp** (`notif_messages.datos_ticket`),
  **Telegram** (`api/telegram_hub.py` y `telegram_alerts.py`) y el **push de Admon**
  (`notif_dispatch.py` â†’ `TICKET_OXXOGAS`). Si el saldo todavÃ­a no tiene revisiÃ³n,
  la lÃ­nea se omite en vez de salir vacÃ­a.
- **MigraciÃ³n `0057_oxxogas_ticket_saldo.sql`:** agrega el placeholder `{Saldo}`
  a las plantillas que ya existen en `HUB_WhatsappEventos` y `HUB_TelegramEventos`
  (respeta lo personalizado: solo agrega la lÃ­nea si aÃºn no menciona `{Saldo}`).

## [1.7.1] - 2026-10-06

### Corregido
- **Se retirÃ³ el worker de correo viejo.** `hubmail_worker` escribÃ­a la cachÃ©
  del buzÃ³n en **MySQL** y era el Ãºnico usuario de MySQL de la app
  (`hubmail_worker/db.py` es un pool de conexiones; el worker no toca SQL Server
  en ningÃºn punto). Se fue el paquete completo, `cron_sync_hubmail.py`, su
  `.conf`, su runbook y sus tests, y PyMySQL saliÃ³ de `requirements.txt`.
- **El correo no se pierde.** `mailbox_worker` hace lo mismo (sincroniza IMAP y
  drena la cola) contra SQL Server, y ya era el Ãºnico worker habilitado en la
  prÃ¡ctica: `hubmail_worker` llevaba dÃ­as sin arrancar (`FATAL` al iniciar el
  contenedor). Ahora hay un worker de correo y una sola base de datos.
- **Fuera la huella del worker en el deploy y en el panel:** el paso de
  variables `HUBMAIL_*`, el aviso de secretos faltantes y el montaje del volumen
  `hubmail_data` en `run_container.ps1`; el copiado, la verificaciÃ³n por hash, el
  reinicio y el alta de programa en `hotsync.sh`; y la ficha del worker con sus
  campos de configuraciÃ³n en `panel/workers.py` y `panel/spec.py`.
- **Un deploy venÃ­a fallando desde antes:** el banner de versiÃ³n (1.5.1) y el
  popup del changelog (1.4.0) no cuadraban, y `check.yml` exige que sean iguales.
  Ambos quedan en 1.7.1.

### Notas
- Un test se reapuntÃ³ en vez de borrarse: `tests/test_imap_store.py` fija la
  semÃ¡ntica de IMAP que sÃ­ importa y `mailbox_worker` tiene esos mÃ©todos casi sin
  cubrir. `tests/test_almacen_adjuntos.py` sÃ­ se borrÃ³: probaba el backend SMB
  que `mailbox_worker` no tiene.
- El volumen `hubmail_data` no se tocÃ³: lo compartÃ­an `admon` y `migra_adj`.

## [1.7.0] - 2026-10-06

### Corregido
- **El concepto de Go Vale ya no exige descripciÃ³n.** La app Field dejÃ³ de
  pedirla (desde el 2026-10-06 pedir un vale es solo elegir el vehÃ­culo), asÃ­ que
  `crear_vale()` la armaba con la vacÃ­a: `Vale QR - PLACA - `, con el guion
  colgando, o con un `None` si venÃ­a nula. Ahora solo agrega la descripciÃ³n si
  viene con texto. El resto de la generaciÃ³n (navegaciÃ³n, selecciÃ³n de empresa y
  contacto, importe y cantidad) queda igual.

### Agregado
- **El despachador entrega tambiÃ©n las colas de Field.** `cron_avisos_push.py`
  recorre `AVISOS_APPS` (por omisiÃ³n `admon,field`) en el mismo bucle, en vez de
  un proceso por app: un proceso mÃ¡s serÃ­an una segunda entrada de supervisor, un
  segundo log y un segundo heartbeat para lo que es el MISMO bucle. `AVISOS_APP`
  sigue funcionando para quien quiera una sola app. **Los detectores NO se
  comparten**: son de Admon (leen tablas de Admon y encolan para destinatarios de
  Admon), asÃ­ que corren una sola vez, con `AVISOS_APP_DETECTORES`.
- **Aviso de vale generado** (`oxxogas_vales_automation.py`): cuando Playwright
  confirma el folio en Go Vale, se encola `VALE_GENERADO` (`App='field'`) para
  `HUB_SolicitudVales.IdSolicitante`, que es quien lo pidiÃ³. Solo cuando hay
  folio: sin Ã©l el vale sigue `APROBADO` y se reintenta, asÃ­ que todavÃ­a no hay
  nada que entregar.

### Corregido
- **El `App` ahora llega hasta el envÃ­o, no solo hasta la cola.** Antes
  `_correos_de()` tenÃ­a `App = 'admon'` hardcodeado y
  `get_push_subscriptions_by_emails()` leÃ­a `HUB_PushSubscriptions` (la tabla
  VIEJA, por `UserEmail`, sin columna `App`). Una fila de la cola de Field buscaba
  los equipos de Admon, no encontraba ninguno y quedaba en `FALLADO` con el
  detalle "sin dispositivos que acepten": **el aviso se perdÃ­a entero sin un solo
  error.** Ahora ambas funÃ§Ãµes reciben `app` y filtran por
  `HUB_PushSuscripciones.App`.
- **El `tag` de los avisos lleva el app** (`field-reporte_firmado` en vez de
  `admon-â€¦`): si un mismo tipo existiera en dos apps, el aviso de una taparÃ­a al
  de la otra.

### Pruebas
- 5 pruebas nuevas en `tests/test_avisos.py` (`TestDespachoPorApp`): que
  `_correos_de()` y `despachar()` usen el `App` que se les pasa, que el resumen
  salga por su app, y que sin equipos la fila quede `FALLADO` y no `ENVIADO`.
  Suite completa: **503 en verde**.

## [1.6.0] - 2026-10-06

### Agregado
- **MÃ³dulo "ðŸ“£ Avisos"** (`panel/views/avisos.py`): tarjeta nueva en la home y
  pantalla con los cinco tipos de aviso, su interruptor, a cuÃ¡ntas personas le
  llegarÃ­an ahora mismo y el horario de jornada. Requiere `AccesoAppConfig`.
- **`notif_dispatch.py`**: la lÃ³gica de avisos, sin bucle y sin base de datos
  para poder probarla. Destinatarios, horario, resumen y los cinco detectores de
  evento.
- **`cron_avisos_push.py`** (programa `avisos_push`): un turno cada 5 minutos que
  detecta y despacha. Heartbeat en cada vuelta, incluso sin novedades: un worker
  que no reporta se ve igual que uno trabado.
- **`HUB_PushSuscripciones`** (migraciÃ³n `0056`): suscripciones push **con columna
  `App`**. `HUB_PushSubscriptions` no la tiene, y por eso una suscripciÃ³n de Admon
  era indistinguible de una de Field: el aviso de una app llegaba dentro del
  service worker de la otra. Se dejÃ³ la vieja intacta porque la escribe
  `mcp_server`.
- **`HUB_AvisosCola`** (migraciÃ³n `0056`): la cola interna que permite el
  horario y el resumen. **Sin interfaz ni endpoint**: el usuario pidiÃ³ que Admon
  no tenga historial de avisos, y esto es estado interno del worker.
- **`eccsa_db._normalizar_vapid_privada()`**: convierte una clave VAPID que haya
  quedado en PEM o DER a los 32 bytes crudos que `pywebpush` sÃ­ entiende. Se
  encontrÃ³ una asÃ­ en la base de pruebas; con esa, TODOS los push fallan con un
  error que no dice nada.

### Corregido
- **El worker `avisos` no mandaba NADA y su log decÃ­a lo contrario.**
  `api/routers/push.py` consulta la columna `userId` sobre `HUB_PushSubscriptions`,
  que estÃ¡ indexada por `UserEmail`; el error se tragaba dentro de
  `send_push_notification` y el contador subÃ­a igual. Cada lunes a las 8AM se
  registraban "3 push enviados" con cero entregas. Queda documentado como
  obsoleto en el catÃ¡logo del panel y sustituido por `avisos_push`.
- **Una conexiÃ³n por ciclo en los detectores.** `eccsa_db.get_connection()`
  devuelve una conexiÃ³n cacheada por hilo y cerrarla la invalida para quien la
  tenga en la mano: el `INSERT` de la cola entraba y el marcador "ya avisado" se
  perdÃ­a, asÃ­ que el siguiente ciclo volvÃ­a a avisar lo mismo.

- **`pendientes()` fallÃ³ en el primer turno de producciÃ³n** con "not enough
  arguments for format string": armaba el `TOP` con `%d` y la sentencia tambiÃ©n
  llevaba el `%s` de `App`, y un solo operador `%` se come los dos argumentos a
  la vez. El `TOP` va ahora concatenado como `TOP (N)`. Lo detectÃ³ el heartbeat,
  no las pruebas: el doble de los tests no aplica el formato. Hay una clase
  (`TestFormaDelSQL`) que comprueba que los marcadores que declara la sentencia
  son los argumentos que se pasan, que es la regla que DB-Lib sÃ­ aplica.

### DocumentaciÃ³n
- **`shell/docs/PUSH.md`** (repo ECCSA-Shell, re-vendorizado acÃ¡): el contrato
  de los avisos al telÃ©fono, para que otra app pueda repetirlos sin reconstruir
  el conocimiento desde cero. Incluye la parte de iOS, que es la que mÃ¡s cuesta
  y la que no da ningÃºn error visible.

### Decisiones
- **El reparto se hace al ENCOLAR, no al enviar.** Si alguien pierde el permiso de
  Cotizaciones un minuto despuÃ©s de que se firmÃ³ algo, no debe enterarse por un
  aviso que llevaba diez minutos esperando a las 9 de la maÃ±ana.
- **El resumen es por usuario**, no uno global: el que solo tiene permiso de
  Cotizaciones no necesita saber que se registrÃ³ un kilometer.
- **KilÃ³metros es un aviso por VEHÃCULO y semana, no por evento**, y se salta al
  que ya registrÃ³ algo (es el comportamiento del cron que ya existÃ­a).

- **Descubrimiento de carpetas**: un `LIST` del buzÃ³n por ciclo (cada 6, no en
  cada uno) llena `HUB_MailboxCarpetas`. Es lo que hace que las carpetas que el
  usuario crea en Gmail/Hostinger aparezcan como pestaÃ±as en ECCSA: hasta ahora
  el worker solo sincronizaba la carpeta raÃ­z y el resto de la organizaciÃ³n era
  invisible.
- **`status_folder()`** (`imap_client.py`): `STATUS MESSAGES UNSEEN` de una
  carpeta. **No descarga contenido**, asÃ­ que las pestaÃ±as muestran el contador
  real del buzÃ³n de carpetas que todavÃ­a no se han sincronizado. Es lo que hace
  manejable decidir si se enciende una carpeta con 4000 mensajes.
- **`es_carpeta_sistema(nombre, flags)`**: clasifica por los **FLAGS del
  servidor**, no por el nombre. En Gmail se llaman `[Gmail]/Spam` y en Hostinger
  `Correo no deseado`; una lista de nombres serÃ­a medio diccionario que ademÃ¡s
  falla en espaÃ±ol, en inglÃ©s y en lo que invente el siguiente proveedor.
- **`_priorizar(carpetas, cuenta)`**: la raÃ­z primero y despuÃ©s las que MENOS
  mensajes indexados tengan. Cola de Constructor. Sin esto, con las carpetas
  grandes siempre de Ãºltimas, una carpeta de 300 mensajes nunca se sincroniza
  porque cada ciclo agota el presupuesto en la de 4000.
- **Presupuesto de 600 mensajes nuevos por carpeta y ciclo**: encender 15 carpetas
  no puede dejar al worker horas sin cerrar el ciclo ni atrasar el resto de las
  cuentas. Lo que no se alcanza queda para el siguiente.

### Corregido
- **Una carpeta nueva entra APAGADA, no encendida.** Con el default en 1, el
  primer listado encendiÃ³ 75 carpetas en la cuenta de HÃ©ctor y 25 en `robot@`,
  que tiene `INBOX/IT` con 3 800 mensajes e `INBOX/Onedrive` con 4 203.
- **El contador de ciclos vive en el mÃ³dulo.** Estaba en el dict de la cuenta,
  que se relee de la base en cada ciclo: se reiniciaba a 1 y nunca llegaba al
  umbral, asÃ­ que el `LIST` se hacÃ­a en todos los ciclos en vez de cada 6.

## [1.5.4] - 2026-10-06

### Agregado
- **AcciÃ³n de regla `SPAM`** (`filtros.py`): mueve el mensaje a la carpeta de
  spam del buzÃ³n con IMAP MOVE. Es lo Ãºnico que se puede hacer desde la cuenta,
  porque la carpeta de spam del proveedor no se escribe por IMAP.
- La carpeta de spam se resuelve **una vez por ciclo** con candidatos en espaÃ±ol
  e inglÃ©s (`spam`, `junk`, `junk e-mail`, `correo no deseado`, `no deseado`,
  `desechados`): el buzÃ³n de Hostinger estÃ¡ en espaÃ±ol y el de Gmail en inglÃ©s.
- **No cae a un nombre inventado.** Si `_carpeta_por_nombre` no encuentra
  ninguna, la regla no se aplica y queda el aviso en el log. Crear una carpeta
  fantasma serÃ­a peor: el usuario no la ve en su cliente de correo y el mensaje
  desaparece de ECCSA sin explicaciÃ³n.



### Agregado
- **`create_folder()`** (`imap_client.py`): crea la carpeta en IMAP con
  `CREATE`, traduce el nombre a **modified UTF-7** â€”lo que exige IMAP para
  acentos, o Â«FacturaciÃ³n 2026Â» se guarda como `Facturaci&APg-n 2026`â€” y
  devuelve **el nombre que reporta el servidor**, no el que pidiÃ³ el usuario.
  Indexar por el nombre pedido deja las pestaÃ±as apuntando a una carpeta que no
  existe cuando hay acentos.
- El worker procesa la operaciÃ³n de cuenta **`crear_carpeta`** y registra la
  carpeta en `HUB_MailboxCarpetas`, **aunque estÃ© vacÃ­a**: si no, la carpeta
  existe en el correo del usuario y no aparece en la app hasta que alguien le
  mueva un mensaje.
- `_registrar_carpeta()` no puede tumbar la sincronizaciÃ³n si la tabla todavÃ­a
  no existe: perder el catÃ¡logo de carpetas es tolerable, tumbar el worker no.

## [1.5.2] - 2026-10-06

### Corregido
- **`BODY.PEEK[TEXT]` en vez de `RFC822.TEXT`: sincronizar marcaba los correos
  como leÃ­dos EN EL BUZÃ“N REAL.** `RFC822.TEXT` pone el flag `\Seen` en el
  servidor de correo, asÃ­ que la **primera** sincronizaciÃ³n dejÃ³ los 419 mensajes
  con `Visto = 1` y, en los buzones de `hector.pena@ecc-sa.com.mx` y
  `robot@ecc-sa.com.mx`, dejÃ³ de estar sin leer 407 correos que nadie habÃ­a
  abierto. Es un efecto secundario en el correo de otra persona, no en nuestra
  copia, y no se puede deshacer: IMAP no recuerda quÃ© estaba sin leer antes.

  `PEEK` es exactamente para esto, y ya se usaba en `fetch_parte`. El mismo
  criterio que ya estÃ¡ documentado en el cliente ("el worker no debe marcar como
  leÃ­do un mensaje que el usuario solo descargÃ³") faltaba aquÃ­.

## [1.5.1] - 2026-10-06

### Corregido
- **`NameError: name 'Optional' is not defined` al arrancar en el contenedor.**
  `imap_client.py` usaba `Optional[datetime]` en la firma de `_parse_fecha` sin
  importar `typing`. Parece inocuo porque en **Python 3.14 las anotaciones se
  difieren** (PEP 649) y el nombre nunca se resuelve â€”y la mÃ¡quina de desarrollo
  corre 3.14â€”, pero el contenedor corre **3.11**, donde sÃ­ se evalÃºan. El worker
  morÃ­a al arrancar, y **425 tests pasaban en local**.

  Es el peor orden posible: la suite en verde y el servicio caÃ­do. La lecciÃ³n
  concreta es que **probar con la versiÃ³n del contenedor** (`python3.11 -m
  unittest discover -s tests` da los mismos 425 en verde, y habrÃ­a cazado esto).

  Al revisar los demÃ¡s mÃ³dulos con el mismo criterio (usar `Optional`/`List`/`Dict`
  sin importar `typing`) solo apareciÃ³ este.

### Agregado
- Desplegado: `mailbox_worker` activo en `workersadmon`, volumen `mailbox_data`
  compartido con la app, streaming en `:8201` y las 13 cuentas de HUBMail
  validadas contra sus servidores IMAP reales (12 `ACTIVA`, 1 con la contraseÃ±a
  cambiada en origen).

## [1.5.0] - 2026-10-05

### Agregado
- **`mailbox_worker/`: el motor de sincronizaciÃ³n de la PWA ECCSA_Mailbox.**
  Reemplaza a `hubmail_worker` (que queda intacto hasta el corte) y reescribe el
  modelo de adjuntos: los adjuntos **no se descargan**. Del sync solo sale el
  Ã­ndice (cabeceras + `BODYSTRUCTURE`, que es el manifiesto sin los bytes); los
  bytes se piden por HTTP cuando el usuario abre el archivo, en rangos de
  256 KB, asÃ­ que un adjunto de 300 MB pasa por el proceso sin que la memoria
  dependa del tamaÃ±o. El motivo es concreto: `BODY[]` bajaba los adjuntos
  piggyback con cada correo nuevo, y una bandeja con un correo de 8 MB se
  descargaba entera cada 5 minutos.
  MÃ³dulos, todos con docstring explicando la decisiÃ³n de diseÃ±o:
  - `imap_client.py` (23 tests) â€” port del cliente viejo mÃ¡s lo que el streaming
    necesita: `BODY.PEEK[parte]`, rangos `<offset.count>`, XOAUTH2, parser de
    `BODYSTRUCTURE` y ahora `fetch_encabezados` y `cuerpo_html`.
  - `almacen.py` â€” cuerpos HTML en gzip en el volumen compartido y cache de
    adjuntos que es un **coalescador, no un almacÃ©n** (6 h / 2 GB): cinco
    personas abriendo el mismo PDF hacen un solo fetch a IMAP.
  - `stream.py` (19 tests) â€” el Ãºnico camino de un byte al dispositivo.
  - `smtp.py` (48 tests) â€” construcciÃ³n MIME con firma resuelta.
  - `filtros.py` â€” reglas por usuario y auto-responder con sus tres guardas.
  - `sync.py`, `crypto.py`, `config.py`, `db.py` â€” el ciclo y sus piezas.
- **`tests/test_mailbox_smtp.py` (48)** y **`tests/test_mailbox_stream.py` (19)**.
  No son tests de cobertura: cada caso fija un modo de falla concreto, y varios
  los accompanan del "por quÃ©".
- `hotsync.sh`: `mailbox_worker` entra en las cuatro listas que importan
  (copia, verificaciÃ³n por hash, reinicio). La de verificaciÃ³n compara los
  hashes de los mÃ³dulos que de verdad importan, porque un `docker cp` puede
  salir con cÃ³digo 0 sin haber escrito nada y el deploy se reportaba igual como
  "actualizado" â€” un deploy que miente es peor que uno que falla.

### Corregido
- **`Content-ID` de la firma: el correo llegaba con el logo en blanco.** La
  firma se guarda en HTML con `cid:logo`, y si el `Content-ID` de la parte MIME
  no coincide exactamente con ese `cid:`, la imagen **viaja en el correo pero no
  se ve**. No hay error, no hay log, no hay queja inmediata: el usuario asume que
  el que lo mandÃ³ no puso su logo.
- **`ValueError: Cannot convert alternative to related` (Python).** Un correo con
  texto plano, HTML e imÃ¡genes de firma necesita `multipart/related` â†’
  `multipart/alternative` â†’ `text/*`, con las imÃ¡genes colgando del `related`
  (RFC 2046: `alternative` solo lleva texto). La API de azÃºcar de `email` no
  puede construir eso y lanza; el MIME se arma con `MIMEMultipart` a mano.
- **Correo solo con HTML se veÃ­a EN BLANCO en el Outlook de escritorio.** El
  `TextoSnapshot` vacÃ­o producÃ­a un mensaje sin parte `text/plain`. Ahora el
  texto plano se deriva del HTML (`_html_a_texto`, que borra `script`/`style`/CSS
  completos) cuando no existe.
- **Remitente visible perdido en Exchange/Outlook.** `user@dominio (Nombre)` se
  parseaba con el nombre vacÃ­o y la lista mostraba el email crudo en todas las
  filas.
- **Tope de inline que no se aplicaba.** El guard de `_MAX_INLINE` estaba escrito
  pero la condiciÃ³n que debÃ­a activarlo fijaba `cantidad=0`, que en ese cÃ³digo
  significa "servirlo todo": el opposite de lo buscado. Un `cid` malicioso
  apuntando a un adjunto de 300 MB habrÃ­a provocado el OOM del worker, y
  con Ã©l se caerÃ­an todas las cuentas, porque comparten proceso. Ahora el tamaÃ±o
  se comprueba contra el Ã­ndice **antes** de pedir los bytes.
- **`getaddresses` desempaquetado como par.** Devuelve una lista de pares; con dos
  destinatarios devolvÃ­a tuplas equivocadas y con uno lanzaba `ValueError`.
- **Destinatarios partidos por comas.** `"PÃ©rez, Juan" <j@x.com>` es una
  direcciÃ³n, no dos; un `split(",")` mandaba basura al servidor remoto.

- **`push.py`** â€” WebPush. El 404/410 del push service se trata como lo que es
  (la suscripciÃ³n ya no existe) y la fila se marca `Activo=0` en vez de tractarse
  como error: si no, la lista crece para siempre y cada correo intenta entregar
  a endpoints muertos. Un 401/403 NO da de baja la suscripciÃ³n (esa sÃ­ sirve) sino
  que avisa de que la llave VAPID no coincide con la del service worker: es un
  error de configuraciÃ³n y no del usuario. El push NO lleva el asunto del
  correo, solo quiÃ©n escribe: el asunto se verÃ­a en la pantalla de bloqueo del
  iPhone sin abrir el correo.
- **`cron_sync_mailbox.py`** â€” el entrypoint. Tres guardas: `sp_getapplock` para
  una sola instancia (se sale con cÃ³digo 3, no repite trabajo), `MAILBOX_DRY_RUN`
  para leer sin escribir durante el corte, y `MAILBOX_SYNC_ENABLED=0` para apagar
  sin editar cÃ³digo. Un hilo por cuenta con reloj propio â€” una cuenta caÃ­da no
  puede rezagar a las demÃ¡s â€” y el servidor de adjuntos en un hilo aparte, porque
  `serve_forever` no vuelve y en el principal el loop de sync nunca empezarÃ­a.
- **`docker/conf.d.available/mailbox_worker.conf`**, sin ninguna variable
  `MAILBOX_*` adentro a propÃ³sito: este worker descifra credenciales de correo
  reales y una clave en un `.conf` versionado queda en el historial de git para
  siempre.

### Corregido (segunda tanda)
- **`AttributeError` en el arranque del worker.** `_avisar_arranque` llamaba
  `settings.aviso_arranque()`, y `aviso_arranque` es una funciÃ³n del mÃ³dulo, no
  un mÃ©todo de `Settings`. El proceso morÃ­a en el primer segundo de vida, que es
  la forma mÃ¡s cara de tener un bug de una lÃ­nea.
- **`vapid_subject` no existÃ­a** en la config y `push.py` lo usa: es el `sub` de
  los claims VAPID, que RFC 8292 exige que sea `mailto:` o una URL HTTPS.

## [1.4.0] - 2026-10-02

### Agregado
- **`hubmail_worker`: la sincronizaciÃ³n de correo sale del backend de HUBMail y
  entra aquÃ­.** Hasta ahora la app web de correo levantaba un hilo por cuenta
  (`app/main.py:102`) que sincronizaba IMAP â†’ MySQL, aplicaba la cola
  `HUBMAIL_PendingOps` y disparaba el push. Se moviÃ³ el motor completo a
  `cron_sync_hubmail.py` + el paquete `hubmail_worker/`.
  Motivo: una app que se reinicia no debe dejar de sincronizar, y desplegar una
  app no debe arrastrar un ciclo de IMAP de 5 minutos.
- `PyMySQL` en `requirements.txt`. Es la **Ãºnica** app del ecosistema que habla
  MySQL: la cachÃ© de correo (`HUBMAIL_*`) vive ahÃ­ y no en `ECCSA_Admon`. No es
  parte del mandato de versiones porque Field y Admon no usan MySQL, asÃ­ que se
  pinnea aparte (`==1.1.1`) para que un rebuild no cambie el driver sin avisar.
- `docker/conf.d.available/hubmail_worker.conf` y su entrada en el panel
  (Workers â†’ ConfiguraciÃ³n â†’ **Correo ECCSA**), donde se ven y se cambian las 11
  variables: las dos obligatorias, las tres llaves de operaciÃ³n y las de
  credenciales. Ninguna estÃ¡ escrita en el `.conf`.
- `tests/test_hubmail_worker.py` (15 tests) para las tres guardas que no se
  anuncian solas: la clave de cifrado, el modo ensayo y las rutas de adjuntos.
- `tests/test_imap_store.py` (15 tests) alrededor del `UID STORE`, incluido un
  IMAP mÃ­nimo en localhost que registra lo que llega al socket, y una rÃ©plica de
  cÃ³mo Python 3.11 arma la lÃ­nea (para que el test siga sirviendo aunque la
  mÃ¡quina corra 3.13/3.14, donde `uid()` ya envuelve el flag por su cuenta).
- `hotsync.sh`: el worker entra en las tres listas que importan â€” copia, verificaciÃ³n
  por hash y reinicio â€” mÃ¡s la copia del **directorio** `hubmail_worker/`. La
  lista de copia es explÃ­cita a propÃ³sito (ver el comentario en el propio
  script: olvidar un mÃ³dulo hace que el deploy reporte Ã©xito sin cambiar nada),
  y este es el caso nuevo porque es un paquete y no un archivo suelto.

### Corregido
- **`UID STORE` sin parÃ©ntesis: marcar como leÃ­do fallaba en algunos buzones.**
  Encontrado leyendo `HUBMAIL_PendingOps` al preparar la migraciÃ³n: 3 ops
  `failed` con el mismo error, `BAD [UID STORE extra parameters supplied
  "\Seen"]`, del 2026-09-01 y 2026-09-09, y 5 `seen` atascadas en `pending` desde
  el 2026-08-26.
  La causa: `imaplib.uid()` de **Python 3.11** pasa los argumentos a
  `_command()` sin tocarlos (solo concatena `b' ' + arg`), asÃ­ que
  `uid("store", uid, "+FLAGS", flag)` mandaba el flag-list **suelto**:
  `UID STORE 1474 +FLAGS \Seen`. El RFC 3501 lo exige entre parÃ©ntesis.
  GoDaddy lo toleraba (107 `seen` salieron bien), pero el servidor de la cuenta
  34 no. Y no se notaba porque la UI refleja el cambio al instante en la cachÃ©:
  el correo se veÃ­a marcado mientras el `STORE` contra IMAP nunca ocurrÃ­a.
  Ahora los 5 sitios (`set_flag`, `set_flags`, `move_message`, `delete_message`,
  `delete_messages`) arman la lÃ­nea explÃ­cita y verificada
  `UID STORE <uid> Â±FLAGS.SILENT (\Seen)`, que no depende de la versiÃ³n de
  Python. `APPEND` tenÃ­a el mismo detalle con sus flags y tambiÃ©n se corrigiÃ³.
  Ahora los `STORE` verifican `typ != "OK"`; antes el fallo se perdÃ­a.
  **Con una excepciÃ³n deliberada:** `move_message` NO lanza si falla el
  `\Deleted`. El `UID COPY` ya saliÃ³ bien, asÃ­ que el mensaje ya estÃ¡ en el
  destino: lanzar ahÃ­ marcaba la op como `failed`, el siguiente ciclo rehacÃ­a
  el COPY completo y dejaba una copia nueva cada 5 minutos, sin lÃ­mite. Avisa en
  el log y deja que el sincronizador reconcilie. Los otros cuatro sÃ­ lanzan,
  porque son idempotentes.
- **La clave de cifrado ya no se puede inventar.** El cÃ³digo original generaba
  una clave Fernet nueva si no encontraba el archivo, y escribÃ­a el resultado.
  En la API eso es inofensivo; en el worker es rompiente: `decrypt_secret`
  devolvÃ­a `""` para **todas** las cuentas y el proceso fallaba contra IMAP cada
  5 minutos sin que nada lo delatara. Ahora no hay autogeneraciÃ³n: sin clave no
  hay descifrado, y `decrypt_secret` **lanza** con un mensaje que dice quÃ©
  variable falta en vez de devolver vacÃ­o.
- **`HUBMAIL_Attachments.FilePath` guarda una ruta relativa**
  (`<Cuenta>/<Carpeta>/<UID>/<n>_<nombre>`), no la absoluta del worker. Con la
  absoluta, la app la buscaba en **su** volumen, no la encontraba,
  `os.path.isfile` devolvÃ­a `False` **sin error**, y los adjuntos salÃ­an
  vacÃ­os. `sync.resolver_adjunto()` resuelve las dos formas, asÃ­ que lo ya
  escrito sigue siendo legible.

### Seguridad
- `hubmail_worker/config.py` **no trae secretos por defecto**. El original de
  HUBMail traÃ­a la contraseÃ±a de MySQL, la de SQL Server, el secreto JWT y la
  clave VAPID privada escritas en el cÃ³digo (`eyccazo`,
  `cambia-este-secreto-hubmail`): estÃ¡n en el historial de git y ademÃ¡s hacÃ­an
  que un despliegue sin variables arrancara "funcionando" contra producciÃ³n con
  credenciales equivocadas. AquÃ­ todo secreto viene del entorno, y `_requerido()`
  avisa en el arranque si falta.

## [1.3.3] - 2026-10-04

> Registro completo del periodo en `docs/BITACORA-2026-09-29_10-04.md`.

### Corregido
- **El escÃ¡ner de red llevaba 5 dÃ­as sin producir nada** (Ãºltimo escaneo del
  30-sep). El worker seguÃ­a vivo y el panel mostraba su "Ãºltimo ciclo" como si
  todo estuviera bien, asÃ­ que no habÃ­a forma de notarlo desde la pantalla: el
  estado en sitio/fuera era de otra Ã©poca. La causa era que el que **hace** el
  barrido (`network_scanner_host.py`) vivÃ­a fuera del contenedor y **nunca se
  versionÃ³ en este repo**; al mover el stack a WebbApps muriÃ³ con el servidor
  viejo y nadie lo reemplazÃ³.
- `network_scanner_host.py` entra al repo, reescrito para funcionar en WebbApps:
  el host es Debian y no tiene `arp-scan` ni `pymssql`, asÃ­ que usa `ping` +
  `/proc/net/arp` y delega el guardado al contenedor (que sÃ­ tiene `pymssql`).
  Cubre lo que al anterior le faltaba: descarta entradas de ARP a medio llenar y
  MACs multicast, y resuelve hostnames con presupuesto de tiempo (un DNS lento
  cuelgaba el ciclo).
- Se instala como servicio systemd (`network-scanner-host.service`) con
  `Restart=always`, para que si se muere se levante solo y quede rastro en el log.
- **La banda de la pestaÃ±a Asistencia** muestra el Ãºltimo escaneo **real** y
  avisa en rojo cuando lleva mÃ¡s de 10 min sin registrar equipos, diciendo que la
  asistencia no es confiable. Antes no habÃ­a forma de distinguir "el worker estÃ¡
  vivo" de "entrÃ³ alguien al que no le llegan datos".
- `network_scanner.py` ya no mete `/workspace/hub_repo` ni `/workspace/HUB` al
  `sys.path`. En una mÃ¡quina con el HUB clonado al lado, esas rutas hacÃ­an que el
  HUB **sombreara los mÃ³dulos de este repo**: las pruebas del escÃ¡ner acababan
  approvesbando el `network_scanner_host.py` equivocado sin avisar.

### Nota
- Los hostnames vuelven vacÃ­os: no hay DNS inverso en la red y `/etc/hosts` no
  tiene la LAN (los nombres viejos venÃ­an de otra fuente que no se conserva). El
  MAC es lo que usa la asistencia, asÃ­ que no la afecta.

## [1.3.2] - 2026-10-04

### Corregido
- **Un vale QR se perdÃ­a por un screenshot de depuraciÃ³n.** Tras hacer clic en
  "Generar Vale" se tomaba `page.screenshot(...)` sin ninguna protecciÃ³n. Esa
  captura se cuelga (la pÃ¡gina de resultado tarda y el default de Playwright son
  30 s), la excepciÃ³n subÃ­a y el vale se reportaba como fallido **aunque ya
  estuviera creado en Go Vale**. Con el error, el worker revertÃ­a la solicitud a
  `PENDIENTE` y como solo consulta las `APROBADO`, **el vale desaparecÃ­a de la
  cola sin que nadie se enterara**: fue lo que pasÃ³ con la solicitud #19
  (HÃ©ctor PeÃ±a, TDX-777-B, $500, 04-oct 11:21), que se quedÃ³ sin QR y sin
  folio.
- Las cuatro capturas de depuraciÃ³n pasan ahora por `_capturar_debug()`, que se
  traga el error y usa un timeout de 5 s. Una captura es una ayuda, no puede
  decidir si un vale se generÃ³ o no.
- Hay una prueba que falla si alguien vuelve a escribir un `page.screenshot`
  pelado, que es como volverÃ¡ el bug.

### Pendiente de decisiÃ³n
- Al fallar despuÃ©s del clic, el vale puede haberse creado en Go Vale sin
  registrar. **Hay que revisar en Go Vale si el #19 aparece** antes de
  re-aprobarlo, o se cobrarÃ­a dos veces.

## [1.3.1] - 2026-09-29



### Agregado
- **Avisos por WhatsApp con OpenWA** (gateway de whatsapp-web.js que corre en
  el ServerVM). 5 avisos, con la misma informaciÃ³n que ya tenÃ­a el resto del
  sistema: saldo Go Vale diario Â· **saldo bajo (umbral 2,000)** Â· registro de
  kilÃ³metros Â· reporte de servicio firmado **con el PDF** Â· ticket OxxoGas
  **con la foto**.
- **La API key se pega en la pantalla**, en `Notificaciones > ConexiÃ³n > OpenWA`
  (campo de tipo password, como el token del bot). No se siembra en la base ni
  se pide en variables de entorno: es un paso de configuraciÃ³n, no de despliegue.
- **A quiÃ©n avisa se elige con los telÃ©fonos, separados por comas**, en la
  sub-pestaÃ±a `Avisos`. No hay cuentas que vincular ni permisos por usuario: se
  pega a quien deba recibirlo (`5218123211516, 5512345678`). Con 10 dÃ­gitos se
  asume MÃ©xico y se agrega el 52; si algo no es un nÃºmero, la pantalla lo dice
  y **no guarda** en vez de mandar medio aviso.
- `notif_messages.py`: lo que **se dice** en un aviso vive en un solo mÃ³dulo,
  compartido por Telegram y WhatsApp. Antes el texto estaba pegado a Telegram;
  con dos canales, dos textos distintos acabarÃ­an diciendo cosas distintas del
  mismo dato.
- BotÃ³n `ðŸ§ª Mandar prueba`: primero consulta `/api/health` (que es pÃºblico) y
  luego manda un WhatsApp de verdad, porque una key mal pegada con solo el
  health parecerÃ­a estar bien hasta el primer aviso de la noche.
- **Aviso de ticket OxxoGas en el registro manual del panel**: antes ese camino
  no notificaba a nadie (el push solo le llegaba a quien lo registrÃ³).
- `build.ps1` ahora recrea el contenedor conectado a **todas** sus redes, no
  solo a la principal. `workersadmon` quedÃ³ en `openwa_default` (para poder
  hablarle a OpenWA por hostname) y, con el script anterior, eso se perdÃ­a en
  cada redespliegue: las alertas de WhatsApp se habrÃ­an caÃ­do solas, sin que
  nada lo indicara.

### Agregado (1.3.1)
- **BotÃ³n `ðŸ§ª Reenviar Ãºltimo` en cada aviso de WhatsApp**: manda a los
  telÃ©fonos de ese aviso el Ãºltimo caso real, para comprobar que el texto y el
  adjunto salen bien sin tener que esperar a que pase algo.
- Una respuesta a por quÃ© hacÃ­a falta: **el aviso no se guarda como evento**.
  Lo que queda en `HUB_WhatsappQueue` es el texto ya rendido (y se borra a los
  30 dÃ­as), no el evento. AsÃ­ que el botÃ³n reconstruye el caso releyendo el
  Ãºltimo registro de la tabla del mÃ³dulo: el odÃ³metro de `HUB_RegistroKilometros`,
  el ticket con su foto de `HUB_OxxoGasTickets`, o el Ãºltimo reporte con firma
  de `ReportesServicio` (y su PDF se regenera). El saldo no es un evento sino
  una revisiÃ³n periÃ³dica, asÃ­ que ahÃ­ manda el estado de ahora y lo dice.
- Si no hay ningÃºn registro, lo dice en vez de inventar uno; y si el PDF o la
  foto no se pueden reconstruir, manda el texto solo y avisa.

### Corregido
- **Las fotos de los tickets vinculados a un Vale QR llegan con 16 bytes de
  basura delante del JPEG**, y PIL no las podÃ­a abrir, asÃ­ que el aviso se
  quedaba sin foto (era el caso de los tickets #13, #15, #17, #18, #19 y #55,
  todos con el mismo prefijo `75ab5a8aâ€¦`; por cierto terminan bien en `ff d9`,
  o sea que el JPEG de adentro estÃ¡ intacto). Ahora `notif_messages` recorta el
  JPEG de adentro antes de procesarlo: **18 de las 19 fotos guardadas se
  recuperan** (antes 13) y los avisos de ticket vuelven a llevar su foto, en
  WhatsApp y en Telegram. Quien las escribe es el otro lado (Field, flujo del
  Vale QR) y no se toca desde aquÃ­; con el recorte del lector se recuperan
  tambiÃ©n las que ya estaban guardadas.
- El botÃ³n "Reenviar Ãºltimo" del aviso de saldo bajo ya no manda un WhatsApp
  que dice "saldo bajo" con un "OK" abajo: si el saldo estÃ¡ sano, explica que
  no enviÃ³ nada.
- **`oxxogas_vales_automation` no se podÃ­a conectar a la base**: pasaba
  `tds_version='7.4'` a `pymssql.connect()`, que la versiÃ³n de FreeTDS de la
  imagen rechaza ("unrecognized tds version: 7.4"). El worker `govale_vouchers`
  llevaba 237 errores seguidos, uno cada 5 minutos: el sync de vales de Go Vale
  y el aviso diario de saldo estaban caÃ­dos. Verificado dentro del contenedor
  contra producciÃ³n: con el parÃ¡metro falla, sin Ã©l conecta. Al arreglarlo hizo
  el sync de rezago y el saldo pasÃ³ de $11,709 (27-sep) a $9,709 (hoy).
- `deploy/hotsync.sh` no copiaba `oxxogas_vales_automation.py`, asÃ­ que el
  arreglo anterior habrÃ­a llegado al repo pero no al contenedor.

### Cambiado
- `telegram_alerts._normalize_foto_para_cola` ahora delega en
  `notif_messages.normalizar_foto`: las fotos se recortan igual para los dos
  canales (WhatsApp tambiÃ©n las recorta, y pesa menos en los datos del mÃ³vil).
- `notif_messages` omite la lÃ­nea de una etiqueta que quedÃ³ sin valor
  (ðŸ‘¤ Firmado:) en vez de dejarla colgando con el colon.
- Los avisos de kilÃ³metros que llegan del sync de Field ahora llevan el nombre
  del usuario que las registrÃ³: ese camino manda el nombre pero no el id, y
  antes quedaba "Usuario None" en el mensaje.

### Notas
- Telegram y WhatsApp **conviven**: no se tocÃ³ ninguna tabla de Telegram ni su
  worker. Si algÃºn dÃ­a se quiere dejar Telegram, es apagar el bloque.
- El bloque de WhatsApp usa el permiso `AccesoTelegram`: los dos son "avisar a
  la gente" y quien administra uno administra el otro. Separarlos serÃ­a un
  `ALTER TABLE` con una columna `AccesoWhatsapp`.
- La migraciÃ³n 0043 se aplicÃ³ primero en `ECCSA_Admon_Pruebas`. **Falta aplicarla
  en producciÃ³n antes de pegar la key.**

## [1.2.5] - 2026-09-29

### Agregado
- **`apply_migrations.py` + `migrations/` (47 archivos)**: el runner de
  migraciones y el historial del esquema, que hasta ahora vivÃ­an solo en el repo
  del HUB (la app Streamlit, retirada hoy). Este repo es el que se mantiene y
  despliega, y es donde el panel lee las tablas que esas migraciones crearon
  (`HUB_Users`, `HUB_Config`, `HUB_Telegram*`, `HUB_AsistenciaDiaria`â€¦), asÃ­ que
  es su casa natural.
- **No cambia el funcionamiento**: nada importa el runner, el `hotsync` no copia
  `.sql` y las pruebas no recorren el repo. El `COPY . .` del Dockerfile los deja
  en la imagen **solo en un rebuild**, y sin que nada los ejecute; con hotsync no
  se copian (su lista de mÃ³dulos Python es explÃ­cita y no incluye `.sql`), que
  es lo que pasÃ³ en este deploy. No importa: el runner se usa a mano, desde un
  clon, no desde el contenedor.
- El registro es la tabla `schema_migrations` **de la base**, no del repo: por
  eso aplicar desde los dos lados no duplica nada. Lo que sÃ­ hay que evitar es
  que las dos copias diverjan, y por eso esta es la que manda.
- `migrations/README.md` con las reglas (un archivo por cambio, idempotente,
  `GO` en lÃ­nea sola, nada de `;` antes de `ELSE`, sin `TRIM()` en SQL Server
  2014) y dos avisos: la numeraciÃ³n tiene repetidos, y hay dos migraciones
  aplicadas en producciÃ³n cuyo archivo no existe en ningÃºn repo
  (`0041_dashboard_notas`, `0042_imagen_pantalla`).

Verificado: el runner, desde su nueva casa, resolviÃ³ bien su carpeta y
reportÃ³ "Sin migraciones pendientes" contra `ECCSA_Admon_Pruebas` (donde las 47
ya estÃ¡n aplicadas) â€” o sea que funciona y no toca nada.

## [1.2.4] - 2026-09-29

PestaÃ±a **ðŸ•’ Asistencia** en el panel. Antes el cÃ¡lculo y la vista vivÃ­an
solo en el HUB (que ya no se usa), o sea que el escÃ¡ner escribÃ­a datos
correctos y **nadie los miraba**.

### Nuevo
- **Vista de asistencias por dÃ­a** (`panel/views/asistencia.py`, rutas
  `GET/POST /asistencia`, permiso `AccesoDeteccionRed`): tarjetas de resumen
  (afirmables Â· tardanzas Â· indeterminados Â· sin datos Â· ausentes), filtro por
  fecha y usuario, tabla con **esperada y real por separado**, y la real como
  **ventana** (`08:57â€“09:00 Â±3 min`).
- **Bloque "Evidencia"**: por cada fila, cuÃ¡ntos escaneos hubo ese dÃ­a, el hueco
  mÃ¡ximo entre ellos y la nota del cÃ¡lculo. Un veredicto sin evidencia no se
  puede defender, y antes no se guardaba nada de eso.
- **"Calcular y guardar"** (POST con CSRF, porque escribe en
  `HUB_AsistenciaDiaria`): recalcula el dÃ­a para todos los usuarios con turno y
  muestra el desglose por estado, con aviso cuando hubo dÃ­as SIN DATOS.
- La leyenda que explica que la hora real es una ventana y que âšª Sin datos y
  âž– No aplica **no** son faltas: sin eso, la diferencia entre los dos se pierde
  y el falso positivo vuelve por la puerta de atrÃ¡s.

### Corregido
- **`AccesoDeteccionRed` no se leÃ­a** en el panel: `panel/db.py` solo pedÃ­a las
  columnas de permisos de sus propias pestaÃ±as, asÃ­ que `auth.has_perm` no
  encontraba la de asistencia. Ahora estÃ¡ en la lista.
- **El dÃ­a salÃ­a en inglÃ©s** ("Monday 28/09/2026"): `strftime("%A")` usa el
  locale del contenedor. Los nombres van a mano en espaÃ±ol, y hay prueba de que
  no vuelva a pasar.

### Agregado
- 6 pruebas del panel (`test_71` a `test_77`): la ventana en la tabla, los
  estados distinguibles entre sÃ­, el permiso (incluido que un POST sin permiso
  tambiÃ©n da 403), que calcular sea POST y no GET, que la fecha por defecto sea
  ayer, el estado vacÃ­o y el idioma del dÃ­a. Suite: 143 en verde.

## [1.2.3] - 2026-09-29

Asistencia por MAC: el desfase de 3-5 min y los falsos positivos que venÃ­an
con Ã©l. Este repo tiene su propia copia de `network_scanner.py` y
`eccsa_db.py` (es de aquÃ­ de donde corre el `network_scanner_worker`), asÃ­ que
el arreglo llega por acÃ¡ y no solo por el repo de HUB.

### Corregido
- **El evento de presencia se sellaba con la hora de PROCESAR (`GETDATE()`), no
  con el instante del escaneo que lo vio** (`network_scanner.py`). Con el
  worker cada 60s y el escÃ¡ner cada 180s, eso metÃ­a 1-4 min de retraso
  inventado. Ahora `FechaDeteccion` guarda el escaneo y `FechaHora` sigue
  guardando el de proceso: la diferencia entre las dos ES el retraso medido.
- **La llegada se guarda como VENTANA, no como minuto.** Con el escÃ¡ner cada
  3 min, lo que se sabe es que ocurriÃ³ entre el escaneo que no vio el equipo y
  el que sÃ­ (`UltimaVezVisto` + `FechaDeteccion`, `VentanaMin` con el ancho).
  El cÃ¡lculo compara la ventana contra la tolerancia: `TARDE` solo si el
  extremo temprano ya la pasa, `A_SALVO` solo si el tardÃ­o no, y
  `INDETERMINADO` si la cruza. La polÃ­tica `PISO`/`TECHO`/`PROMEDIO` decide quÃ©
  minuto se anota.
- **Un dÃ­a sin escaneo ya no es AUSENTE.** Con el escÃ¡ner caÃ­do no habÃ­a
  `FechaScan`, no habÃ­a eventos, y `ausente = (entrada_real is None)` marcaba a
  todo el planta. Ahora es `SIN DATOS`, y un dÃ­a sin horario es `NO_APLICA`.
- **La presencia de madrugada no cuenta como entrada**: el fallback tomaba el
  primer escaneo del dÃ­a, y un equipo encendido de noche salÃ­a como "llegÃ³ a
  las 00:15" y luego como puntual toda la semana.
- **Las tolerancias configurables del turno se usan.** El cÃ¡lculo comparaba
  contra los literales 15 y 5, leÃ­a `Tol_Llegada_Min` y nunca lo aplicaba.
- **Tolerancias asimÃ©tricas**: entrada en 0 (era un retardo, no una
  tolerancia) y salida con piso de dos intervalos de escaneo, que es el
  debounce que evita que un AP que se cae un escaneo genere una salida falsa.
- **Los escaneos pendientes se procesan en orden cronolÃ³gico** (`ASC`): antes
  pedÃ­a el mÃ¡s nuevo y el bucle vaciaba la cola al revÃ©s.
- **Fin del cÃ³digo duplicado**: `register_presence_event` y
  `update_device_state` estaban aquÃ­ y en `eccsa_db.py`, y ya divergÃ­an. Ahora
  el worker delega en la capa de datos: una sola copia.
- **`register_presence_event` reintenta con el INSERT viejo** si falla el
  completo: si el cÃ³digo llega antes que la migraciÃ³n, se siguen registrando
  eventos en vez de dejar de generar asistencia en silencio.

### Agregado
- `asistencia_core.py`: la lÃ³gica de ventanas y veredictos, en funciones puras
  sin base de datos, para que sea verificable.
- `tests/`: 4 archivos de pruebas (clasificaciÃ³n de ventanas, orden y sellado
  del escÃ¡ner, cÃ¡lculo completo con base falsa, y que el `MERGE` no se
  desalinee). Suma 59 pruebas; la suite del panel sigue verde (136 en total).
- La vista de asistencias (en HUB) ahora muestra la esperada de verdad, la
  ventana, y el desglose por estado.

### Corregido en el deploy
- **`deploy/hotsync.sh` no copiaba `network_scanner.py`.** La lista de mÃ³dulos
  Python era explÃ­cita y el escÃ¡ner no estaba: el hotsync copiaba todo lo
  demÃ¡s, reiniciaba los procesos, reportaba Ã©xito, y el worker seguÃ­a con el
  cÃ³digo viejo en memoria (importado al arrancar). Un cambio en el escÃ¡ner se
  desplegaba "bien" y no hacÃ­a nada. Ahora copia tambiÃ©n `network_scanner.py` y
  `asistencia_core.py`, y la verificaciÃ³n por hash los incluye.

**Requiere la migraciÃ³n `0042_asistencia_precisa.sql`** (ya aplicada en
producciÃ³n; vive en el repo de HUB, que comparte la base).

## [1.2.2] - 2026-09-29

### Corregido
- **La tarjeta del menÃº era un cuadrado de 230px con 133px de aire muerto**
  (`panel/panel.css`): el shell trae `.module-card` con `aspect-ratio:1` y
  `max-height:230px` â€”el look cuadrado de Field, donde la tarjeta sÃ­ tiene para
  llenar ese altoâ€”, pero el contenido del panel (icono, tÃ­tulo y una lÃ­nea de
  descripciÃ³n) mide 97px. Medido con el CSS real: la tarjeta salÃ­a de
  **216.8Ã—216.8** en escritorio y el menÃº se veÃ­a ralo y descompuesto. Ahora
  `aspect-ratio:auto; max-height:none` y queda de **216.8Ã—130**, con el
  `min-height` del shell (objetivo tÃ¡ctil) intacto y sin recortes de texto.

  Es la Ãºnica excepciÃ³n declarada a la regla de "no se redefine nada del
  shell", y es deliberada: el CSS del shell estÃ¡ validado por hash y Field
  quiere sus tarjetas cuadradas, asÃ­ que el ajuste va en el CSS propio del
  panel, igual que Admon lo hizo en su `Dashboard.svelte` sin tocar
  `styles/app.css`. El orden importa (panel.css va despuÃ©s de shell.css) y
  hay una prueba que lo verifica sobre el CSS que de verdad se sirve.

  Medido a 390 / 820 / 1024 / 1366 / 1920 px: 2 Â· 3 Â· 4 Â· 5 columnas, tarjetas
  de 130px de alto, 0 de 5 recortadas. Antes: 230px de alto, 133px de holgaje.

### Agregado
- `test_71` cubre el override de la tarjeta y que quede **despuÃ©s** del shell
  en la cascada; `test_61` se afinÃ³ para que prohÃ­ba `aspect-ratio` en las
  reglas de `.actions` (que era el bug del cuadrado) y no en todo el archivo.

## [1.2.1] - 2026-09-28

RevisiÃ³n visual de la interfaz del panel (tambiÃ©n recoge el bump a 1.2.0,
que no habÃ­a tenido entrada en este archivo).

### Corregido
- **Botones de acciÃ³n mal dibujados** (`panel/panel.css`): eran cuadrados
  (relaciÃ³n de aspecto 1:1 con `height:100%`), y como la altura salÃ­a del
  ancho de la columna, en escritorio salÃ­an de ~200px y en la tabla de Apps
  levantaban cada fila ~100px. Ahora las tarjetas usan `display:grid` de
  **2 por fila** (uno solo ocupa la fila entera) y la tabla de Apps mantiene
  los botones **en lÃ­nea** con `flex-wrap:nowrap` + `min-width` en la celda.
  El alto mÃ­nimo sigue siendo `--tap` (44px), que es lo que pide el shell.
- **Los emoji salÃ­an vacÃ­os en producciÃ³n**: `python:3.11-slim` no trae
  ninguna fuente que pinte `ðŸ’¾ ðŸ—‘ï¸ ðŸ“‹ ðŸšª ðŸ“„`, asÃ­ que los botones aparecÃ­an
  como pÃ­ldoras de color sin nada dentro. `Dockerfile` instala
  `fonts-noto-color-emoji`.
- **Falta el botÃ³n de volver**: ahora todo mÃ³dulo que no es la home lleva un
  botÃ³n con texto (`â† Volver al panel`, sobreescribible con
  `page(back_href=â€¦, back_label=â€¦)`), y los logs vuelven a **Estado** en vez
  de saltar a la home (la flecha sola dentro del `<h2>` ya no existe).
- **SubtÃ­tulos rotos**: `esc()` escapaba por completo las etiquetas y
  mostraba el texto literal `datos en &lt;code&gt;â€¦&lt;/code&gt;`. `page()`
  ahora acepta un subconjunto de etiquetas seguro (`_SUB_TAGS` /
  `esc_sub()`) y se usa en Estado y Logs.
- **Home con descripciÃ³n duplicada**: se quitÃ³ `subtitle="elegÃ­ un mÃ³dulo"`
  (el mÃ³dulo ya lo dice en su descripciÃ³n).
- **Campos de texto y selects** de Apps/Config/Notificaciones: los inputs sin
  `class="input"` mostraban la caja blanca del navegador; el `select` de Tipo
  se cortaba (`SOLO`, `SECR`, `NÃšME`); el campo de prueba SMTP medÃ­a 190px
  fijos. Se sumÃ³ la clase `field` a los bloques `cfg-field` para que los
  labels usen el estilo del shell.
- **Badge "Este es el panel"** se estiraba a todo el ancho de la tarjeta y
  parecÃ­a botÃ³n (`.wcard > .badge{align-self:flex-start}`).
- **Bloques "no hay log"** usaban `.empty` (padding de 3rem) y encabezados en
  versalitas: ahora es una lÃ­nea compacta con `wcard-name`.
- El badge de la pestaÃ±a Estado decÃ­a `shell X Â· app Y`: `app_version` es la
  copia del shell (`ECCSA_SHELL_VERSION`), no la versiÃ³n del panel, y hacÃ­a
  parecer que el panel era una 1.10.x â†’ ahora dice `copia`.
- `static/changelog.json` estaba en 1.1.0 con `APP_VERSION` en 1.2.0 (el
  popup ðŸ“‹ nunca iba a saltar; lo valida `check.yml`).
- **El camino rebuild del deploy morÃ­a en "Sincronizar el clon canonico"**
  (`.github/workflows/deploy.yml`): git imprime su progreso en STDERR y
  `2>&1 | Out-Null` con `$ErrorActionPreference='Stop'` lo convierte en
  `NativeCommandError`, asÃ­ que el paso se caÃ­a aunque git saliera 0 y el
  rebuild quedaba skipeado. Los `git` de ese paso corren ahora con
  `EAP=Continue` y sin `2>&1` (el progreso queda en el log) y el cÃ³digo se
  captura a mano.
- **`deploy/build.ps1` no ejecutaba ni la primera lÃ­nea**: en la lÃ­nea 89
  decÃ­a `"...$name: no se puede leer..."` y PowerShell 5.1 lee `$name:` como
  una variable con scope (`$env:PATH`), que es un **error de parseo**: el
  proceso hijo morÃ­a antes de crear `build.log` y el deploy fallaba con un
  "el build no llego a escribir build.log" que no explicaba nada. Con `${name}`
  parsea limpio (verificado con el PowerShell del ServerVM). El paso del
  workflow ademÃ¡s espera hasta 60s por `build.log` y vuelca stdout/stderr del
  proceso hijo si no aparece.
- **El paso "Rebuild" seguÃ­a tirÃ¡ndose DESPUÃ‰S de que el build salÃ­a bien**
  (`.github/workflows/deploy.yml`): `docker inspect -f '{{.State.Health.Status}}'`
  revienta con *"map has no entry for key Health"* porque el Dockerfile no define
  `HEALTHCHECK` (build.ps1 valida la salud con `Invoke-WebRequest` a `/healthz`),
  y en PowerShell 5.1 ese STDERR se volvÃ­a `NativeCommandError` aunque estuviera
  redirigido con `2>$null`. El template ahora usa `{{if .State.Health}}`, el
  bloque corre con `EAP=Continue` (mismo truco que los `git` del paso de
  sincronizaciÃ³n) y se limpian/validan los strings antes de comparar imÃ¡genes.
- **La verificaciÃ³n "imagen nueva" nunca habÃ­a salido bien**: `docker inspect
  -f '{{.Image}}'` devuelve `sha256:<64 hex>` y `docker images --format
  '{{.ID}}'` solo los 12 primeros hex, asÃ­ que `$img.StartsWith(...)` daba
  *false* siempre y el paso se mataba con "el contenedor no quedo con la
  imagen nueva" aunque el contenedor acabara de recrearse con esa misma imagen.
  Se le quita el prefijo `sha256:` antes de comparar y el error ahora incluye
  los dos ids.
- **El paso quedaba en rojo aunque todos los checks pasaran**: el wrapper de
  `shell: powershell` de Actions cierra con `exit $LASTEXITCODE`, o sea que el
  cÃ³digo de salida del paso es el del Ãºltimo comando nativo, y
  `docker images â€¦ | Select-Object -First 1` cortaba el pipeline dejando
  `$LASTEXITCODE=-1` â†’ *exit code 1* justo despuÃ©s de imprimir "OK -
  contenedor recreado con la imagen recien construida". El array se arma sin
  pipelinar el `docker` y el paso termina con `exit 0` explÃ­cito cuando todos
  los checks pasaron.
- **`test_60` / `check.yml` en rojo: el panel corrÃ­a un shell que no existÃ­a**
  (`check_daily.py` exige `panel/shell.css` â‰¡ `shell/dist/shell.plain.css` y
  `ECCSA_SHELL_VERSION` â‰¡ `shell/VERSION`). El commit `d1edcec` propagÃ³ **solo
  los 3 archivos de la app** (la copia quedÃ³ en 1.10.1) y el fuente **nunca se
  commiteÃ³ en ECCSA-Shell**, que seguÃ­a en 1.10.0, igual que la copia
  vendorizada `shell/`. Se publicÃ³ **ECCSA-Shell 1.10.1** (los mismos 2 cambios
  en `src/body.css` + `VERSION` + `dist/` regenerado â€” el sha resultante
  `4e6ac2de301a` es byte a byte el de `panel/shell.css`, y `dist/BUILD.json`
  nuevo coincide con los shas que ya tenÃ­an field y AdmonApp) y se
  re-vendorizaron los 6 archivos de `shell/`. `check_daily` sale 0 y la suite
  queda en 76/76.

### Agregado
- `panel/views/apps.py`: helpers con `class="input"` y `sel-tipo` en el
  selector de tipo de valor.
- Pruebas `test_61`â€“`test_70` en `tests/test_panel.py` (acciones por fila,
  volver, subtÃ­tulos, badge sin estirar, select legible, fuentes de emoji,
  bloque de log compacto).

## [1.1.0] - 2026-09-27

### Nuevo
- **Adopta ECCSA-Shell 1.1.0** (`panel/shell.css` como variante sin build,
  generada por el shell; se lee de disco para poder actualizarla sin tocar
  Python).
- **Banner comÃºn**: estado de sincronizaciÃ³n, usuario, **oficina o remoto** y
  `v{app} Â· shell {versiÃ³n}`, con el markup de Field.
- **Barra de acciones estÃ¡ndar** (ðŸšª salir) y **badge de versiÃ³n** al pie.
- **Popup de novedades ðŸ“‹** con la misma regla que las apps Svelte: salta solo
  la primera vez de cada versiÃ³n.
- **VerificaciÃ³n automÃ¡tica diaria del shell** (`shell/tools/check_daily.py`),
  con el resultado visible en el panel.
- MigraciÃ³n de los 4 workers de Field (avisos, file_indexer, legends_cron,
  legends_audit) y de los 10 del HUB: **el ecosistema queda sin Streamlit**.
- Los 4 workers de Field tenÃ­an ficha de configuraciÃ³n en el panel.
- Interfaz optimizada para telÃ©fonos.
- Destinatarios de notificaciones con resumen visible por evento, y
  sub-pestaÃ±as de Telegram como en el HUB.
- El worker de PDFs genera las 5 remisiones (mÃ³dulo RM).

### Corregido
- **El banner mentÃ­a sobre la ubicaciÃ³n**: el panel resolvÃ­a la IP por
  `X-Real-IP`, que el nginx del ServerVM sobreescribe con el `$remote_addr` del
  proxy inmediato (la IP del puente de Docker, privada) â†’ **decÃ­a "Oficina"
  para todo el mundo**. Ahora usa la regla canÃ³nica del shell
  (`panel/lugar.py`): `X-Forwarded-For` (primera entrada) â†’ `X-Real-IP` â†’
  socket.
- El header del panel quedaba **tapado por el banner fijo**: `.wrap` no
  llevaba `padding-top`. Ahora usa `.shell-below-banner` del shell.
- Legends: la semana se calculaba en UTC y dejaba la puntuaciÃ³n semanal en 0.
- Hostname de `worker.ecc-sa.com.mx` (sin la "s" de mÃ¡s).
- `build.bat` pasa `--build-arg WITH_PLAYWRIGHT=1`.

### Cambiado
- El contenedor se levanta con `-p 8000:8000` y hay documentaciÃ³n de la
  migraciÃ³n completa (10/10 workers activos).
- El despliegue usa un script de build + runbook con el patrÃ³n compartido.

## [1.0.0]

VersiÃ³n inicial del panel de control de workers.

## Sin publicar

- **docs/TROUBLESHOOTING.md**: seis problemas reales con su causa y cÃ³mo
  verificarlos. El mÃ¡s importante es que **hay dos copias del backend y solo
  una corre** (`Field/api/`), lo que hizo que dos arreglos "desplegados" nunca
  llegaran a producciÃ³n. Incluye el flujo de vales/Go Vale, la plantilla de
  Telegram, las trampas de cascada de CSS y cÃ³mo correr consultas sin
  credenciales desde el host.
- **README.md**: la fila de `vales_worker` aclara que atrapa el folio y no el
  QR, y quÃ© pasa si el folio no se puede leer.

