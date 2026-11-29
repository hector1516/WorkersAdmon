"""
oxxogas_vales_automation.py
Módulo Playwright para autenticación PKCE y creación de vales QR en Go Vale.
Se ejecuta dentro del contenedor Docker (Python 3.11) con Playwright instalado.
"""
import json
import time
import re
import base64
import pymssql
from config_db import load_db_config

DB_CONFIG = load_db_config()

TENANT_ID = "45f029e7-17ac-4e1d-8fab-d91d0054de43"
CLIENT_ID = "633e24b6-cde8-430b-b483-03bf2e65bef8"
AUTHORITY = f"https://oxxogasciam.ciamlogin.com/{TENANT_ID}"
REDIRECT_URI = "https://govale-digital.oxxogas.com/home"
SCOPE = "openid profile offline_access"
SUBSCRIPTION_KEY = "7fa1c16aded241789bb79f17d7784a87"
API_BASE = "https://apis-services-ext.oxxogas.com/gaxops/govale/v1/GoVale"
INVOICES_BASE = "https://apis-ogw.oxxogas.com/gaxops/govale/invoices"
INVOICES_SUBSCRIPTION_KEY = "2475c773d11a469e951f47edaad3a1ee"


def get_db_connection():
    """
    Conexion propia (el resto de la app usa eccsa_db.get_connection).

    OJO: aquí NO se pasa `tds_version`. Estaba fijado a '7.4' y con la version de
    FreeTDS de la imagen eso revienta: `pymssql.connect(...)` responde
    "unrecognized tds version: 7.4" y este modulo no se ha podido conectar NUNCA
    (el worker govale_vouchers llevaba 237 errores seguidos, uno cada 5 minutos,
    desde su ultimo reinicio). Sin el parametro la negociacion normal conecta
    bien, que es lo que hacen todos los demas workers de la misma imagen.

    Verificado dentro del contenedor, contra la base de produccion:
        con tds_version='7.4' -> FALLA  (unrecognized tds version: 7.4)
        sin tds_version       -> OK     (ECCSA_Admon)
    """
    return pymssql.connect(
        server=DB_CONFIG['server'],
        user=DB_CONFIG['user'],
        password=DB_CONFIG['password'],
        database=DB_CONFIG['database'],
        port=int(DB_CONFIG.get('port', 1433))
    )


def get_govale_credentials():
    conn = get_db_connection()
    try:
        with conn.cursor(as_dict=True) as cur:
            user = ""
            pwd = ""
            cur.execute("SELECT Valor FROM HUB_Config WHERE Clave = 'govale_user'")
            r = cur.fetchone()
            if r and r['Valor']:
                user = r['Valor'].strip()
            cur.execute("SELECT Valor FROM HUB_Config WHERE Clave = 'govale_password'")
            r = cur.fetchone()
            if r and r['Valor']:
                pwd = r['Valor'].strip()
            return user, pwd
    finally:
        conn.close()


def marcar_progreso(solicitud_id, progreso, paso=None):
    """Anota el avance de la generación en HUB_SolicitudVales (lo lee Field).

    0 = en cola, 1..99 = generándose, 100 = listo. Nunca tumba la operación: si
    el UPDATE falla, la generación sigue igual.
    """
    try:
        import eccsa_db as db
        conn = db.get_connection()
        cur = conn.cursor()
        cur.execute(
            "UPDATE HUB_SolicitudVales "
            "SET Progreso = %s, PasoVale = %s, ProgresoFecha = GETDATE() "
            "WHERE Id = %s",
            (int(progreso), (paso or "")[:80], int(solicitud_id)))
        conn.commit()
    except Exception as e:
        print(f"[govale] no se pudo marcar progreso #{solicitud_id}: {str(e)[:80]}")


def _capturar_debug(page, nombre, timeout=5000):
    """
    Toma un screenshot de depuracion SIN poder tumbar la operacion.

    Antes estas capturas iban peladas (`page.screenshot(...)`) y la de despues de
    hacer clic en "Generar Vale" costo un vale real: se cuelga 30s (la pagina de
    resultado tarda), la excepcion sube y el vale ya creado en Go Vale se
    reportaba como fallido. Con el error, `generar_vale_sincrono` reverteda la
    solicitud a PENDIENTE y el worker (que solo mira APROBADO) se olvidaba de
    ella en silencio.

    5 segundos es suficiente para dejar el archivo y corto para que, si la
    pagina no responde, no arrastre al resto del proceso.
    """
    try:
        page.screenshot(path=f"/tmp/{nombre}.png", timeout=timeout)
        return True
    except Exception as e:
        print(f"[govale] sin captura {nombre} (no afecta): {str(e)[:90]}")
        return False


def _cerrar_playwright(browser, pw):
    """Suelta el navegador y el driver, sin poder tumbar nada.

    Si un `sync_playwright().start()` no se detiene, el PROCESO queda envenenado:
    el siguiente `start()` falla con "It looks like you are using Playwright Sync
    API inside the asyncio loop" y el worker no vuelve a funcionar hasta que lo
    reinicien. Le paso a `govale_vouchers_worker` el 2026-10-10: un `page.goto`
    expiro (estaba fuera del try) y desde ese ciclo el worker ya no pudo hacer
    login nunca mas, asi que los vales dejaron de sincronizarse.
    """
    try:
        if browser:
            browser.close()
    except Exception:
        pass
    try:
        if pw:
            pw.stop()
    except Exception:
        pass


def _navegar_inicial(page, url, timeout=45000):
    """Navega a la home de Go Vale sin depender de 'networkidle'.

    'networkidle' es fragil en el SPA: si una peticion de telemetria queda
    pendiente, el goto se cuelga hasta el timeout y tumba el ciclo. Se intenta
    primero igual que antes y, si expira, se cae a 'domcontentloaded' (el login
    de abajo ya espera cada selector con su propio timeout).
    """
    try:
        page.goto(url, wait_until="networkidle", timeout=timeout)
        return
    except Exception as e:
        print(f"[govale] networkidle fallo ({str(e)[:80]}); reintento con domcontentloaded")
    page.goto(url, wait_until="domcontentloaded", timeout=timeout)


