<script>
	import { onMount } from 'svelte';
	import { get, post, del } from '../lib/api.js';
	import { plural } from '../lib/texto.js';
	import Badge from '../lib/components/Badge.svelte';
	import Button from '../lib/components/Button.svelte';
	import Card from '../lib/components/Card.svelte';
	import ChartBars from '../lib/components/ChartBars.svelte';
	import Empty from '../lib/components/Empty.svelte';
	import Icon from '../lib/components/Icon.svelte';
	import Kpi from '../lib/components/Kpi.svelte';
	import Skeleton from '../lib/components/Skeleton.svelte';
	import Toast from '../lib/components/Toast.svelte';

	// Dos caras del bot: lo que preguntó la gente y lo que se contestó. Los
	// interruptores de Volt siguen en Configuración; aquí solo se revisa.
	const AREAS = [
		{ id: 'preguntas', label: 'Preguntas', icono: 'chat' },
		{ id: 'metricas', label: 'Métricas', icono: 'activity' },
		{ id: 'asistencia', label: 'Asistencia', icono: 'clock' },
		{ id: 'clientes', label: 'Clientes', icono: 'users' },
		{ id: 'correo', label: 'Correo', icono: 'mail' }
	];

	const PERIODOS = [7, 14, 30];

	let area = $state('preguntas');
	let dias = $state(7);

	let preguntas = $state([]);
	let respuestas = $state({});
	let cargando = $state(true);
	let error = $state('');
	let aviso = $state('');
	let ocupado = $state(0);

	let metricas = $state(null);
	let cargandoMetricas = $state(false);
	let errorMetricas = $state('');
	let archivos = $state(null);

	// Asistencia: el bot deja aquí las justificaciones que la gente pide por
	// WhatsApp. Solo un administrador las aprueba o rechaza, y la asistencia
	// ya calculada no se modifica.
	let justificaciones = $state([]);
	let resumenJust = $state({});
	let notasJust = $state({});
	let cargandoJust = $state(false);
	let errorJust = $state('');
	let ocupadoJust = $state(0);

	// Clientes: el bot identifica a quien escribe por su teléfono. La lista es
	// corta y se administra a mano: alta por teléfono y eliminación.
	let clientes = $state([]);
	let cargandoClientes = $state(false);
	let errorClientes = $state('');
	let guardandoCliente = $state(false);
	let quitandoCliente = $state('');
	let nuevo = $state({ id_cliente: '', telefono: '', contacto: '' });

	// Correo: reglas `NOTIFICAR_WA` que el bot creó por WhatsApp. Aquí solo se
	// revisan y se apagan; crearlas es del bot.
	let reglasCorreo = $state([]);
	let reglasDisponible = $state(true);
	let cargandoCorreo = $state(false);
	let errorCorreo = $state('');
	let cancelandoRegla = $state(0);

	const TIPOS = { RETARDO: 'Retardo', FALTA: 'Falta' };

	function tipoTexto(tipo) {
		return TIPOS[String(tipo || '').toUpperCase()] || tipo || '';
	}

	function fechaDia(iso) {
		if (!iso) return '';
		const d = new Date(`${String(iso).slice(0, 10)}T12:00:00`);
		if (Number.isNaN(d.getTime())) return String(iso);
		return d.toLocaleDateString('es-MX', {
			day: '2-digit',
			month: '2-digit',
			year: 'numeric'
		});
	}

	function fechaCorta(iso) {
		if (!iso) return '';
		const d = new Date(iso);
		if (Number.isNaN(d.getTime())) return String(iso);
		return d.toLocaleString('es-MX', {
			day: '2-digit',
			month: '2-digit',
			year: 'numeric',
			hour: '2-digit',
			minute: '2-digit'
		});
	}

	function reglaMeta(r) {
		const partes = [
			r.limite_ejecuciones == null
				? 'sin límite de usos'
				: `límite ${r.limite_ejecuciones} ${r.limite_ejecuciones === 1 ? 'uso' : 'usos'}`,
			r.expira ? `expira ${fechaCorta(r.expira)}` : 'sin caducidad',
			`${r.veces_ejecutada || 0} ${r.veces_ejecutada === 1 ? 'ejecución' : 'ejecuciones'}`
		];
		if (r.ultima_ejecucion) partes.push(`última ${fechaCorta(r.ultima_ejecucion)}`);
		return partes.join(' · ');
	}

	async function cargar() {
		cargando = true;
		error = '';
		try {
			const datos = await get('/bot/preguntas?estado=sin_respuesta&limite=50');
			preguntas = datos?.items || [];
			respuestas = Object.fromEntries(
				preguntas.map((p) => [p.id, p.respuesta || ''])
			);
		} catch (e) {
			error = e.message;
			preguntas = [];
		} finally {
			cargando = false;
		}
	}

	async function cargarMetricas() {
		cargandoMetricas = true;
		errorMetricas = '';
		try {
			metricas = await get(`/bot/metricas?dias=${dias}`);
		} catch (e) {
			errorMetricas = e.message;
			metricas = null;
		}
		try {
			archivos = await get('/bot/archivos');
		} catch {
			archivos = null;
		}
		finally {
			cargandoMetricas = false;
		}
	}

	async function cargarJustificaciones() {
		cargandoJust = true;
		errorJust = '';
		try {
			const [lista, conteos] = await Promise.all([
				get('/bot/justificaciones?estado=PENDIENTE'),
				get('/bot/justificaciones/resumen')
			]);
			justificaciones = lista?.items || [];
			resumenJust = conteos || {};
			notasJust = Object.fromEntries(
				justificaciones.map((j) => [j.id, j.nota || ''])
			);
		} catch (e) {
			errorJust = e.message;
			justificaciones = [];
		} finally {
			cargandoJust = false;
		}
	}

	async function resolverJustificacion(j, estado) {
		if (ocupadoJust) return;
		ocupadoJust = j.id;
		errorJust = '';
		aviso = '';
		try {
			await post(`/bot/justificaciones/${j.id}`, {
				estado,
				nota: notasJust[j.id] || ''
			});
			delete notasJust[j.id];
			aviso =
				estado === 'APROBADA'
					? 'Justificación aprobada.'
					: 'Justificación rechazada.';
			await cargarJustificaciones();
		} catch (e) {
			errorJust = e.message;
		} finally {
			ocupadoJust = 0;
		}
	}

	async function cargarClientes() {
		cargandoClientes = true;
		errorClientes = '';
		try {
			const datos = await get('/bot/clientes');
			clientes = datos?.items || [];
		} catch (e) {
			errorClientes = e.message;
			clientes = [];
		} finally {
			cargandoClientes = false;
		}
	}

	async function vincularCliente() {
		if (guardandoCliente) return;
		guardandoCliente = true;
		errorClientes = '';
		try {
			const datos = await post('/bot/clientes', {
				id_cliente: nuevo.id_cliente.trim(),
				telefono: nuevo.telefono.trim(),
				contacto: nuevo.contacto.trim()
			});
			nuevo = { id_cliente: '', telefono: '', contacto: '' };
			aviso = `Cliente vinculado: ${datos?.item?.nombre || datos?.item?.id}.`;
			await cargarClientes();
		} catch (e) {
			errorClientes = e.message;
		} finally {
			guardandoCliente = false;
		}
	}

	async function quitarCliente(c) {
		if (quitandoCliente) return;
		quitandoCliente = c.telefono;
		errorClientes = '';
		try {
			await del(`/bot/clientes/${encodeURIComponent(c.id)}?telefono=${encodeURIComponent(c.telefono)}`);
			clientes = clientes.filter(
				(x) => !(x.id === c.id && x.telefono === c.telefono)
			);
			aviso = 'Vínculo eliminado.';
		} catch (e) {
			errorClientes = e.message;
		} finally {
			quitandoCliente = '';
		}
	}

	async function cargarCorreo() {
		cargandoCorreo = true;
		errorCorreo = '';
		try {
			const datos = await get('/bot/correo-reglas');
			reglasCorreo = datos?.items || [];
			reglasDisponible = datos?.disponible !== false;
		} catch (e) {
			errorCorreo = e.message;
			reglasCorreo = [];
		} finally {
			cargandoCorreo = false;
		}
	}

	async function cancelarRegla(r) {
		if (cancelandoRegla) return;
		cancelandoRegla = r.id;
		errorCorreo = '';
		aviso = '';
		try {
			await post(`/bot/correo-reglas/${r.id}/cancelar`);
			aviso = 'Regla cancelada.';
			await cargarCorreo();
		} catch (e) {
			errorCorreo = e.message;
			// 409 = alguien más la apagó; recargar deja la lista al día.
			if (e.status === 409) await cargarCorreo();
		} finally {
			cancelandoRegla = 0;
		}
	}

	function seleccionar(id) {
		if (id === area) return;
		area = id;
		aviso = '';
		if (id === 'metricas' && !metricas) cargarMetricas();
		if (id === 'asistencia') cargarJustificaciones();
		if (id === 'clientes') cargarClientes();
		if (id === 'correo') cargarCorreo();
	}

	function periodo(valor) {
		if (valor === dias) return;
		dias = valor;
		cargarMetricas();
	}

	async function actuar(p, accion) {
		if (ocupado) return;
		ocupado = p.id;
		try {
			await post(`/bot/preguntas/${p.id}`, {
				accion,
				respuesta: respuestas[p.id] || ''
			});
			preguntas = preguntas.filter((q) => q.id !== p.id);
			delete respuestas[p.id];
			aviso =
				accion === 'resolver'
					? 'Pregunta marcada como resuelta.'
					: 'Pregunta descartada.';
			metricas = null;
		} catch (e) {
			error = e.message;
		} finally {
			ocupado = 0;
		}
	}

	async function reintentar() {
		if (area === 'metricas') await cargarMetricas();
		else if (area === 'asistencia') await cargarJustificaciones();
		else if (area === 'clientes') await cargarClientes();
		else if (area === 'correo') await cargarCorreo();
		else await cargar();
	}

	const porDia = $derived(metricas?.por_dia || []);
	const barras = $derived(porDia.map((d) => d.preguntas));
	const primerDia = $derived(porDia.length ? porDia[0].dia.slice(5) : '');
	const ultimoDia = $derived(
		porDia.length ? porDia[porDia.length - 1].dia.slice(5) : ''
	);
	const pct = (n) =>
		metricas?.preguntas ? Math.round((n / metricas.preguntas) * 100) : 0;

	onMount(cargar);