def _esperar_dashboard(page, timeout=25000):
    """Espera a que el SPA de Go Vale termine el redirect de Microsoft.

    Sin esto la extraccion del token corre a mitad de navegacion ("Execution
    context was destroyed") y el SPA queda a medias: la navegacion siguiente a
    /vouchers/1 rebota al home y el formulario de Generar Vale nunca carga.
    """
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass
    for _ in range(4):
        try:
            if (page.query_selector('text=Saldo de mi cuenta')
                    or page.query_selector('text=Generar Vale')):
                return True
        except Exception:
            pass
        time.sleep(2)
    return False


def _abrir_formulario_generar_vale(page):
    """Lleva el SPA al formulario de Generar Vale.

    Cierra primero el aviso de "Estamos renovando nuestra plataforma": es un
    modal que tapa los botones. Luego hace click en el enlace/boton "Generar
    Vale" del home; si no aparece, navega directo a /vouchers/1. El que llama
    espera los selectores del formulario: no basta con el texto, porque el menu
    tambien dice "Generar Vale" y daba falso positivo.
    """
    for sel in ('button:has-text("Cerrar aviso")', 'text=Cerrar aviso',
                'button:has-text("Cerrar")'):
        try:
            b = page.query_selector(sel)
            if b and b.is_visible():
                b.click()
                print("[govale] aviso de plataforma cerrado")
                time.sleep(1)
                break
        except Exception:
            pass
    gen_link = page.query_selector('text=Generar Vale')
    if gen_link:
        try:
            gen_link.click()
        except Exception:
            pass
    else:
        try:
            page.goto("https://govale-digital.oxxogas.com/vouchers/1",
                      wait_until="domcontentloaded", timeout=60000)
        except Exception:
            pass
    time.sleep(3)


def _launch_browser_and_login(user, pwd):
    """Lanza Chromium, navega a Go Vale, intercepta tokens, completa login."""
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    browser = None
    try:
        browser = pw.chromium.launch(headless=True)
        from govale_sesion import sesion_guardada
        context = browser.new_context(
            ignore_https_errors=True, storage_state=sesion_guardada()
        )
        page = context.new_page()
    except Exception:
        # Si no se pudo ni abrir el navegador hay que soltar el driver igual.
        _cerrar_playwright(browser, pw)
        raise

    captured_tokens = {}

    def on_request(request):
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer ") and auth[7:]:
            captured_tokens['access_token'] = auth[7:]
            captured_tokens['url'] = request.url

    page.on("request", on_request)

    try:
        _navegar_inicial(page, "https://govale-digital.oxxogas.com/home")
    except Exception:
        # El goto es justo el punto que se cuelga: si falla, se suelta Playwright
        # para no envenenar el proceso antes de dejar subir el error.
        _cerrar_playwright(browser, pw)
        raise
    time.sleep(3)

    try:
        # 1. Click en "Ingresa" para abrir el formulario de login
        try:
            ingresa_btn = page.query_selector('button:has-text("Ingresa")')
            if ingresa_btn and ingresa_btn.is_visible():
                ingresa_btn.click()
                print("[govale] Click en botón 'Ingresa'")
                time.sleep(3)
        except Exception as e:
            print(f"[govale] No se encontró botón Ingresa: {e}")

        # 2. Esperar campo de email - probar múltiples selectores
        azure_selectors = [
            'input[name="username"]',           # Angular (Go Vale)
            'input[formcontrolname="email"]',    # Angular
            'input[name="loginfmt"]',            # Azure AD estándar
            'input[type="email"]',               # Genérico
            '#i0116',                            # Microsoft login input
            'input[placeholder*="mail"]',        # Placeholder
            'input[aria-label*="mail"]',
        ]

        email_filled = False
        for sel in azure_selectors:
            try:
                page.wait_for_selector(sel, timeout=5000)
                page.fill(sel, user)
                email_filled = True
                print(f"[govale] Email llenado con selector: {sel}")
                break
            except Exception:
                continue

        if not email_filled:
            # Sin campo de correo puede ser que YA haya sesión guardada. Antes
            # se rendía aquí y se perdía el vale; ahora, si está dentro, se
            # sigue al dashboard (que es donde se guarda la sesión y se saca
            # el token). Si de verdad pide credenciales, se rinde como antes.
            try:
                from govale_sesion import valida as _valida
            except Exception:
                _valida = lambda _p: False
            if _valida(page):
                print("[govale] Sesión guardada válida: no hace falta login")
            else:
                # Inspeccionar qué hay en la página
                all_inputs = page.query_selector_all('input')
                print(f"[govale] No se encontró email. Inputs en página: {len(all_inputs)}")
                for inp in all_inputs:
                    print(f"  input: type={inp.get_attribute('type')} placeholder={inp.get_attribute('placeholder')} name={inp.get_attribute('name')} id={inp.get_attribute('id')}")
                # Tomar screenshot para debug
                _capturar_debug(page, "govale_debug")
                print("[govale] Screenshot guardado en /tmp/govale_debug.png")
                return browser, context, page, captured_tokens, pw

        # Click en "Siguiente" / "Next" / "Continue"
        next_selectors = [
            'button:has-text("Siguiente")',
            'button:has-text("Next")',
            'button:has-text("Continue")',
            'button:has-text("Continuar")',
            '#idSIButton9',                      # Microsoft "Next" button
            'input[type="submit"]',
        ]
        for sel in next_selectors:
            try:
                btn = page.query_selector(sel)
                if btn and btn.is_visible():
                    btn.click()
                    print(f"[govale] Click next con selector: {sel}")
                    break
            except Exception:
                continue

        time.sleep(3)

        # Campo de contraseña
        pwd_selectors = [
            'input[name="password"]',           # Angular (Go Vale)
            'input[name="passwd"]',             # Azure AD estándar
            'input[type="password"]',           # Genérico
            'input[formcontrolname="password"]', # Angular
            '#i0118',                            # Microsoft password input
            'input[placeholder*="contraseña"]',
            'input[placeholder*="assword"]',
        ]

        pwd_filled = False
        for sel in pwd_selectors:
            try:
                page.wait_for_selector(sel, timeout=10000)
                page.fill(sel, pwd)
                pwd_filled = True
                print(f"[govale] Password llenado con selector: {sel}")
                break
            except Exception:
                continue

        if pwd_filled:
            # Click en "Sign in" / "Iniciar"
            submit_selectors = [
                'button:has-text("Sign in")',
                'button:has-text("Iniciar sesión")',
                'button:has-text("Iniciar")',
                'button:has-text("Ingresar")',
                'button:has-text("Entrar")',
                '#idSIButton9',                   # Microsoft "Sign in" button
                'input[type="submit"]',
                'button[type="submit"]',
            ]
            for sel in submit_selectors:
                try:
                    btn = page.query_selector(sel)
                    if btn and btn.is_visible():
                        btn.click()
                        print(f"[govale] Click submit con selector: {sel}")
                        break
                except Exception:
                    continue
        else:
            _capturar_debug(page, "govale_debug_pwd")
            print("[govale] No se encontró campo de password. Screenshot guardado.")

        time.sleep(5)

        # Manejar "Stay signed in?" prompt de Microsoft
        kmsi_selectors = [
            '#idSIButton9',          # "Yes" button (Stay signed in)
            'button:has-text("Yes")',
            'button:has-text("Sí")',
            '#KmsiCheckboxField',    # Checkbox "Don't show this again"
        ]
        for sel in kmsi_selectors:
            try:
                btn = page.query_selector(sel)
                if btn and btn.is_visible():
                    btn.click()
                    print(f"[govale] Click 'Stay signed in' con selector: {sel}")
                    break
            except Exception:
                continue

        # Esperar a que el SPA termine el redirect de Microsoft y cargue el
        # dashboard (ver docstring de _esperar_dashboard).
        print("[govale] Esperando carga del dashboard...")
        _esperar_dashboard(page)
        # Guardar la sesión: el sincronizador la reusa y no vuelve a
        # pelear con el login de Entra en cada corrida.
        try:
            from govale_sesion import guardar as _guardar_sesion
            if _guardar_sesion(context):
                print("[govale] Sesión guardada para la próxima")
        except Exception:
            pass

        # Extraer token de sessionStorage (MSAL lo guarda ahí). Puede fallar si
        # el SPA todavia esta navegando: se reintenta en vez de rendirse.
        token_extracted = None
        for _ in range(3):
            try:
                token_extracted = page.evaluate("""() => {
                    for (let i = 0; i < sessionStorage.length; i++) {
                        const key = sessionStorage.key(i);
                        if (key.includes('accesstoken') && key.includes('.default')) {
                            try {
                                const val = JSON.parse(sessionStorage.getItem(key));
                                if (val && val.secret) return val.secret;
                            } catch(e) {}
                        }
                    }
                    // Fallback: buscar cualquier accesstoken con scope de Go Vale
                    for (let i = 0; i < sessionStorage.length; i++) {
                        const key = sessionStorage.key(i);
                        if (key.includes('accesstoken') && key.includes('633e24b6')) {
                            try {
                                const val = JSON.parse(sessionStorage.getItem(key));
                                if (val && val.secret) return val.secret;
                            } catch(e) {}
                        }
                    }
                    return null;
                }""")
            except Exception as e:
                print(f"[govale] token evaluate fallo, reintento: {str(e)[:80]}")
                token_extracted = None
            if token_extracted:
                break
            time.sleep(2)

        if token_extracted:
            captured_tokens['access_token'] = token_extracted
            print("[govale] Token extraído de sessionStorage")
        else:
            print("[govale] No se encontró token en sessionStorage")
            print("[govale] Último URL:", page.url)
    except Exception as e:
        print(f"[govale] Excepción en login: {e}")

    return browser, context, page, captured_tokens, pw