</script>

<div class="bot">
	<div class="bot__head">
		<div class="segmented segmented--wrap" role="tablist" aria-label="Sección del bot">
			{#each AREAS as a (a.id)}
				<button
					type="button"
					role="tab"
					aria-selected={area === a.id}
					class:is-active={area === a.id}
					onclick={() => seleccionar(a.id)}
				>
					<Icon name={a.icono} size={16} />
					{a.label}
				</button>
			{/each}
		</div>

		{#if area === 'metricas'}
			<div class="segmented" role="group" aria-label="Periodo de las métricas">
				{#each PERIODOS as p (p)}
					<button
						type="button"
						aria-pressed={dias === p}
						class:is-active={dias === p}
						onclick={() => periodo(p)}
					>
						{p} días
					</button>
				{/each}
			</div>
		{/if}
	</div>

	<Toast tipo="ok" mensaje={aviso} oncerrar={() => (aviso = '')} />

	{#if area === 'preguntas'}
		<Toast tipo="err" mensaje={error} oncerrar={() => (error = '')} />

		{#if cargando}
			<Card titulo="Preguntas" sub="Cargando las preguntas sin resolver…">
				{#each [1, 2, 3] as n (n)}
					<div class="bot__skel">
						<Skeleton alto="18px" ancho="30%" />
						<div class="skeleton-gap"></div>
						<Skeleton alto="14px" lineas={2} />
					</div>
				{/each}
			</Card>
		{:else if error && preguntas.length === 0}
			<Card>
				<Empty
					icono="alert"
					titulo="No se pudieron cargar las preguntas"
					texto={error}
				>
					<Button variant="primary" icono="refresh" onclick={reintentar}>
						Reintentar
					</Button>
				</Empty>
			</Card>
		{:else}
			<Card
				titulo="Preguntas sin resolver"
				sub={plural(preguntas.length, 'pregunta esperando', 'preguntas esperando')}
			>
				{#if preguntas.length === 0}
					<Empty
						icono="check"
						titulo="Nada pendiente"
						texto="El bot no tiene preguntas esperando respuesta."
					/>
				{:else}
					<div class="bot__scroll">
						{#each preguntas as p (p.id)}
							<article class="bot__q">
								<header class="bot__qh">
									<div class="bot__quien">
										<strong>{p.usuario}</strong>
										<span class="hint">
											{fechaCorta(p.fecha)}{p.modo ? ` · ${p.modo}` : ''}
										</span>
									</div>
									<Badge tone="warn">Sin responder</Badge>
								</header>

								<p class="bot__texto">{p.pregunta}</p>

								<label class="bot__label" for={`resp-${p.id}`}>Respuesta</label>
								<textarea
									class="textarea"
									id={`resp-${p.id}`}
									rows="2"
									placeholder="Escribe la respuesta que se guardará con la pregunta"
									bind:value={respuestas[p.id]}
								></textarea>

								<div class="bot__acciones">
									<Button
										variant="primary"
										icono="check"
										disabled={ocupado === p.id}
										onclick={() => actuar(p, 'resolver')}
									>
										Resolver
									</Button>
									<Button
										variant="quiet"
										icono="trash"
										disabled={ocupado === p.id}
										onclick={() => actuar(p, 'descartar')}
									>
										Descartar
									</Button>
								</div>
							</article>
						{/each}
					</div>
				{/if}
			</Card>
		{/if}
	{:else if area === 'metricas'}
		<Toast tipo="err" mensaje={errorMetricas} oncerrar={() => (errorMetricas = '')} />

		{#if cargandoMetricas}
			<div class="grid" aria-hidden="true">
				{#each [1, 2, 3, 4, 5] as n (n)}
					<div class="kpi"><Skeleton alto="52px" /></div>
				{/each}
			</div>
			<Card>
				<Skeleton alto="18px" ancho="40%" />
				<div class="skeleton-gap"></div>
				<Skeleton alto="120px" />
			</Card>
		{:else if errorMetricas && !metricas}
			<Card>
				<Empty
					icono="alert"
					titulo="No se pudieron cargar las métricas"
					texto={errorMetricas}
				>
					<Button variant="primary" icono="refresh" onclick={reintentar}>
						Reintentar
					</Button>
				</Empty>
			</Card>
		{:else if metricas}
			<div class="grid">
				<Kpi
					label="Preguntas"
					value={metricas.preguntas}
					hint={`últimos ${dias} días`}
					icono="chat"
				/>
				<Kpi
					label="Respondidas"
					value={metricas.respondidas}
					hint={`${pct(metricas.respondidas)}% del total`}
					icono="check"
				/>
				<Kpi
					label="Escaladas"
					value={metricas.escaladas}
					hint="pasadas a una persona"
					tone={metricas.escaladas ? 'warn' : ''}
					icono="users"
				/>
				<Kpi
					label="IA correcta"
					value={metricas.ia_ok}
					hint={`${pct(metricas.ia_ok)}% del total`}
					tone={metricas.ia_ok ? 'ok' : ''}
					icono="activity"
				/>
				<Kpi
					label="IA con error"
					value={metricas.ia_error}
					hint="sin respuesta de la IA"
					tone={metricas.ia_error ? 'bad' : ''}
					icono="alert"
				/>
				{#if metricas.ia_uso}
					<Kpi
						label="IA hoy"
						value={metricas.ia_uso.llamadas}
						hint={`de ${metricas.ia_uso.maximo} · quedan ${metricas.ia_uso.restante}`}
						tone={metricas.ia_uso.restante === 0
							? 'bad'
							: metricas.ia_uso.restante < metricas.ia_uso.maximo * 0.2
								? 'warn'
								: 'ok'}
						icono="activity"
					/>
				{/if}
			</div>

			{#if archivos}
				<Card
					titulo="Buscador de archivos"
					sub={archivos.disponible
						? `${archivos.total} archivos indexados`
						: 'Índice todavía no disponible'}
				>
					{#if archivos.disponible}
						<p class="bot__nota">
							Última actualización: {String(archivos.generado || '')
								.slice(0, 16).replace('T', ' ') || 'sin fecha'}
						</p>
					{:else}
						<p class="bot__nota">
							El worker del índice aún no termina; la búsqueda de archivos
							responde vacío mientras tanto.
						</p>
					{/if}
				</Card>
			{/if}

			<Card titulo="Preguntas por día" sub={`${primerDia} a ${ultimoDia}`}>
				<ChartBars datos={barras} etiqueta="Preguntas por día" alto="140px" />
				<div class="bot__eje">
					<span>{primerDia}</span>
					<span>{plural(metricas.preguntas, 'pregunta', 'preguntas')}</span>
					<span>{ultimoDia}</span>
				</div>
			</Card>

			<Card titulo="Quién pregunta" sub="Los 10 usuarios con más preguntas">
				{#if metricas.por_usuario.length === 0}
					<Empty
						icono="users"
						titulo="Sin usuarios todavía"
						texto="Cuando el bot registre preguntas, aquí aparece quién pregunta más."
					/>
				{:else}
					<ul class="list">
						{#each metricas.por_usuario as u, i (i)}
							<li class="list__row">
								<span class="list__main">{u.nombre}</span>
								<span class="list__meta">
									{plural(u.preguntas, 'pregunta', 'preguntas')}
								</span>
							</li>
						{/each}
					</ul>
				{/if}
			</Card>
		{/if}
	{:else if area === 'asistencia'}
		<Toast tipo="err" mensaje={errorJust} oncerrar={() => (errorJust = '')} />

		{#if cargandoJust}
			<Card titulo="Justificaciones" sub="Cargando las solicitudes pendientes…">
				{#each [1, 2, 3] as n (n)}
					<div class="bot__skel">
						<Skeleton alto="18px" ancho="30%" />
						<div class="skeleton-gap"></div>
						<Skeleton alto="14px" lineas={2} />
					</div>
				{/each}
			</Card>
		{:else if errorJust && justificaciones.length === 0}
			<Card>
				<Empty
					icono="alert"
					titulo="No se pudieron cargar las justificaciones"
					texto={errorJust}
				>
					<Button variant="primary" icono="refresh" onclick={reintentar}>
						Reintentar
					</Button>
				</Empty>
			</Card>
		{:else}
			<Card titulo="Resumen">
				<div class="bot__resumen">
					<Badge tone="warn">{resumenJust.pendientes ?? 0} pendientes</Badge>
					<Badge tone="ok">{resumenJust.aprobadas ?? 0} aprobadas</Badge>
					<Badge>{resumenJust.rechazadas ?? 0} rechazadas</Badge>
				</div>
			</Card>

			<Card
				titulo="Justificaciones por revisar"
				sub={plural(
					justificaciones.length,
					'solicitud pedida por WhatsApp',
					'solicitudes pedidas por WhatsApp'
				)}
			>
				{#if justificaciones.length === 0}
					<Empty
						icono="check"
						titulo="Nada por revisar"
						texto="No hay justificaciones de asistencia esperando una decisión."
					/>
				{:else}
					<div class="bot__scroll">
						{#each justificaciones as j (j.id)}
							<article class="bot__q">
								<header class="bot__qh">
									<div class="bot__quien">
										<strong>{j.usuario}</strong>
										<span class="hint">
											{fechaDia(j.fecha)} · {tipoTexto(j.tipo)}
											{j.creado ? ` · pedida ${fechaCorta(j.creado)}` : ''}
										</span>
									</div>
									<Badge tone="warn">Pendiente</Badge>
								</header>

								<p class="bot__texto">{j.motivo}</p>

								<label class="bot__label" for={`nota-${j.id}`}>
									Nota de la decisión (opcional)
								</label>
								<textarea
									class="textarea"
									id={`nota-${j.id}`}
									rows="2"
									placeholder="Se guarda con la justificación"
									bind:value={notasJust[j.id]}
								></textarea>

								<div class="bot__acciones">
									<Button
										variant="primary"
										icono="check"
										disabled={ocupadoJust === j.id}
										onclick={() => resolverJustificacion(j, 'APROBADA')}
									>
										Aprobar
									</Button>
									<Button
										variant="quiet"
										icono="x"
										disabled={ocupadoJust === j.id}
										onclick={() => resolverJustificacion(j, 'RECHAZADA')}
									>
										Rechazar
									</Button>
								</div>
							</article>
						{/each}
					</div>
				{/if}
			</Card>
		{/if}
	{:else if area === 'correo'}
		<Toast tipo="err" mensaje={errorCorreo} oncerrar={() => (errorCorreo = '')} />

		{#if cargandoCorreo}
			<Card
				titulo="Reglas de correo"
				sub="Cargando las reglas creadas por WhatsApp…"
			>
				{#each [1, 2, 3] as n (n)}
					<div class="bot__skel">
						<Skeleton alto="18px" ancho="30%" />
						<div class="skeleton-gap"></div>
						<Skeleton alto="14px" lineas={2} />
					</div>
				{/each}
			</Card>
		{:else if errorCorreo && reglasCorreo.length === 0}
			<Card>
				<Empty
					icono="alert"
					titulo="No se pudieron cargar las reglas"
					texto={errorCorreo}
				>
					<Button variant="primary" icono="refresh" onclick={reintentar}>
						Reintentar
					</Button>
				</Empty>
			</Card>
		{:else if !reglasDisponible}
			<Card>
				<Empty
					icono="mail"
					titulo="Reglas no disponibles"
					texto="La base de datos aún no tiene las columnas de límite y caducidad. Aplica la migración 0059 y vuelve a cargar."
				/>
			</Card>
		{:else}
			<Card
				titulo="Reglas de correo"
				sub={plural(
					reglasCorreo.length,
					'regla creada por WhatsApp',
					'reglas creadas por WhatsApp'
				)}
			>
				{#if reglasCorreo.length === 0}
					<Empty
						icono="mail"
						titulo="Sin reglas de correo"
						texto="Cuando pidas al bot un aviso por WhatsApp, la regla aparece aquí."
					/>
				{:else}
					<div class="bot__scroll">
						{#each reglasCorreo as r (r.id)}
							<article class="bot__q">
								<header class="bot__qh">
									<div class="bot__quien">
										<strong>{r.valor || 'Sin valor'}</strong>
										<span class="hint">
											{r.usuario}{r.creado
												? ` · creada ${fechaCorta(r.creado)}`
												: ''}
										</span>
									</div>
									<Badge tone={r.activa ? 'ok' : ''}>
										{r.activa ? 'Activa' : 'Cancelada'}
									</Badge>
								</header>

								<p class="bot__nota">{reglaMeta(r)}</p>

								{#if r.activa}
									<div class="bot__acciones">
										<Button
											variant="quiet"
											icono="x"
											disabled={cancelandoRegla === r.id}
											onclick={() => cancelarRegla(r)}
										>
											Cancelar
										</Button>
									</div>
								{/if}
							</article>
						{/each}
					</div>
				{/if}
			</Card>
		{/if}
	{:else}

		<Card
			titulo="Vincular un teléfono"
			sub="El bot usará este número para reconocer al cliente sin preguntarle quién es"
		>
			<form class="bot__form" onsubmit={(ev) => {
				ev.preventDefault();
				vincularCliente();
			}}>
				<div class="bot__campo">
					<label class="bot__label" for="cliente-id">Id del cliente</label>
					<input
						class="input"
						id="cliente-id"
						placeholder="Ej. 0123"
						required
						bind:value={nuevo.id_cliente}
					/>
				</div>
				<div class="bot__campo">
					<label class="bot__label" for="cliente-tel">Teléfono</label>
					<input
						class="input"
						id="cliente-tel"
						type="tel"
						placeholder="8123211516 o +52 1 81 2321 1516"
						required
						bind:value={nuevo.telefono}
					/>
				</div>
				<div class="bot__campo">
					<label class="bot__label" for="cliente-contacto">Contacto</label>
					<input
						class="input"
						id="cliente-contacto"
						placeholder="Nombre de quien escribe (opcional)"
						bind:value={nuevo.contacto}
					/>
				</div>
				<div class="bot__acciones">
					<Button
						variant="primary"
						icono="plus"
						tipo="submit"
						disabled={guardandoCliente}
					>
						Vincular
					</Button>
				</div>
			</form>
		</Card>

		<Card
			titulo="Clientes vinculados"
			sub={plural(clientes.length, 'teléfono vinculado', 'teléfonos vinculados')}
		>
			{#if cargandoClientes}
				{#each [1, 2, 3] as n (n)}
					<div class="bot__skel">
						<Skeleton alto="18px" ancho="30%" />
					</div>
				{/each}
			{:else if clientes.length === 0}
				<Empty
					icono="users"
					titulo="Sin teléfonos vinculados"
					texto="Cuando vincules un número, el bot reconocerá al cliente al escribirle."
				/>
			{:else}
				<div class="table-wrap">
					<table class="table">
						<thead>
							<tr>
								<th>Cliente</th>
								<th>Teléfono</th>
								<th>Contacto</th>
								<th class="hide-sm">Actualizado</th>
								<th aria-label="Acciones"></th>
							</tr>
						</thead>
						<tbody>
							{#each clientes as c (c.id + c.telefono)}
								<tr>
									<td>
										{c.nombre || c.id}
										{#if c.nombre}<span class="hint">{c.id}</span>{/if}
									</td>
									<td>{c.telefono}</td>
									<td>{c.contacto || 'Sin contacto'}</td>
									<td class="hide-sm">{fechaCorta(c.fecha_actualizado)}</td>
									<td class="actions-cell">
										<div class="actions">
											<Button
												variant="quiet"
												icono="trash"
												disabled={quitandoCliente === c.telefono}
												onclick={() => quitarCliente(c)}
											>
												Quitar
											</Button>
										</div>
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}
		</Card>
	{/if}
</div>

<style>
	.bot {
		display: flex;
		flex-direction: column;
		gap: 12px;
		min-height: 0;
	}
	.bot__head {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
	}
	.bot__resumen {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 6px;
	}
	.bot__skel {
		padding: 10px 0;
		border-bottom: 1px solid var(--separator);
	}
	.bot__skel:last-child {
		border-bottom: none;
	}
	.bot__q {
		padding: 14px 0;
		border-bottom: 1px solid var(--separator);
	}
	.bot__q:last-child {
		border-bottom: none;
	}
	.bot__qh {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
	}
	.bot__quien {
		display: flex;
		flex-wrap: wrap;
		align-items: baseline;
		gap: 8px;
		min-width: 0;
	}
	.bot__texto {
		margin: 8px 0 10px;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
	.bot__label {
		display: block;
		margin: 0 0 6px;
		font-size: 13px;
		font-weight: 590;
		color: var(--text-2);
	}
	.bot__acciones {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-top: 10px;
	}
	.bot__form {
		display: grid;
		grid-template-columns: 1fr;
		gap: 12px;
	}
	.bot__campo {
		display: flex;
		flex-direction: column;
		gap: 2px;
		min-width: 0;
	}
	.bot__campo .bot__label {
		margin: 0;
	}
	.bot__eje {
		display: flex;
		justify-content: space-between;
		gap: 8px;
		margin-top: 4px;
		font-size: 12px;
		color: var(--text-2);
	}
	.bot__nota {
		margin: 0;
		font-size: 13px;
		color: var(--text-2);
	}
	@media (min-width: 768px) {
		.bot__form {
			grid-template-columns: repeat(3, 1fr);
			align-items: end;
		}
		:global(.content:has(.bot)) {
			display: flex;
			flex-direction: column;
			flex: 1 1 auto;
			min-height: 0;
			overflow: hidden;
			padding-bottom: 0;
		}
		.bot {
			flex: 1 1 auto;
			overflow-y: auto;
			min-height: 0;
		}
		.bot :global(.card) {
			display: flex;
			flex-direction: column;
			min-height: 0;
		}
		.bot :global(.card:has(.bot__scroll)) {
			flex: 1 1 auto;
		}
		.bot__scroll {
			flex: 1 1 auto;
			min-height: 0;
			overflow-y: auto;
		}
	}
</style>