def login_and_get_token(user=None, pwd=None):
    """Login completo vía Playwright, devuelve access_token."""
    if not user or not pwd:
        user, pwd = get_govale_credentials()
    if not user or not pwd:
        return None

    browser, context, page, tokens, pw = _launch_browser_and_login(user, pwd)
    try:
        return tokens.get('access_token')
    finally:
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


def _avisar_vale_generado(sol, folio_oxxogas):
    """Encola el aviso push de "tu vale ya está" para quien lo pidió.

    `sol` es la fila normalizada de HUB_SolicitudVales que ya se leyó al
    empezar (IDSOLICITANTE, DESCRIPCION, PLACA, SOLICITANTE).

    Se escribe en HUB_AvisosCola con App='field' y lo manda el despachador
    central, no este worker: el aviso tiene que salir por el mismo camino que
    los demás (horario laboral, resumen, log único). Además, si se mandara
    desde aquí, el push saldría con las claves de este worker y no con las que
    el usuario tiene suscritas.

    Se manda aunque el solicitante sea el mismo que pidió el vale: aquí el
    "solicitante" es quien lo pidió, y lo que se le avisa es que YA SE PUEDE
    pagar, que es exactamente lo que estaba esperando.
    """
    import eccsa_db as db
    id_usuario = sol.get('IDSOLICITANTE')
    if not id_usuario:
        return False
    descripcion = (sol.get('DESCRIPCION') or '').strip()
    quien = (sol.get('SOLICITANTE') or '').strip()
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO HUB_AvisosCola "
                "(App, Tipo, IdUsuario, Estado, EsResumen, Titulo, Mensaje, Url, Creado) "
                "VALUES (%s, %s, %s, 'PENDIENTE', 0, %s, %s, %s, GETDATE())",
                ('field', 'VALE_GENERADO', int(id_usuario),
                 'Tu vale de gasolina está listo',
                 (f"{descripcion or 'Vale de gasolina'} · folio {folio_oxxogas}. "
                  f"Ya puedes pagarlo en OxxoGas con el QR.").strip()[:1000],
                 '/vales'),
            )
        conn.commit()
    except Exception as exc:
        # El índice único es (IdUsuario, Tipo, Creado): dos inserts del mismo
        # usuario en el mismo segundo son el MISMO aviso, no dos.
        texto = str(exc).lower()
        if 'duplicate' in texto or '2627' in texto:
            return True
        raise
    print(f"[govale] aviso encolado para el usuario {id_usuario}"
          f"{' (' + quien + ')' if quien else ''}", flush=True)
    _avisar_whatsapp_vale(sol, folio_oxxogas, conn)
    return True


def _avisar_whatsapp_vale(sol, folio, conn=None):
    """
    Avisa por WhatsApp al solicitante que su vale ya se puede usar.

    Es un extra del aviso push: si el usuario no tiene WhatsApp registrado o
    el canal está apagado, no pasa nada y el push sigue su camino.
    """
    try:
        import canales
        if not canales.activo('whatsapp'):
            return False
        conexion = conn
        if conexion is None:
            import eccsa_db as db
            conexion = db.get_connection()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 Telefono FROM HUB_UsuariosWhatsapp "
                "WHERE IdUsuario = %s AND Activo = 1", (int(sol.get('IDSOLICITANTE')),))
            fila = cur.fetchone()
        telefono = str((fila or {}).get('Telefono') or '').strip()
        if not telefono:
            return False
        from openwa_client import enviar_texto, normalizar_chat_id
        descripcion = (sol.get('DESCRIPCION') or '').strip() or 'gasolina'
        texto = (f"¡Listo! Tu vale {folio} para {descripcion} ya se puede usar "
                 "en OxxoGas.\n"
                 "Abre Field para ver el QR: https://field.ecc-sa.com.mx/vales")
        ok, detalle = enviar_texto(normalizar_chat_id(telefono), texto)
        if ok:
            print(f"[govale] WhatsApp del vale {folio} enviado", flush=True)
        else:
            print(f"[govale] no se pudo avisar por WhatsApp: {detalle}", flush=True)
        return ok
    except Exception as exc:
        print(f"[govale] WhatsApp del vale {folio} falló: {exc}", flush=True)
        return False


def _llenar_campo(page, etiquetas, valor, max_ancestros=4):
    """Llena un input buscando por placeholder/aria-label o etiqueta en ancestros.

    Mas robusto que mirar solo parentElement.textContent: prueba varias
    estrategias y VERIFICA que el valor quedo escrito (input_value()).
    Retorna True si lo lleno.
    """
    etiquetas = [e.lower() for e in etiquetas]
    val = str(valor)
    try:
        inputs = page.query_selector_all('input')
    except Exception:
        return False
    for inp in inputs:
        try:
            if not inp.is_visible() or inp.is_disabled():
                continue
        except Exception:
            continue
        ph = (inp.get_attribute('placeholder') or '').lower()
        al = (inp.get_attribute('aria-label') or '').lower()
        if any(e in ph or e in al for e in etiquetas):
            try:
                inp.click()
                time.sleep(0.3)
                inp.fill(val)
                if inp.input_value() == val:
                    return True
            except Exception:
                pass
            continue
        try:
            ctx = inp.evaluate(
                "(e, n) => { let cur = e; for (let i = 0; i < n && cur; i++) { cur = cur.parentElement; } return cur ? cur.textContent.toLowerCase() : ''; }",
                max_ancestros)
        except Exception:
            ctx = ''
        if any(e in ctx for e in etiquetas):
            try:
                inp.click()
                time.sleep(0.3)
                inp.fill(val)
                if inp.input_value() == val:
                    return True
            except Exception:
                pass
    return False


def _monto_permitido_de(valor_crudo, por_defecto=500.0):
    """El monto autorizado, leído de HUB_Config (`vales_monto_fijo`).

    La empresa solo autoriza vales por ese monto. Si la clave falta o está
    mal escrita, se usa 500: es más seguro rechazar de más que emitir de más.
    """
    try:
        return float(str(valor_crudo).replace(",", ".").strip())
    except (TypeError, ValueError):
        return por_defecto


def _monto_coincide(emitido, pedido, tolerancia=0.01):
    """True solo si lo emitido es exactamente lo pedido (dentro de un centavo)."""
    try:
        return abs(float(emitido) - float(pedido)) <= tolerancia
    except (TypeError, ValueError):
        return False


def _leer_monto_emitido(texto, folio):
    """Del listado de Go Vale saca el 'Importe original' del vale con ese folio.

    Es la ÚNICA prueba de lo que de verdad se emitió: MontoUnit es lo pedido.
    Devuelve None si el folio no aparece con importe legible.
    """
    import re as _re
    patron = _re.compile(
        r'(\d{6,15})\s*\n\s*\d{1,2}/\d{1,2}/\d{2,4}\s*\n\s*'
        r'Importe original\s*\n?\s*\$?\s*([\d,]+\.\d{2})',
        _re.IGNORECASE)
    for f, monto in patron.findall(texto or ''):
        if str(f) == str(folio):
            try:
                return float(monto.replace(',', ''))
            except ValueError:
                return None
    return None


def crear_vale(solicitud_id, user=None, pwd=None):
    """Crea un vale navegando la UI de Go Vale con Playwright (Angular Material).
    Usa la tabla de mapeo HUB_OxxoGas_Mapeo para empresa/contacto.
    Retorna dict con resultado o error."""
    import eccsa_db as db
    
    if not user or not pwd:
        user, pwd = get_govale_credentials()
    if not user or not pwd:
        return {'error': 'No hay credenciales de Go Vale configuradas.'}

    # Obtener datos de la solicitud
    conn = db.get_connection()
    try:
        with conn.cursor(as_dict=True) as cur:
            cur.execute("""
                SELECT s.Id, s.IdSolicitante, s.Placa, s.Descripcion, s.Cantidad, s.MontoUnit,
                       u.Nombre AS Solicitante, a.Id AS IdAutomovil, s.Estatus
                FROM HUB_SolicitudVales s
                LEFT JOIN HUB_Users u ON s.IdSolicitante = u.Id
                LEFT JOIN HUB_Automoviles a ON a.Placas = s.Placa
                WHERE s.Id = %s
            """, (solicitud_id,))
            row = cur.fetchone()
            if not row:
                return {'error': 'Solicitud no encontrada'}
            # Normalizar keys a mayúsculas
            sol = {k.upper(): v for k, v in row.items()}
            if sol['ESTATUS'] != 'APROBADO':
                return {'error': f"Solicitud no está aprobada (estatus: {sol['ESTATUS']})"}
    finally:
        conn.close()

# Obtener mapeo por usuario (el mapeo es Usuario → Contacto, sin placa)
    mapeo_raw = db.get_oxxogas_mapeo_by_usuario(sol['IDSOLICITANTE'])
    if not mapeo_raw:
        return {'error': f'No hay mapeo OxxoGas para el usuario {sol["SOLICITANTE"]}. Configúrelo en Admin Vales QR > Mapeo OxxoGas.'}
    
    # Normalizar keys a mayúsculas
    mapeo = {k.upper(): v for k, v in mapeo_raw.items()}
    
    # Empresa es fija en Go Vale, no se mapea
    # La key viene como CONTACTOOXXOGAS (sin underscore)
    contacto_nombre = mapeo.get('CONTACTOOXXOGAS')
    if not contacto_nombre:
        print(f"[govale] Keys disponibles: {list(mapeo.keys())}")
        return {'error': 'No se encontró ContactoOxxoGas en mapeo'}
    
    # El concepto ya no lleva SIEMPRE descripción: desde el 2026-10-06 la app
    # Field pide solo el vehículo (la empresa, el servicio y los kilómetros se
    # llenan al registrar el ticket) y guarda la descripción genérica
    # "Vale de gasolina". Se arma igual por si viene vacía o nula, en vez de
    # dejar un "Vale QR - PLACA - " con guion colgando o un "None" en Go Vale.
    descripcion_vale = (sol.get('DESCRIPCION') or '').strip()
    concepto = f"Vale QR - {sol['PLACA']}"
    if descripcion_vale:
        concepto += f" - {descripcion_vale}"
    monto = float(sol['MONTOUNIT'])
    cantidad = int(sol['CANTIDAD'])

    # POLÍTICA DE LA EMPRESA: solo se autorizan vales por el monto fijo
    # (`vales_monto_fijo`, 500 por defecto). Se rechaza aquí, antes de abrir
    # el navegador, para que una cifra distinta nunca llegue al formulario.
    try:
        conn_cfg = db.get_connection()
        with conn_cfg.cursor() as cur_cfg:
            cur_cfg.execute("SELECT Valor FROM HUB_Config WHERE Clave = 'vales_monto_fijo'")
            fila_cfg = cur_cfg.fetchone()
        conn_cfg.close()
        crudo = fila_cfg[0] if fila_cfg else None
    except Exception:
        crudo = None
    monto_permitido = _monto_permitido_de(crudo)
    if not _monto_coincide(monto, monto_permitido):
        return {'error': (f'El monto pedido (${monto:,.2f}) no está autorizado: '
                          f'solo se generan vales de ${monto_permitido:,.0f}.'),
                'reintentable': False, 'motivo': 'MONTO_NO_PERMITIDO'}

    browser, context, page, tokens, pw = _launch_browser_and_login(user, pwd)
    # Marca si YA se hizo click en "Generar Vale". Decide si un fallo es seguro
    # de reintentar (nunca se llego a generar) o no (pudo crearse a medias).
    click_generar = False
    try:
        if 'govale-digital.oxxogas.com' not in page.url:
            return {'error': 'No se pudo iniciar sesión en Go Vale.', 'reintentable': True}
        print("[govale] Login OK, navegando a Generar Vale...")
        marcar_progreso(solicitud_id, 20, "Iniciando sesión en Go Vale…")

        # Llevar el SPA al formulario y ESPERAR sus selectores. Mirar solo el
        # texto "Generar Vale" daba falso positivo: tambien esta en el menu, y
        # se seguia con el formulario a medias.
        _abrir_formulario_generar_vale(page)
        try:
            page.wait_for_selector('.mat-mdc-select-trigger', timeout=30000)
        except Exception:
            _capturar_debug(page, "govale_form_fail")
            return {'error': 'UI de Go Vale cambio: no aparecio el formulario (mat-select). Revisar selectores.',
                    'reintentable': True}
        marcar_progreso(solicitud_id, 45, "Abriendo el formulario…")

        # 1. Seleccionar empresa (primer mat-select, obligatorio aunque sea fija)
        triggers = page.query_selector_all('.mat-mdc-select-trigger')
        if triggers:
            triggers[0].click()
            time.sleep(2)
            options = page.query_selector_all('mat-option')
            if options:
                options[0].click()
                time.sleep(3)
                print(f"[govale] Empresa seleccionada: {options[0].inner_text().strip()}")

        # 2. Seleccionar contacto (segundo mat-select) - re-queryear después de empresa
        triggers2 = page.query_selector_all('.mat-mdc-select-trigger')
        if len(triggers2) > 1:
            triggers2[1].click()
            time.sleep(2)
            contact_options = page.query_selector_all('mat-option')
            selected_contact = False
            for opt in contact_options:
                opt_text = opt.inner_text().strip().upper()
                if contacto_nombre.upper() in opt_text:
                    opt.click()
                    time.sleep(2)
                    print(f"[govale] Contacto seleccionado: {opt.inner_text().strip()}")
                    selected_contact = True
                    break
            if not selected_contact and contact_options:
                contact_options[0].click()
                time.sleep(2)
                print(f"[govale] Contacto no encontrado, usando primero: {contact_options[0].inner_text().strip()}")
        else:
            print(f"[govale] WARNING: Solo {len(triggers2)} mat-selects, contacto no disponible")
            _capturar_debug(page, "govale_debug_triggers")

        # 3. Importe y cantidad por su CONTROL EXACTO, con blur y relectura.
        #
        # AQUÍ SE EMITIERON UN VALE POR $5,709 (todo el saldo) Y NUEVE POR
        # $615. El formulario es Angular y confirma el valor al salir del
        # campo: escribir sin blur dejaba el modelo con su valor por defecto,
        # que es el saldo disponible (y la cantidad máxima, 9). El control
        # anterior solo comparaba input_value(), o sea el texto del campo, que
        # sí mostraba lo escrito. Por eso ahora se escribe por formcontrolname,
        # se dispara input/change + blur, y se vuelve a leer antes de enviar.
        monto_txt = int(monto) if abs(monto - int(monto)) < 0.005 else f"{monto:.2f}"

        def _escribir_control(nombre, valor):
            campo = page.query_selector(f'input[formcontrolname="{nombre}"]')
            if not campo or campo.is_disabled():
                return False
            campo.click()
            campo.fill('')
            campo.fill(str(valor))
            page.evaluate("""(el) => {
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.blur();
            }""", campo)
            time.sleep(0.8)
            return (campo.input_value() or '').strip() == str(valor)

        if not _escribir_control('totalVoucher', monto_txt):
            _capturar_debug(page, "govale_importe_vacio")
            marcar_progreso(solicitud_id, 60,
                            f"No se pudo escribir el importe de ${monto:,.2f}")
            return {'error': ('No se pudo escribir el importe en el formulario de Go Vale; '
                              'se detuvo antes de generar para no emitir un monto por defecto.'),
                    'reintentable': True, 'motivo': 'MONTO_NO_ESCRITO'}
        print(f"[govale] Importe: ${monto}")

        if not _escribir_control('quantity', int(cantidad)):
            _capturar_debug(page, "govale_cantidad_vacia")
            marcar_progreso(solicitud_id, 60,
                            f"No se pudo escribir la cantidad ({cantidad})")
            return {'error': ('No se pudo escribir la cantidad de vales; se detuvo antes '
                              'de generar (el formulario usaría su máximo, que es 9).'),
                    'reintentable': True, 'motivo': 'CANTIDAD_NO_ESCRITA'}
        print(f"[govale] Cantidad: {cantidad}")

        # 5. Concepto, también por su control exacto.
        #
        # AQUÍ SE PERDÍAN LOS VALORES: el buscador viejo probaba los inputs uno
        # por uno y escribía el concepto en el campo del importe (todos
        # comparten el texto del formulario como "ancestro"). Al no coincidir,
        # seguía, pero ya había dejado el importe con basura: Angular lo
        # reiniciaba a su valor por defecto ($615 × 8, o sea casi todo el
        # saldo). El chequeo previo lo detectaba y abortaba la generación.
        if _escribir_control('concept', concepto[:100]):
            print(f"[govale] Concepto: {concepto[:50]}")
        else:
            print('[govale] WARNING: no se pudo llenar Concepto (no es obligatorio)')
        time.sleep(0.5)

        marcar_progreso(solicitud_id, 65, "Llenando los datos...")

        # Última comprobación ANTES del clic: si Angular revirtió los valores
        # al perder el foco, no se genera nada.
        final_imp = page.query_selector('input[formcontrolname="totalVoucher"]')
        final_can = page.query_selector('input[formcontrolname="quantity"]')
        imp_leido = (final_imp.input_value() or '').strip() if final_imp else ''
        can_leido = (final_can.input_value() or '').strip() if final_can else ''
        if imp_leido != str(monto_txt) or can_leido != str(int(cantidad)):
            _capturar_debug(page, "govale_valores_revertidos")
            marcar_progreso(solicitud_id, 60, "El formulario no conservó el importe")
            return {'error': (f'El formulario de Go Vale no conservó los valores '
                              f'(importe {imp_leido!r}, cantidad {can_leido!r}); '
                              'no se generó nada.'),
                    'reintentable': True, 'motivo': 'FORMULARIO_NO_CONSERVO'}
        print(f"[govale] Formulario verificado: ${imp_leido} x {can_leido}")

        # 5. Click "Generar Vale"
        gen_btn = page.query_selector('button:has-text("Generar Vale")')
        if gen_btn and not gen_btn.is_disabled():
            click_generar = True
            marcar_progreso(solicitud_id, 85, "Generando el vale…")
            gen_btn.click()
            time.sleep(5)
            print("[govale] Click en Generar Vale")
            marcar_progreso(solicitud_id, 95, "Confirmando el folio…")
        else:
            return {'error': 'Boton Generar Vale deshabilitado (campos incompletos o UI cambio).', 'reintentable': True}

        # 7. Verificar resultado y extraer folio/QR
        _capturar_debug(page, "govale_result")
        body_text = page.query_selector('body').inner_text() if page.query_selector('body') else ''
        page_url = page.url

        folio_oxxogas = ''
        qr_code = ''
        qr_url = ''

        # Verificacion: si la pagina sigue mostrando el dashboard
        # con 0 Vales Activos, el click no funciono.
        # IMPORTANTE: folio_oxxogas debe estar definido ANTES de este bloque.
        vale_activos_cero = False
        if 'Vales Activos' in body_text:
            import re as _re
            _va = _re.search(r'(\d+)\s*Vales Activos', body_text)
            if _va and int(_va.group(1)) == 0:
                print('[govale] 0 Vales Activos. El vale NO se genero.')
                vale_activos_cero = True

        # Extraer el folio. La pagina de resultado es el LISTADO de vales, no
        # una confirmacion: cada fila trae el folio en grande y debajo la
        # fecha, y arriba hay un menu con "Vales", "Facturas", "Filtros"...
        #
        # El patron anterior era r'(Vale|Folio|#)[\s:]*([A-Z0-9\-]{6,})' sobre
        # TODO el texto, asi que cogia la primera palabra de 6+ letras que
        # siguiera a "Vale" en el menu. Por eso se guardaba "Filtros" como si
        # fuera el folio: el vale si se creaba, pero el dato quedaba basura.
        #
        # Ahora se ancla a la estructura real de la fila: un numero de 6-15
        # digitos seguido de una fecha dd/mm/aaaa. Si eso no aparece, se
        # descarta antes que devolver cualquier cosa.
        import re
        FOLIO_POR_FECHA = re.compile(r'(\d{6,15})\s*\n\s*\d{1,2}/\d{1,2}/\d{2,4}')
        m = FOLIO_POR_FECHA.search(body_text)
        if m:
            folio_oxxogas = m.group(1)
        # Sin fallback: si el regex no matchea, el vale NO se genero.
        # El fallback anterior capturaba el numero de referencia del cliente
        # (VD003526) como si fuera un folio de vale, generando falsos positivos.
        if not folio_oxxogas:
            print('[govale] NO se pudo extraer el folio del listado; '
                  'el vale puede haberse creado pero no se puede referenciar')

        # Importe REAL del vale: el listado trae "Importe original". Es la
        # única prueba de lo que de verdad se emitió; MontoUnit es lo pedido.
        # Aquí se detectó el vale de $5,709: la app lo daba por bueno con $500.
        monto_emitido = None
        if folio_oxxogas:
            monto_emitido = _leer_monto_emitido(body_text, folio_oxxogas)
            if monto_emitido is None:
                print('[govale] no se pudo leer el importe del vale en el listado')
            elif not _monto_coincide(monto_emitido, monto):
                # El vale existe con otro importe: se registra TAL CUAL y se
                # marca para revisión. NO se reintenta: ya hay un vale emitido
                # y reintentar cobraría dos veces.
                _capturar_debug(page, "govale_monto_distinto")
                try:
                    conn_m = db.get_connection()
                    with conn_m.cursor() as cur_m:
                        cur_m.execute("""
                            UPDATE HUB_SolicitudVales
                            SET Estatus = 'GENERADO', IdValeGoVale = %s,
                                CodigoQR = %s, MontoEmitido = %s,
                                MotivoCodigo = 'MONTO_EMITIDO_DISTINTO',
                                Motivo = %s, FechaAprobado = GETDATE()
                            WHERE Id = %s
                        """, (folio_oxxogas, folio_oxxogas, monto_emitido,
                              (f'El vale salió por ${monto_emitido:,.2f} y se pidió '
                               f'${monto:,.2f}. Revisar en Go Vale.')[:200],
                              solicitud_id))
                    conn_m.commit()
                    conn_m.close()
                except Exception as exc:
                    print(f"[govale] no se pudo registrar el monto emitido: {exc}")
                marcar_progreso(solicitud_id, 95,
                                f"El vale salió por ${monto_emitido:,.2f}")
                return {'error': (f'El vale se emitió por ${monto_emitido:,.2f} y se '
                                  f'pidió ${monto:,.2f}. Revisar en Go Vale antes de usarlo.'),
                        'reintentable': False, 'motivo': 'MONTO_EMITIDO_DISTINTO',
                        'monto_emitido': monto_emitido,
                        'folio_oxxogas': folio_oxxogas}

        # Buscar QR en la página. OJO: el listado NO muestra el QR (sale al
        # reenviar o en el detalle), asi que aqui casi nunca habra uno. Por eso
        # abajo ya no se marca GENERADO solo por esto.
        qr_img = page.query_selector('img[src*="data:image"], img[alt*="QR"], img[src*="qr"]')
        if qr_img:
            qr_src = qr_img.get_attribute('src')
            if qr_src and qr_src.startswith('data:image'):
                qr_code = qr_src.split(',')[1] if ',' in qr_src else qr_src
                qr_url = qr_src
            elif qr_src:
                qr_url = qr_src

        # El FOLIO del listado es la prueba de que el vale existe: si lo
        # extrajimos, la generación fue exitosa aunque el texto no traiga la
        # palabra "generado" (el listado de Go Vale no la trae). Antes esto se
        # ignoraba y vales YA creados se reportaban como fallidos y se revertían
        # a PENDIENTE, dejando la barra de progreso trabada y sin avisar por
        # Telegram.
        success = bool(folio_oxxogas) and not vale_activos_cero
        if not success:
            print('[govale] No se extrajo folio del listado. El vale NO se genero.')

        if success and folio_oxxogas:
            # Guardar en BD con todos los datos.
            #
            # El folio es lo que hace falta: identifica el vale en Go Vale. Sin
            # el, la app no puede referenciarlo y el worker no puede distinguir
            # este vale de uno nuevo. El QR, en cambio, NO sale de esta pagina
            # (el listado no lo muestra), asi que suele quedar vacio.
            #
            # Antes se ponia GENERADO igual y se imprimia "generado
            # exitosamente" con qr=no. Como el worker solo reintenta los
            # APROBADO sin QR, el vale se quedaba GENERADO para siempre y nadie
            # se enteraba: era un fallo silencioso.
            #
            # Ahora: si hay folio, el vale existe y queda GENERADO. Si NO hay
            # folio, se deja en APROBADO para que el worker lo reintente, y se
            # avisa en el log, porque sin folio no se sabe si se duplico.
            # El folio es el código que el usuario escanea en la estación: si
            # el listado no trajo un QR aparte, se guarda el folio. Antes se
            # guardaba vacío y la app no mostraba el vale.
            codigo = qr_code or folio_oxxogas
            est = 'GENERADO' if folio_oxxogas else 'APROBADO'
            conn = db.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE HUB_SolicitudVales
                        SET Estatus = %s,
                            IdValeGoVale = %s,
                            CodigoQR = %s,
                            UrlQR = %s,
                            MontoEmitido = %s,
                            Motivo = NULL,
                            MotivoCodigo = NULL,
                            FechaAprobado = GETDATE()
                        WHERE Id = %s
                    """, (est, folio_oxxogas,
                          codigo[:2000] if codigo else '', qr_url[:500] if qr_url else '',
                          monto_emitido if monto_emitido is not None else monto,
                          solicitud_id))
                    conn.commit()
                    print(f"[govale] BD actualizada: {est} folio={folio_oxxogas or '(sin folio)'}, "
                          f"qr={'sí' if qr_code else 'no (el listado de Go Vale no lo muestra)'}")
                    if folio_oxxogas:
                        marcar_progreso(solicitud_id, 100, "Vale generado")
            finally:
                conn.close()

            # Aviso push a QUIEN PEDIÓ el vale (App='field'): el técnico que lo
            # pidió desde el celular es quien necesita enterarse de que ya tiene
            # QR, y es el único al que le interesa.
            #
            # Va por la cola del despachador y no directo: así respeta el
            # horario laboral y queda en el log único de avisos. Y solo si de
            # verdad hay vale: si Go Vale lo creó pero no se pudo leer el folio,
            # el vale sigue APROBADO y se va a reintentar, así que todavía no
            # hay nada que entregar.
            if folio_oxxogas and sol.get('IDSOLICITANTE'):
                try:
                    _avisar_vale_generado(sol, folio_oxxogas)
                except Exception as exc:
                    print(f"[govale] no se pudo avisar el vale: {exc}")

            return {'success': True, 'data': {
                'message': ('Vale generado exitosamente' if folio_oxxogas
                            else 'Vale creado en Go Vale pero NO se pudo leer el folio; '
                                 'queda APROBADO para reintentar'),
                'folio_oxxogas': folio_oxxogas,
                'monto_emitido': monto_emitido,
                'qr_code': qr_code,
                'qr_url': qr_url,
                'empresa': 'ECCSA',  # empresa fija
                'contacto': contacto_nombre
            }}

        # A partir de aqui YA se hizo click en Generar Vale: si el resultado no
        # se pudo confirmar, reintentar a ciegas puede cobrar dos veces. Estos
        # errores NO son "reintentables": el worker los revierte a PENDIENTE
        # para reconciliacion a mano.
        if 'error' in body_text.lower():
            idx = body_text.lower().index('error')
            return {'error': f'Go Vale: {body_text[max(0,idx-30):idx+150]}',
                    'reintentable': False}

        if '$0.00' in body_text and 'Saldo disponible' in body_text:
            return {'error': 'Saldo insuficiente para generar vale.', 'reintentable': False}

        return {'error': 'No se pudo confirmar la generación del vale.',
                'reintentable': False}

    except Exception as e:
        print(f"[govale] Excepción: {e}")
        # Antes del click es seguro reintentar; despues, no (pudo crearse).
        return {'error': f'Excepción en Playwright: {str(e)}',
                'reintentable': not click_generar}
    finally:
        _cerrar_playwright(browser, pw)


def crear_vale_desde_solicitud(solicitud_id, user=None, pwd=None):
    """Crea un vale desde una solicitud aprobada. Actualiza la solicitud."""
    return crear_vale(solicitud_id, user=user, pwd=pwd)


def generar_vale_background(solicitud_id):
    """Genera vale en background thread sin bloquear la UI."""
    import threading
    import eccsa_db as db

    def _worker():
        try:
            config = db.get_govale_credentials()
            if not config.get('user') or not config.get('password'):
                print(f"[govale_bg] No hay credenciales para vale #{solicitud_id}")
                return
            resultado = crear_vale(solicitud_id, user=config['user'], pwd=config['password'])
            if 'error' in resultado:
                print(f"[govale_bg] Error generando vale #{solicitud_id}: {resultado['error']}")
                if resultado.get('reintentable'):
                    # Fallo antes de generar: se deja APROBADO para reintento.
                    print(f"[govale_bg] vale #{solicitud_id} queda APROBADO para reintento")
                else:
                    db.revertir_solicitud_pendiente(solicitud_id)
            else:
                print(f"[govale_bg] Vale #{solicitud_id} generado exitosamente")
                # Notificar por Telegram
                try:
                    from telegram_alerts import alertar_vale_generado
                    alertar_vale_generado(solicitud_id)
                except Exception:
                    pass
        except Exception as e:
            print(f"[govale_bg] Excepción generando vale #{solicitud_id}: {e}")

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    print(f"[govale_bg] Hilo iniciado para vale #{solicitud_id}")


def cargar_vehiculos(user=None, pwd=None):
    """Obtiene lista de vehículos/empresas desde Go Vale vía UI."""
    if not user or not pwd:
        user, pwd = get_govale_credentials()
    if not user or not pwd:
        return []

    browser, context, page, tokens, pw = _launch_browser_and_login(user, pwd)
    try:
        if 'govale-digital.oxxogas.com' not in page.url:
            return []

        # Navegar a Empresas para obtener la lista
        page.goto("https://govale-digital.oxxogas.com/home", wait_until="networkidle", timeout=60000)
        time.sleep(10)

        body_text = page.query_selector('body').inner_text() if page.query_selector('body') else ''
        # La información de empresas está en el dashboard
        return []  # Por ahora devolver vacío, se implementa después
    except Exception:
        return []
    finally:
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


def get_oxxogas_empresas_contactos(user=None, pwd=None):
    """Obtiene lista de empresas y contactos de Go Vale para el selector de mapeo."""
    if not user or not pwd:
        user, pwd = get_govale_credentials()
    if not user or not pwd:
        return {'empresas': [], 'contactos': []}

    browser, context, page, tokens, pw = _launch_browser_and_login(user, pwd)
    try:
        if 'govale-digital.oxxogas.com' not in page.url:
            return {'empresas': [], 'contactos': []}

        # Ir a "Generar Vale" para ver el dropdown de empresas
        gen_link = page.query_selector('text=Generar Vale')
        if gen_link:
            gen_link.click()
            time.sleep(5)

        empresas = []
        contactos = []

        # Click en empresa dropdown
        triggers = page.query_selector_all('.mat-mdc-select-trigger')
        if triggers:
            # Empresas
            triggers[0].click()
            time.sleep(2)
            options = page.query_selector_all('mat-option')
            for opt in options:
                txt = opt.inner_text().strip()
                if txt:
                    empresas.append(txt)
            # Cerrar
            page.keyboard.press("Escape")
            time.sleep(1)

            # Contactos
            if len(triggers) > 1:
                triggers[1].click()
                time.sleep(2)
                options = page.query_selector_all('mat-option')
                for opt in options:
                    txt = opt.inner_text().strip()
                    if txt:
                        contactos.append(txt)
                page.keyboard.press("Escape")
                time.sleep(1)

        return {'empresas': empresas, 'contactos': contactos}

    except Exception as e:
        print(f"[govale] Error obteniendo empresas/contactos: {e}")
        return {'empresas': [], 'contactos': []}
    finally:
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


def get_solicitud_pendiente_by_placa(placa):
    """Busca solicitud pendiente por placa."""
    conn = get_db_connection()
    try:
        with conn.cursor(as_dict=True) as cur:
            cur.execute("""
                SELECT TOP 1 Id, Estatus
                FROM HUB_SolicitudVales
                WHERE Placa = %s AND Estatus IN ('PENDIENTE', 'APROBADO')
                ORDER BY FechaSolicitud DESC
            """, (placa.strip(),))
            return cur.fetchone()
    finally:
        conn.close()
