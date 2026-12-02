"""Scheduler Petra — jobs periódicos del multi-agent y de la operación
de agentes.

APScheduler se usa en modo Background (no bloquea Gunicorn).
"""
import logging
import os
import threading

log = logging.getLogger("petra")

_scheduler = None


_DISPARADOR_JOB_IDS = {
    "viernes_disponible": "petra_nudge_viernes_disponibles",
    "buscador_followup": "petra_nudge_buscador_seguimiento",
}


def reprogramar_disparador(disparador_id):
    """Lee horario de petra_disparadores y reprograma el job APScheduler
    para que use ese horario inmediatamente, sin redeploy."""
    if not _scheduler:
        return False
    job_id = _DISPARADOR_JOB_IDS.get(disparador_id)
    if not job_id:
        return False
    try:
        from apscheduler.triggers.cron import CronTrigger
        from app import db as _db
        with _db._conexion_directa(timeout=5) as conn:
            row = conn.execute(
                "SELECT hora, minuto, dia_semana FROM petra_disparadores "
                " WHERE id=%s", (disparador_id,),
            ).fetchone()
        if not row:
            return False
        hora, minuto, dow = row
        kwargs = {"hour": int(hora or 0), "minute": int(minuto or 0)}
        if dow:
            kwargs["day_of_week"] = dow
        _scheduler.reschedule_job(job_id,
                                   trigger=CronTrigger(timezone="America/Bogota",
                                                        **kwargs))
        log.info("[disparadores] reprogramado %s → %s", disparador_id, kwargs)
        return True
    except Exception:
        log.exception("[disparadores] reprogramar fallo id=%s", disparador_id)
        return False


def aplicar_horarios_al_boot():
    """Aplica horarios de la DB a todos los disparadores conocidos al iniciar
    el scheduler, sobrescribiendo los defaults hardcodeados."""
    for disp_id in _DISPARADOR_JOB_IDS:
        reprogramar_disparador(disp_id)


def _disparador_pausado(disparador_id, env_fallback=None):
    """¿El disparador está pausado? Lee de petra_disparadores primero;
    fallback a env si no hay fila."""
    try:
        from app import db as _db
        with _db._conexion_directa(timeout=5) as conn:
            row = conn.execute(
                "SELECT pausado FROM petra_disparadores WHERE id=%s",
                (disparador_id,),
            ).fetchone()
            if row is not None:
                return bool(row[0])
    except Exception:
        pass
    if env_fallback and os.environ.get(env_fallback) == "1":
        return True
    return False


def iniciar():
    global _scheduler
    db_url   = os.environ.get("DATABASE_URL", "").strip()

    if not db_url:
        log.info("[Scheduler] Sin DATABASE_URL — no se inicia.")
        return

    # MODO_STAGING: no arrancar scheduler para no disparar crons a
    # propietarios reales desde el ambiente de pruebas.
    if (os.environ.get("MODO_STAGING") or "").strip() == "1":
        log.info("[Scheduler] 🧪 MODO_STAGING=1 — scheduler NO se inicia.")
        return

    from apscheduler.schedulers.background import BackgroundScheduler
    _scheduler = BackgroundScheduler(timezone="America/Bogota")
    _scheduler.add_job(_webhook_queue_health, "interval", minutes=10,
                       id="webhook_queue_health",
                       max_instances=1, coalesce=True)
    _scheduler.add_job(_drenar_log_mensaje_spool, "interval", minutes=10,
                       id="log_mensaje_spool_drain",
                       max_instances=1, coalesce=True)
    # Reconciliador de bienvenidas: sincroniza el funnel del panel con el
    # estado real de los mensajes (red de seguridad si el webhook pierde
    # algún status event). Idempotente, barato (1 UPDATE sin filas si está
    # todo bien).
    # Solo si PROPIETARIOS_ENABLED=1 (default). En el servicio petra-bot-qr
    # se setea =0 porque ese cron vive en petra-propietarios-prod.
    _propietarios_enabled = os.environ.get("PROPIETARIOS_ENABLED", "1") != "0"
    if _propietarios_enabled:
        _scheduler.add_job(_reconciliar_bienvenidas, "interval", minutes=1,
                           id="reconciliar_bienvenidas",
                           max_instances=1, coalesce=True)
    # Sprint 8 — control de calidad del inventario (Flujo 9) cada 6h
    _scheduler.add_job(_petra_control_calidad, "interval", hours=6,
                       id="petra_control_calidad",
                       max_instances=1, coalesce=True)
    # Sprint 9 — escalado de casos de soporte con SLA vencido cada 15 min
    _scheduler.add_job(_petra_escalar_casos, "interval", minutes=15,
                       id="petra_escalar_casos",
                       max_instances=1, coalesce=True)
    # Sprint 10 — recordatorios de visitas próximas cada 30 min
    _scheduler.add_job(_petra_recordatorios_visitas, "interval", minutes=30,
                       id="petra_recordatorios_visitas",
                       max_instances=1, coalesce=True)
    # Sprint 13 — reintentos de integraciones externas cada 5 min
    _scheduler.add_job(_petra_retry_integraciones, "interval", minutes=5,
                       id="petra_retry_integraciones",
                       max_instances=1, coalesce=True)
    # Multi-agent: cerrar sesiones conversacionales inactivas (default
    # 5 min sin actividad) con un mensaje de despedida.
    _scheduler.add_job(_petra_cerrar_sesiones_inactivas, "interval",
                       minutes=1, id="petra_cerrar_sesiones_inactivas",
                       max_instances=1, coalesce=True)
    # Fase D — generar filas de pago de arriendo el 1er día del mes 06:00 Bogotá
    _scheduler.add_job(_petra_generar_pagos_arriendo, "cron",
                       day=1, hour=6, minute=0,
                       id="petra_generar_pagos_arriendo",
                       max_instances=1, coalesce=True)
    # Fase A — nudge diario a autorizaciones admin estancadas (10am Bogotá)
    _scheduler.add_job(_petra_nudge_autorizaciones, "cron",
                       hour=10, minute=0,
                       id="petra_nudge_autorizaciones",
                       max_instances=1, coalesce=True)
    # Briefing diario a Valentina (8am Bogotá) — listado de agentes en flow
    # agrupadas por estado para que sepa a quién ayudar hoy.
    _scheduler.add_job(_petra_briefing_valentina, "cron",
                       hour=8, minute=0,
                       id="petra_briefing_valentina",
                       max_instances=1, coalesce=True)
    # Capacitación de agentes: 2 videos por día x 6 días, 11am Bogotá.
    # Solo avanza al día siguiente si la agente confirmó los del anterior.
    _scheduler.add_job(_petra_enviar_capacitacion_diaria, "cron",
                       hour=11, minute=0,
                       id="petra_capacitacion_diaria",
                       max_instances=1, coalesce=True)
    # FASE F — Nudges de remarketing: evalúa reglas y manda recordatorios
    # a agentes atascadas en una fase. Hora en punto (hora Bogotá no importa:
    # las ventanas son en horas, no horarios específicos).
    _scheduler.add_job(_petra_evaluar_nudges, "cron",
                       minute=15,
                       id="petra_nudges_horario",
                       max_instances=1, coalesce=True)
    # M5.A — Nudges de "cita nueva sin responder" (cadencia agresiva:
    # 5min x3 → 1h x6 → 24h). Corre cada 5 min; el helper filtra por
    # horario laboral y feriados Colombia.
    _scheduler.add_job(_petra_evaluar_citas_pendientes, "interval",
                       minutes=5,
                       id="petra_nudges_citas",
                       max_instances=1, coalesce=True)
    # Viernes 9 AM Bogotá — pregunta a propietarios si el inmueble sigue
    # disponible, con botones Sí/Ya no disponible. Se puede pausar con
    # PETRA_VIERNES_DISPONIBLE_PAUSADO=1.
    _scheduler.add_job(_petra_nudge_viernes_disponibles, "cron",
                       day_of_week="fri", hour=9, minute=0,
                       id="petra_nudge_viernes_disponibles",
                       max_instances=1, coalesce=True)
    # Cada día 10am Bogotá — a buscadores que hace >=5 días pidieron un
    # contacto y no respondimos su follow-up, les pregunta si siguen
    # buscando o ya encontraron. Pausable con PETRA_BUSCADOR_FOLLOWUP_PAUSADO=1.
    _scheduler.add_job(_petra_nudge_buscador_seguimiento, "cron",
                       hour=10, minute=30,
                       id="petra_nudge_buscador_seguimiento",
                       max_instances=1, coalesce=True)
    # Cada 2 min evalúa el disparador "mejora_busqueda": tras N minutos
    # de que un buscador pidió contacto, le pregunta zona/presupuesto/m².
    _scheduler.add_job(_petra_nudge_mejora_busqueda, "interval",
                       minutes=2, id="petra_nudge_mejora_busqueda",
                       max_instances=1, coalesce=True)
    # Autonomía kit: pasadas ~KIT_AUTOENVIO_HORAS (24 default) desde que la
    # agente completó la dirección, el bot automáticamente la pasa a
    # kit_enviado y le manda "tu kit salió en camino" + video + botón QR.
    # Fuente: variable env PETRA_KIT_AUTOENVIO_HORAS (int, default 24).
    _scheduler.add_job(_petra_auto_marcar_kits_enviados, "interval",
                       minutes=30,
                       id="petra_kit_autoenvio",
                       max_instances=1, coalesce=True)
    # Tool-calling queue: cada 2 min reintenta los mensajes que fallaron
    # (LLM caído o lento). Si LLM responde → avanza la conversación donde
    # quedó. Si falla 10x seguidas → marca abandonado + alerta humano.
    _scheduler.add_job(_petra_tc_queue_procesar, "interval",
                       minutes=2,
                       id="petra_tc_queue",
                       max_instances=1, coalesce=True)
    # Recordatorios automáticos del paso actual: cada 4h, para agentes
    # atascadas >72h en una fase accionable sin que el bot les haya
    # hablado en las últimas 48h. Equivalente a pulsar "📣 Recordar" del
    # panel admin para cada una. Cooldown 72h por agente.
    _scheduler.add_job(_petra_recordatorios_automaticos, "interval",
                       hours=4,
                       id="petra_recordatorios_auto",
                       max_instances=1, coalesce=True)
    # Experiencia 4: chequeo de alertas cada 5 min. Si una etapa del bot
    # cae por debajo del umbral (%éxito < 80 con N+ eventos), notifica
    # al operador via WA. Con cooldown de 1h por etapa para no floodear.
    _scheduler.add_job(_petra_chequear_alertas_metricas, "interval",
                       minutes=5,
                       id="petra_alertas_metricas",
                       max_instances=1, coalesce=True)
    # Pipeline inmuebles V2 y Asistente — propietarios (Kapso).
    # Solo si PROPIETARIOS_ENABLED=1 (default). Cuando separemos el bot a
    # petra-propietarios-prod, en petra-bot-qr se setea =0.
    if _propietarios_enabled:
        # Pipeline inmuebles V2: avanza inmuebles automáticamente entre etapas
        # (nuevo → bienvenida → oferta_servicio → oferta_credito) con 3 días
        # entre pasos. Envía plantillas vía Kapso. Pausable con
        # PETRA_PIPELINE_INMUEBLES_PAUSADO=1.
        _scheduler.add_job(_petra_pipeline_inmuebles_avanzar, "interval",
                           hours=1,
                           id="petra_pipeline_inmuebles",
                           max_instances=1, coalesce=True)
        # Asistente de respuestas (número de Petra en Kapso): redacta borradores
        # para el operador y aprende de lo que él envía. Ver app/asistente.py.
        # Se apaga con el flag asistente_borradores.
        _scheduler.add_job(_asistente_tick, "interval", seconds=30,
                           id="asistente_borradores",
                           max_instances=1, coalesce=True)
    _scheduler.start()
    log.info("[Scheduler] Iniciado — healthcheck webhook_queue c/10min, drain log_mensaje spool c/10min, "
             "nudges/citas/kit/tc_queue Petra.")
    # Aplicar horarios editables desde panel (si hay filas en petra_disparadores).
    try:
        aplicar_horarios_al_boot()
    except Exception:
        log.exception("[Scheduler] aplicar_horarios_al_boot fallo (ignorable)")

    # Drenaje inicial del spool de OUTs: en background para no bloquear el
    # arranque si hay cientos de archivos acumulados (bloquearia health
    # checks → host reinicia → loop). El job periodico igual completara
    # lo que falte.
    from app import db as _db
    if _db.OUT_SPOOL_DRAIN_ON_START:
        threading.Thread(target=_drenar_log_mensaje_spool_background,
                         name="log-mensaje-spool-drain-start",
                         daemon=True).start()
    else:
        log.warning("[LogMensajeSpool] OUT_SPOOL_DRAIN_ON_START=false — skip drenaje inicial.")


# ---------------------------------------------------------------------------

def _drenar_log_mensaje_spool():
    """Job periodico: drena una tanda del spool de OUTs. Si quedan mas
    archivos luego de la tanda, el proximo tick los procesa."""
    from app import db
    try:
        db._drenar_spool_log_mensaje()
    except Exception:
        log.exception("[LogMensajeSpool] Error drenando spool.")


def _drenar_log_mensaje_spool_background():
    """Drenaje inicial completo (en tandas). Corre en un thread aparte para
    no bloquear el arranque del server."""
    from app import db
    try:
        total = 0
        # Tope de seguridad: evitar loop infinito si siempre falla. Al
        # alcanzarlo cedemos al job periodico.
        for _ in range(500):
            n = db._drenar_spool_log_mensaje()
            if not n:
                break
            total += n
        if total:
            log.info("[LogMensajeSpool] Drenaje inicial: %d fila(s) recuperadas.", total)
    except Exception:
        log.exception("[LogMensajeSpool] Error en drenaje inicial.")


def _reconciliar_bienvenidas_desde_kapso():
    """Red de seguridad final: Kapso siempre tiene la verdad del estado
    (sent/delivered/read/failed). Bajamos TODAS las bienvenidas recientes
    y aplicamos el estado real de Kapso a nuestra DB.

    No se limita a 'enviado': incluso 'delivered' puede avanzar a 'read'.
    _marcar_estado_bienvenida tiene lógica monotónica: nunca baja de nivel
    (no pisa clickeado ni fallido). Idempotente: si ya está todo bien,
    no toca nada.

    Usa list_whatsapp_messages (paginación, 100 por página) en vez de
    get_whatsapp_message por wamid. Mucho más eficiente.
    """
    import os as _os
    api_key = (_os.environ.get("KAPSO_API_KEY") or "").strip()
    if not api_key:
        return
    platform_base = (_os.environ.get("KAPSO_PLATFORM_URL")
                     or "https://api.kapso.ai/platform/v1").rstrip("/")

    from app import db
    # 1) Recolectar los wamids que nos interesan (bienvenidas recientes
    #    cuyo estado podría avanzar: todo menos clickeado y fallido).
    try:
        with db._conexion_directa(timeout=5) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT wamid FROM petra_bienvenidas_enviadas
                WHERE wamid IS NOT NULL
                  AND enviado_en > NOW() - INTERVAL '7 days'
                  AND estado NOT IN ('clickeado','fallido')
                """
            )
            wamids_nuestros = {r[0] for r in cur.fetchall() if r[0]}
    except Exception:
        log.exception("[reconciliar_kapso] query local fallo")
        return

    if not wamids_nuestros:
        return

    # 2) Traer de Kapso todos los templates outbound de los últimos 7 días
    #    paginando. Kapso devuelve newest-first; paramos cuando ya cubrimos
    #    todos los wamids que necesitamos o nos quedamos sin páginas.
    import requests
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    kstatus_por_wamid = {}
    err_por_wamid = {}
    cursor = None
    paginas = 0
    MAX_PAGINAS = 30
    while paginas < MAX_PAGINAS:
        paginas += 1
        params = {
            "direction": "outbound",
            "message_type": "template",
            "since": since,
            "limit": 100,
        }
        if cursor:
            params["after"] = cursor
        try:
            r = requests.get(
                f"{platform_base}/whatsapp/messages",
                headers={"X-API-Key": api_key},
                params=params,
                timeout=15,
            )
            if r.status_code != 200:
                log.warning("[reconciliar_kapso] list %s %s", r.status_code, r.text[:200])
                break
            body = r.json() or {}
        except Exception:
            log.exception("[reconciliar_kapso] list fallo")
            break
        for m in body.get("data") or []:
            wamid = m.get("id")
            if not wamid or wamid not in wamids_nuestros:
                continue
            kstatus = (m.get("kapso") or {}).get("status")
            if kstatus in ("sent", "delivered", "read", "failed"):
                kstatus_por_wamid[wamid] = kstatus
                if kstatus == "failed":
                    for s in (m.get("kapso") or {}).get("statuses") or []:
                        if s.get("status") == "failed" and s.get("errors"):
                            e = s["errors"][0] or {}
                            err_por_wamid[wamid] = (
                                f"{e.get('code')}: "
                                f"{e.get('title') or e.get('message') or ''}"
                            )[:500]
                            break
        # Si ya cubrimos todos los wamids que nos importaban, cortamos.
        if wamids_nuestros.issubset(kstatus_por_wamid.keys()):
            break
        cursor = (body.get("paging") or {}).get("next")
        if not cursor:
            break

    if not kstatus_por_wamid:
        return

    # 3) Aplicar. _marcar_estado_bienvenida es monotónica (no baja).
    from app.petra_kapso import _marcar_estado_bienvenida
    cambios = 0
    for wamid, kstatus in kstatus_por_wamid.items():
        try:
            _marcar_estado_bienvenida(wamid, kstatus, err_por_wamid.get(wamid))
            cambios += 1
        except Exception:
            log.exception("[reconciliar_kapso] marcar fallo wamid=%s", wamid)

    log.info("[reconciliar_kapso] revisadas=%d escaneadas_kapso=%d paginas=%d",
             len(wamids_nuestros), len(kstatus_por_wamid), paginas)


def _reconciliar_bienvenidas():
    """Red de seguridad para el funnel de bienvenidas.

    petra_bienvenidas_enviadas se actualiza en tiempo real via webhook de
    Kapso (_marcar_estado_bienvenida), pero si algún status event se
    pierde (deploy, crash temporal, race con autocommit), la fila queda
    con un estado desactualizado.

    Esta función corre dos pasos:
    1. Sincronizar desde `mensajes` local (barato, sin API calls).
    2. Consultar Kapso Platform API para huérfanos > 2 min
       (_reconciliar_bienvenidas_desde_kapso).

    Reglas:
    - Nunca pisa 'clickeado' ni 'fallido' (más específicos que la ruta
      de delivered/read de Meta).
    - Prioridad: read > delivered > sent > enviado.
    """
    from app import db
    try:
        with db._conexion() as conn:
            r = conn.execute(
                """
                UPDATE petra_bienvenidas_enviadas be
                SET
                  estado = CASE
                    WHEN be.estado IN ('clickeado','fallido') THEN be.estado
                    WHEN m.estado_entrega = 'read'      THEN 'read'
                    WHEN m.estado_entrega = 'delivered' THEN 'delivered'
                    WHEN m.estado_entrega = 'sent'      THEN 'sent'
                    ELSE be.estado
                  END,
                  sent_at = COALESCE(be.sent_at, m.estado_entrega_at),
                  delivered_at = CASE
                    WHEN m.estado_entrega IN ('delivered','read')
                      THEN COALESCE(be.delivered_at, m.estado_entrega_at)
                    ELSE be.delivered_at
                  END,
                  read_at = CASE
                    WHEN m.estado_entrega = 'read'
                      THEN COALESCE(be.read_at, m.estado_entrega_at)
                    ELSE be.read_at
                  END
                FROM mensajes m
                WHERE be.wamid = m.wa_msg_id
                  AND m.direccion = 'OUT'
                  AND m.tipo LIKE 'kapso_template%'
                  AND be.enviado_en > NOW() - INTERVAL '7 days'
                  AND (
                    (m.estado_entrega = 'read' AND be.estado NOT IN ('read','clickeado','fallido')) OR
                    (m.estado_entrega = 'delivered' AND be.estado NOT IN ('delivered','read','clickeado','fallido')) OR
                    (m.estado_entrega = 'sent' AND be.estado NOT IN ('sent','delivered','read','clickeado','fallido'))
                  )
                """
            )
            cambios = r.rowcount if r else 0
        if cambios:
            log.info("[reconciliar_bienvenidas] %d filas sincronizadas", cambios)
    except Exception:
        log.exception("[reconciliar_bienvenidas] fallo")

    # Paso 2: para los que siguen en 'enviado' >2 min, preguntar a Kapso.
    try:
        _reconciliar_bienvenidas_desde_kapso()
    except Exception:
        log.exception("[reconciliar_bienvenidas] paso kapso fallo")


def _webhook_queue_health():
    """Alerta si hay webhooks pendientes atascados (>1 min sin procesar).
    En operación normal la cola se drena en milisegundos; una acumulación
    sostenida indica que el worker está colgado o la DB saturada."""
    from app import db
    try:
        with db._conexion() as conn:
            fila = conn.execute(
                "SELECT COUNT(*) FROM webhook_queue "
                "WHERE estado='pending' AND recibido_at < NOW() - INTERVAL '1 minute'"
            ).fetchone()
        pendientes = fila[0] if fila else 0
        if pendientes > 0:
            log.warning("[WebhookQueue] %d webhooks pendientes atascados >1 min.",
                        pendientes)
    except Exception:
        log.exception("[WebhookQueue] Error en healthcheck.")


# Sprint 8 — control de calidad del inventario Petra (Flujo 9)
def _petra_briefing_valentina():
    """Resumen diario a Valentina (8am Bogota): todas las agentes que
    están en algún estado activo del flow, agrupadas por estado."""
    try:
        import os as _os
        vale_tel = (_os.environ.get("VALENTINA_PHONE") or "").strip()
        if not vale_tel:
            log.info("[Scheduler] briefing_valentina: sin VALENTINA_PHONE, skip")
            return
        from app import db as _db, petra_wa
        with _db._conexion_directa(timeout=15) as conn:
            rows = conn.execute(
                "SELECT c.nombre, c.telefono, "
                "       r.metadata->>'estado_agente' AS estado, "
                "       r.metadata->>'conjunto' AS conjunto, "
                "       r.metadata->>'ciudad' AS ciudad, "
                "       (r.metadata->>'videos_vistos')::int AS vistos "
                "FROM petra_contactos c "
                "JOIN petra_contacto_roles r ON r.contacto_id=c.id "
                "WHERE r.rol='agente_petra' "
                "  AND COALESCE(r.metadata->>'estado_agente','desconocido') "
                "      NOT IN ('desconocido','activa','pausada') "
                "ORDER BY r.metadata->>'estado_agente', c.nombre NULLS LAST"
            ).fetchall()
        if not rows:
            msg = (
                "¡Hola Valentina! ☀️💜\n\n"
                "Hoy no hay agentes esperando ayuda. "
                "¡Qué buen día! 🚀"
            )
            petra_wa.send_text(vale_tel, msg)
            log.info("[Scheduler] briefing_valentina: 0 agentes")
            return

        _ETIQUETAS = {
            "recolectando": "📝 Recolectando datos",
            "inscrito": "✅ Inscritas (falta arrancar capacitación)",
            "bienvenida_enviada": "👋 Bienvenida enviada",
            "en_capacitacion": "🎓 En capacitación",
            "autorizacion_pendiente": "🏢 Esperando autorización",
            "autorizacion_rechazada": "⚠️ Autorización rechazada",
            "autorizada": "✨ Autorizadas (falta kit)",
            "kit_pendiente": "📦 Kit pendiente",
            "kit_enviado": "📬 Kit enviado (falta activar)",
        }
        por_estado = {}
        for r in rows:
            nombre, tel, estado, conjunto, ciudad, vistos = r
            por_estado.setdefault(estado or "otro", []).append(
                {"nombre": nombre, "tel": tel, "conjunto": conjunto,
                 "ciudad": ciudad, "vistos": vistos}
            )
        total = len(rows)
        partes = [
            f"¡Hola Valentina! ☀️💜",
            "",
            f"Hoy tenemos que ayudar a *{total} agente"
            f"{'s' if total != 1 else ''}* 🙌",
            "",
        ]
        for est, lista in por_estado.items():
            etiqueta = _ETIQUETAS.get(est, f"• {est}")
            partes.append(f"*{etiqueta}* ({len(lista)})")
            for a in lista[:10]:
                linea = f"• {a['nombre'] or '(sin nombre)'}"
                if a["tel"]:
                    linea += f" · {a['tel']}"
                if est == "en_capacitacion" and a["vistos"] is not None:
                    dia = a["vistos"] // 2
                    linea += f" · día {dia}/6"
                if a["conjunto"] and est in (
                    "autorizacion_pendiente", "autorizada",
                    "kit_pendiente", "kit_enviado",
                ):
                    linea += f" · {a['conjunto']}"
                partes.append(linea)
            if len(lista) > 10:
                partes.append(f"  … y {len(lista) - 10} más")
            partes.append("")
        partes.append("¡Vamos a por eso! 💜🚀")
        msg = "\n".join(partes)
        petra_wa.send_text(vale_tel, msg)
        log.info("[Scheduler] briefing_valentina: enviado (%d agentes)", total)
    except Exception:
        log.exception("[Scheduler] briefing_valentina fallo")


def _petra_control_calidad():
    try:
        from app import db as _db, petra_core
        with _db._conexion_directa(timeout=30) as conn:
            out = petra_core.control_calidad_inventario(conn)
        log.info("[Scheduler] petra_control_calidad: %s", out)
    except Exception:
        log.exception("[Scheduler] petra_control_calidad fallo")


# Sprint 9 — escalado automático de casos de soporte (Flujo 7)
def _petra_escalar_casos():
    try:
        from app import db as _db, petra_core
        with _db._conexion_directa(timeout=15) as conn:
            escalados = petra_core.escalar_casos_vencidos(conn)
        if escalados:
            log.warning("[Scheduler] petra_escalar_casos: %d escalados: %s",
                        len(escalados), escalados)
    except Exception:
        log.exception("[Scheduler] petra_escalar_casos fallo")


# Sprint 10 — recordatorios de visitas próximas (Flujo 5)
def _petra_recordatorios_visitas():
    try:
        from app import db as _db, petra_core
        with _db._conexion_directa(timeout=15) as conn:
            n = petra_core.visitas_proximas_a_recordar(conn, horas_antes=24)
        if n:
            log.info("[Scheduler] petra_recordatorios_visitas: %d encoladas", n)
    except Exception:
        log.exception("[Scheduler] petra_recordatorios_visitas fallo")


# Sprint 13 — reintentos de integraciones externas (Flujo 13)
def _petra_retry_integraciones():
    """Toma errores con proximo_intento_at vencido y los re-ejecuta a través
    de petra_core.reintentar_integracion. Resuelve al éxito, re-encola con
    backoff al fallo (dead_letter cuando se agota max_intentos)."""
    try:
        from app import db as _db, petra_core
        with _db._conexion_directa(timeout=15) as conn:
            rows = petra_core.errores_pendientes_de_retry(conn, limit=50)
            # Marcar reintentando primero (lock lógico) para no duplicar
            # el envío si una segunda corrida del scheduler se superpone.
            ids = [r[0] for r in rows]
            if ids:
                conn.execute(
                    "UPDATE petra_integracion_errores SET estado='reintentando', updated_at=NOW() WHERE id = ANY(%s)",
                    (ids,),
                )
        for (eid, prov, op, _ent_t, _ent_id, payload, intentos) in rows:
            log.info("[Scheduler] retry integracion id=%s %s/%s intento=%s",
                     eid, prov, op, intentos + 1)
            ok, nota = petra_core.reintentar_integracion(
                eid, prov, op, payload, intentos
            )
            with _db._conexion_directa(timeout=10) as conn:
                if ok:
                    petra_core.resolver_error_integracion(conn, eid, nota=nota)
                else:
                    petra_core.registrar_error_integracion(
                        conn,
                        proveedor=prov,
                        operacion=op,
                        error_mensaje=nota,
                        entidad_tipo=_ent_t,
                        entidad_id=_ent_id,
                        payload=payload,
                    )
    except Exception:
        log.exception("[Scheduler] petra_retry_integraciones fallo")


# Fase D — pagos de arriendo mensuales
def _petra_generar_pagos_arriendo():
    try:
        from app import db as _db, petra_core
        with _db._conexion_directa(timeout=20) as conn:
            res = petra_core.generar_pagos_mes(conn)
        log.info("[Scheduler] petra_generar_pagos_arriendo: %s", res)
    except Exception:
        log.exception("[Scheduler] petra_generar_pagos_arriendo fallo")


# Fase A — nudge a autorizaciones admin estancadas (3/7/14 días)
def _petra_nudge_autorizaciones():
    """Encola un recordatorio al agente para autorizaciones en estado
    'kit_enviado' o 'en_gestion' que lleven 3/7/14 días sin actualización."""
    try:
        from app import db as _db
        import json as _json
        with _db._conexion_directa(timeout=20) as conn:
            rows = conn.execute(
                """SELECT a.id, a.agente_id, c.telefono, a.conjunto_nombre,
                          EXTRACT(DAY FROM NOW() - a.updated_at)::int AS dias
                   FROM petra_autorizaciones_admin a
                   JOIN petra_contactos c ON c.id = a.agente_id
                   WHERE a.estado IN ('kit_enviado','en_gestion')
                     AND EXTRACT(DAY FROM NOW() - a.updated_at)::int IN (3,7,14)
                   ORDER BY a.updated_at ASC"""
            ).fetchall()
            for (aid, agente_id, tel, conjunto, dias) in rows:
                texto = (
                    f"Hola 👋 Han pasado {dias} días desde que te mandamos el "
                    f"material para el administrador de {conjunto}. "
                    f"¿Cómo va? Cuéntame si pudiste hablar con él."
                )
                payload = {"tipo_mensaje": "buttons", "texto": texto,
                           "buttons": [
                               {"id": f"AUTH_{aid}_APROBADA", "title": "Ya aprobaron"},
                               {"id": f"AUTH_{aid}_EN_GESTION", "title": "Sigo en eso"},
                               {"id": f"AUTH_{aid}_RECHAZADA", "title": "No se pudo"},
                           ]}
                conn.execute(
                    """INSERT INTO petra_outbound_queue
                       (contacto_id, telefono, tipo, payload, origen, estado)
                       VALUES (%s,%s,'buttons',%s::jsonb,'nudge_autorizacion','pendiente')""",
                    (agente_id, tel, _json.dumps(payload, ensure_ascii=False)),
                )
                conn.execute(
                    "UPDATE petra_autorizaciones_admin SET updated_at=NOW() WHERE id=%s",
                    (aid,),
                )
        if rows:
            log.info("[Scheduler] petra_nudge_autorizaciones: %d enviados", len(rows))
    except Exception:
        log.exception("[Scheduler] petra_nudge_autorizaciones fallo")


def _petra_evaluar_nudges():
    """FASE F — Pasada horaria del motor de nudges. Encuentra agentes
    atascadas por X horas en una fase y les manda el nudge configurado."""
    try:
        from app.petra_agents import nudges
        reglas, enviados = nudges.evaluar_y_enviar()
        if enviados:
            log.info("[Scheduler] nudges: %d reglas → %d mensajes enviados",
                     reglas, enviados)
    except Exception:
        log.exception("[Scheduler] evaluar_nudges fallo")


def _petra_evaluar_citas_pendientes():
    """M5.A — Cadencia agresiva para 'activa + cita_pendiente'.
    5min x3 → 1h x6 → 24h, pausado fin de semana/feriados CO y fuera 8-20."""
    try:
        from app.petra_agents import nudges
        enviados = nudges.evaluar_citas_pendientes()
        if enviados:
            log.info("[Scheduler] nudges:cita: %d enviados", enviados)
    except Exception:
        log.exception("[Scheduler] evaluar_citas_pendientes fallo")


def _petra_recordatorios_automaticos():
    """Dispara _enviar_recordatorio_retorno (= 📣 Recordar del panel)
    para agentes atascadas >72h en fase accionable sin OUT reciente."""
    if os.environ.get("PETRA_NUDGES_AUTO_PAUSADO", "").lower() in ("1", "true", "yes"):
        log.info("[Scheduler] recordatorios-auto: PAUSADO via env PETRA_NUDGES_AUTO_PAUSADO")
        return
    try:
        from app.petra_agents import nudges
        candidatas, enviados = nudges.evaluar_recordatorios_automaticos()
        if enviados:
            log.info("[Scheduler] recordatorios-auto: %d candidatas → %d enviados",
                     candidatas, enviados)
    except Exception:
        log.exception("[Scheduler] recordatorios_automaticos fallo")


def _petra_tc_queue_procesar():
    """Reintenta cada 2 min los mensajes de la queue toolcalling (LLM caído).
    Cuando el LLM responde, continúa la conversación donde quedó."""
    try:
        from app.petra_agents import toolcalling_queue as _tcq
        n = _tcq.procesar_pendientes()
        if n:
            log.info("[Scheduler] tc-queue: %d mensajes resueltos", n)
    except Exception:
        log.exception("[Scheduler] tc-queue fallo")


def _petra_auto_marcar_kits_enviados():
    """Autonomía kit: pasadas N horas (PETRA_KIT_AUTOENVIO_HORAS, default 24)
    desde que la agente completó su dirección, la pasamos auto a estado
    kit_enviado y disparamos el mismo mensaje+video+botón QR que haría un
    humano desde el panel. Esto reemplaza el "humano marca enviado"."""
    import os as _os
    import datetime as _dt
    import json as _json
    import time as _tm
    from app import db as _db
    from app import petra_wa as _pwa
    from app.petra_agents.textos import t as _t
    try:
        horas = int(_os.environ.get("PETRA_KIT_AUTOENVIO_HORAS", "24"))
    except (ValueError, TypeError):
        horas = 24
    corte = _dt.datetime.utcnow() - _dt.timedelta(hours=horas)
    try:
        with _db._conexion_directa(timeout=15) as conn:
            rows = conn.execute(
                "SELECT c.id, c.telefono, r.metadata "
                "FROM petra_contactos c "
                "JOIN petra_contacto_roles r "
                "  ON r.contacto_id=c.id AND r.rol='agente_petra' "
                "WHERE r.metadata->>'estado_agente' = 'kit_pendiente' "
                "  AND r.metadata->>'direccion_capturada_at' IS NOT NULL "
                "  AND (r.metadata->>'direccion_capturada_at')::timestamp <= %s",
                (corte,),
            ).fetchall()
    except Exception:
        log.exception("[Scheduler] auto_marcar_kits query fallo")
        return
    if not rows:
        return
    enviados = 0
    for cid, telefono, meta in rows:
        meta = dict(meta or {})
        # Doble-check para no pasar sin dirección capturada
        direccion = meta.get("direccion") or {}
        direccion_txt = meta.get("direccion_texto") or direccion.get("completa")
        tiene_direccion_vieja = all(direccion.get(c) for c in ("torre", "apto", "barrio", "ciudad"))
        if not direccion_txt and not tiene_direccion_vieja:
            continue
        try:
            # 1) estado → kit_enviado
            meta["estado_agente"] = "kit_enviado"
            meta["kit_enviado_at"] = _dt.datetime.utcnow().isoformat()
            meta["kit_enviado_auto"] = True
            with _db._conexion_directa(timeout=10) as conn:
                conn.execute(
                    "UPDATE petra_contacto_roles SET metadata=%s::jsonb, "
                    "updated_at=NOW() WHERE contacto_id=%s AND rol='agente_petra'",
                    (_json.dumps(meta), cid),
                )
                # Cargar QR + video (idéntico a kit_marcar_enviado del panel)
                qr_url = None
                try:
                    qr_row = conn.execute(
                        "SELECT e.qr_slug FROM petra_edificios e "
                        "JOIN petra_contacto_roles r "
                        "  ON r.edificio_id = e.id AND r.contacto_id = %s "
                        "  AND r.rol = 'agente_petra' "
                        "WHERE e.qr_slug IS NOT NULL LIMIT 1",
                        (cid,),
                    ).fetchone()
                    if qr_row and qr_row[0]:
                        _base = os.environ.get("PUBLIC_BASE_URL", "https://panel.soypetra.com").rstrip("/")
                        qr_url = f"{_base}/qr/{qr_row[0]}"
                except Exception:
                    pass
                vid_row = conn.execute(
                    "SELECT titulo, url FROM petra_contenidos "
                    "WHERE tipo='video_como_usar_qr' AND activo=TRUE "
                    "ORDER BY orden LIMIT 1"
                ).fetchone()
            # 2) Envío de mensajes. Usamos _sm para que respete media/botones/
            #    extras adjuntos al mensaje desde el panel.
            from app.petra_agents.flow_onboarding_agente import _sm as _sm_flow
            _sm_flow(telefono,
                "activacion.msg_kit_enviado",
                fallback=(
                    "📦 *¡Tu kit ya está en camino!*\n\n"
                    "Dentro vas a encontrar tu QR + un regalito 💜. "
                    "Cuando lo recibas, instalá el QR en la cartelera del "
                    "conjunto o donde lo autorizó el administrador.\n\n"
                    "Te paso un video rápido con el paso a paso 👇"
                ),
            )
            _tm.sleep(1)
            if vid_row:
                _pwa.send_media_o_texto(telefono, vid_row[0], vid_row[1])
                _tm.sleep(2)
            if qr_url:
                _pwa.send_text(telefono, f"🔗 Tu QR único: {qr_url}")
                _tm.sleep(1)
            _pwa.send_buttons(telefono, _t(
                "activacion.msg_qr_boton",
                fallback="Cuando lo tengas instalado, pulsá el botón 👇",
            ), [{"id": "ONBAG_QR_INSTALADO", "title": "✅ Ya instalé el QR"}])
            enviados += 1
            log.info("[Scheduler] auto_kit_enviado tel=%s cid=%s horas=%s",
                     telefono, cid, horas)
        except Exception:
            log.exception("[Scheduler] auto_marcar_kits fallo cid=%s", cid)
    if enviados:
        log.info("[Scheduler] auto_marcar_kits: %d agentes avanzadas a kit_enviado",
                 enviados)


def _petra_cerrar_sesiones_inactivas():
    """Cierra sesiones conversacionales con inactividad > PETRA_SESION_INACTIVIDAD_MIN
    (default 5). Envía despedida al user y marca cerrada_at."""
    try:
        from app.petra_agents import sesion
        n = sesion.cerrar_inactivas_y_avisar()
        if n:
            log.info("[Scheduler] cerradas %d sesiones por inactividad", n)
    except Exception:
        log.exception("[Scheduler] cerrar_sesiones_inactivas fallo")


# =============================================================================
# Capacitación diaria de agentes Petra (cron 8am Bogotá)
# =============================================================================


def _petra_enviar_capacitacion_diaria(ignorar_dedup_fecha=False):
    """Para cada agente en capacitación activa, envía los 2 videos del
    día siguiente SOLO si ya confirmó los del día anterior.

    ignorar_dedup_fecha: si True, bypasea la regla "no mandar 2 veces el
    mismo día". Útil para pruebas y re-disparos admin desde el panel.

    Kill switch: env var PETRA_CRON_CAPACITACION_OFF=true salta el job sin
    hacer nada. Útil para pausar envíos durante pruebas o incidentes sin
    tocar código. Para reactivar: borrar la env var (o setearla vacía).

    Reglas:
      - Solo rol=agente_petra con estado_agente IN ('esperando_capacitacion_dia1',
        'en_capacitacion').
      - Respeta metadata.bot_pausado=true → skip.
      - Respeta opt_out → skip.
      - Avance: envía día N+1 solo si videos_vistos >= N*2 (confirmó
        'LISTO' por cada video del día anterior).
      - Dedup por fecha: si cap_ultimo_envio_fecha == hoy_bogota → skip
        (idempotente ante reinicios del scheduler).
      - Silencioso si no hay 2 videos cargados en petra_contenidos para
        el día que corresponde: log y skip.
      - Al enviar día 1 por primera vez, cambia estado_agente a
        'en_capacitacion' (desde 'esperando_capacitacion_dia1').
    """
    if (os.environ.get("PETRA_CRON_CAPACITACION_OFF") or "").strip().lower() in ("1", "true", "yes"):
        log.info("[cap-cron] deshabilitado por PETRA_CRON_CAPACITACION_OFF — skip")
        return
    import datetime as _dt
    import json as _json
    import time as _time
    try:
        from zoneinfo import ZoneInfo
    except Exception:
        log.exception("[cap-cron] zoneinfo no disponible")
        return
    try:
        from app import db as _db, petra_wa
    except Exception:
        log.exception("[cap-cron] imports fallaron")
        return

    hoy_bogota = _dt.datetime.now(ZoneInfo("America/Bogota")).date().isoformat()
    try:
        with _db._conexion_directa(timeout=15) as conn:
            cur = conn.execute(
                "SELECT c.id, c.telefono, r.metadata "
                "FROM petra_contactos c "
                "JOIN petra_contacto_roles r ON r.contacto_id = c.id "
                "WHERE r.rol = 'agente_petra' "
                "  AND r.metadata->>'estado_agente' IN "
                "      ('esperando_capacitacion_dia1','en_capacitacion') "
                "  AND COALESCE(r.metadata->>'bot_pausado','false') <> 'true' "
                "  AND COALESCE(c.opt_out, FALSE) = FALSE"
            )
            agentes = cur.fetchall()
    except Exception:
        log.exception("[cap-cron] consulta de agentes fallo")
        return

    log.info("[cap-cron] evaluando %s agentes", len(agentes))
    enviados = 0
    for row in agentes:
        cid, tel, meta = row[0], row[1], row[2] or {}
        try:
            with _db._conexion_directa(timeout=15) as conn:
                ok = _cap_enviar_para_agente(conn, cid, tel, meta, hoy_bogota,
                                             petra_wa, _time, _json,
                                             ignorar_dedup_fecha=ignorar_dedup_fecha)
                if ok:
                    enviados += 1
        except Exception:
            log.exception("[cap-cron] fallo para tel=%s", tel)
    log.info("[cap-cron] enviados: %s/%s", enviados, len(agentes))


def _cap_enviar_para_agente(conn, cid, telefono, meta, hoy_iso,
                            petra_wa, _time, _json,
                            ignorar_dedup_fecha=False):
    """Procesa una agente. Devuelve True si envió videos hoy.

    Flow version (meta.cap_version):
      v1 (default): 12 videos / 6 días. Todos los días son video_capacitacion.
      v2: 14 videos / 7 días. Día 1 = bienvenida+proximos_pasos;
          días 2-7 = video_capacitacion offset (dia-2)*2.
    """
    cap_v = int(meta.get("cap_version", 1) or 1)
    dia_enviado = int(meta.get("cap_dia_enviado", 0) or 0)
    videos_vistos = int(meta.get("videos_vistos", 0) or 0)
    max_dia = 7 if cap_v >= 2 else 6

    # Terminó capacitación
    if dia_enviado >= max_dia:
        return False

    # Regla "solo avanza si confirmó": esperamos LISTO por los anteriores
    if videos_vistos < dia_enviado * 2:
        return False

    # Dedup por fecha (saltable solo desde el endpoint admin para pruebas)
    if not ignorar_dedup_fecha and meta.get("cap_ultimo_envio_fecha") == hoy_iso:
        return False

    dia_a_enviar = dia_enviado + 1
    # Resolver qué videos corresponden al día según cap_version
    if cap_v >= 2 and dia_a_enviar == 1:
        row_b = conn.execute(
            "SELECT titulo, url FROM petra_contenidos "
            "WHERE tipo='bienvenida' AND activo=TRUE ORDER BY orden LIMIT 1"
        ).fetchone()
        row_p = conn.execute(
            "SELECT titulo, url FROM petra_contenidos "
            "WHERE tipo='proximos_pasos' AND activo=TRUE ORDER BY orden LIMIT 1"
        ).fetchone()
        videos = [r for r in (row_b, row_p) if r]
    else:
        offset_dia = (dia_a_enviar - 2) if cap_v >= 2 else (dia_a_enviar - 1)
        offset = offset_dia * 2
        cur = conn.execute(
            "SELECT titulo, url FROM petra_contenidos "
            "WHERE tipo='video_capacitacion' AND activo=TRUE "
            "ORDER BY orden LIMIT 2 OFFSET %s", (offset,),
        )
        videos = cur.fetchall()
    if len(videos) < 2:
        log.info("[cap-cron] día %s (v%s) sin 2 videos cargados — skip tel=%s",
                 dia_a_enviar, cap_v, telefono)
        return False

    # Enviar los 2 videos del día + CTA. Si el primer envío cae en
    # whitelist_skip (dry-run), abortamos sin actualizar metadata — la
    # agente no vio nada, no hay avance real.
    primera = petra_wa.send_media_o_texto(telefono, videos[0][0], videos[0][1])
    if primera.get("whitelist_skip"):
        log.info("[cap-cron] whitelist bloquea tel=%s — no se actualiza metadata",
                 telefono)
        return False
    _time.sleep(2)
    petra_wa.send_media_o_texto(telefono, videos[1][0], videos[1][1])
    _time.sleep(2)
    from app.petra_agents.textos import t as _t_textos, boton as _t_textos_boton
    petra_wa.send_buttons(telefono, _t_textos(
        "capacitacion.msg_cron_diario",
        fallback=(
            "🎬✨ *¡Nuevo día de capacitación!*\n\n"
            "Acá te dejo los 2 videos del día *{dia_a_enviar} de {max_dia}* 💜\n\n"
            "Mirálos con calma, cuando puedas — ni muy rápido ni muy lento. "
            "Aprendé a tu ritmo, pausá si lo necesitás, y volvé cuando estés lista.\n\n"
            "Cada video que ves te acerca un paso más a ser una Agente Petra "
            "experta en tu edificio 🏢💪\n\n"
            "Cuando los termines, apretá el botón 👇"
        ),
        dia_a_enviar=dia_a_enviar, max_dia=max_dia,
    ), [
        {"id": "ONBAG_LISTO",
         "title": _t_textos_boton("ONBAG_LISTO", "✅ Listo")},
    ])

    # Actualizar metadata
    meta["cap_dia_enviado"] = dia_a_enviar
    meta["cap_ultimo_envio_fecha"] = hoy_iso
    if meta.get("estado_agente") == "esperando_capacitacion_dia1":
        meta["estado_agente"] = "en_capacitacion"
    conn.execute(
        "UPDATE petra_contacto_roles SET metadata = %s::jsonb "
        "WHERE contacto_id = %s AND rol = 'agente_petra'",
        (_json.dumps(meta), cid),
    )
    log.info("[cap-cron] enviado día %s (v%s) a tel=%s", dia_a_enviar, cap_v, telefono)
    return True


def _petra_nudge_viernes_disponibles():
    """Cada viernes 9am Bogotá, pregunta a cada propietario con inmuebles
    activos (publicados vía Petra) si siguen disponibles. Mensaje con
    botones Sí / Ya no disponible por inmueble.

    Pausable con env PETRA_VIERNES_DISPONIBLE_PAUSADO=1.
    """
    try:
        from app.petra_panel import _flag
        if not _flag("disparador_viernes_propietarios", default=True):
            log.info("[viernes-disp] flag petra_flags.disparador_viernes_propietarios OFF.")
            return
    except Exception:
        pass
    if _disparador_pausado("viernes_disponible",
                            env_fallback="PETRA_VIERNES_DISPONIBLE_PAUSADO"):
        log.info("[viernes-disp] pausado.")
        return
    try:
        from app import db as _db, petra_wa as _pwa
    except Exception:
        log.exception("[viernes-disp] import fallo.")
        return

    enviados = 0
    try:
        with _db._conexion_directa(timeout=20) as conn:
            rows = conn.execute(
                "SELECT iv.id, iv.tipo, iv.nro, iv.operacion, iv.precio, "
                "       iv.propietario_telefono, cv.nombre AS conjunto_nombre "
                "  FROM inmuebles_visitante iv "
                "  JOIN conjuntos_visitante cv ON cv.id = iv.conjunto_id "
                " WHERE iv.activo = TRUE "
                "   AND iv.fuente = 'petra' "
                "   AND iv.propietario_telefono IS NOT NULL "
                "   AND iv.propietario_telefono <> '' "
                " ORDER BY iv.propietario_telefono, iv.id"
            ).fetchall()
            for r in rows:
                iid, tipo, nro, operacion, precio, tel, conj = r
                tipo_cap = (tipo or "inmueble").capitalize()
                nro_txt = (f" #{nro}" if nro and nro != "(sin especificar)"
                           else "")
                precio_txt = ""
                try:
                    if precio:
                        p = int(precio)
                        if operacion == "venta" and p >= 1_000_000:
                            precio_txt = f" · ${p // 1_000_000}M"
                        else:
                            precio_txt = f" · ${p:,}"
                except Exception:
                    pass
                body = (
                    f"🏠 *{tipo_cap}{nro_txt}* en {conj}{precio_txt}\n\n"
                    "¿Sigue disponible este inmueble para "
                    f"{operacion}?"
                )
                try:
                    _pwa.send_message(tel, {
                        "type": "buttons",
                        "text": body,
                        "buttons": [
                            {"id": f"VIS_INM_DISP:{iid}",
                             "title": "✅ Sí, disponible"},
                            {"id": f"VIS_INM_NODISP:{iid}",
                             "title": "❌ Ya no"},
                        ],
                    })
                    enviados += 1
                except Exception:
                    log.exception(
                        "[viernes-disp] fallo tel=%s inm=%s", tel, iid)
    except Exception:
        log.exception("[viernes-disp] query/loop fallo")

    log.info("[viernes-disp] mensajes enviados: %s", enviados)


def _petra_nudge_buscador_seguimiento():
    """Cada día 10:30am Bogotá, pregunta a buscadores (que pidieron contacto
    con algún propietario) si siguen buscando o ya encontraron vivienda.

    Dispara 5+ días después de su última solicitud de contacto. Evita
    re-enviar marcando el timestamp en petra_contactos.meta.ultimo_fup_busc.

    Pausable con env PETRA_BUSCADOR_FOLLOWUP_PAUSADO=1.
    """
    try:
        from app.petra_panel import _flag
        if not _flag("disparador_buscador_seguimiento", default=True):
            log.info("[busc-fup] flag petra_flags.disparador_buscador_seguimiento OFF.")
            return
    except Exception:
        pass
    if _disparador_pausado("buscador_followup",
                            env_fallback="PETRA_BUSCADOR_FOLLOWUP_PAUSADO"):
        log.info("[busc-fup] pausado.")
        return
    try:
        from app import db as _db, petra_wa as _pwa
        import json as _json
    except Exception:
        log.exception("[busc-fup] import fallo.")
        return

    enviados = 0
    try:
        with _db._conexion_directa(timeout=20) as conn:
            # Buscadores con solicitud hace >=5 días y <=30 (ventana para
            # no molestar a gente de hace meses), con nada posterior más
            # reciente que el último follow-up.
            rows = conn.execute(
                """
                SELECT vc.telefono, MAX(vc.creado_en) AS ultimo_pedido,
                       pc.meta->>'ultimo_fup_busc' AS ultimo_fup
                  FROM visitante_contactos vc
                  JOIN petra_contactos pc ON pc.telefono = vc.telefono
                 WHERE vc.telefono IS NOT NULL AND vc.telefono <> ''
                 GROUP BY vc.telefono, pc.meta
                HAVING MAX(vc.creado_en) BETWEEN
                       NOW() - INTERVAL '30 days' AND NOW() - INTERVAL '5 days'
                   AND (pc.meta->>'ultimo_fup_busc' IS NULL
                        OR (pc.meta->>'ultimo_fup_busc')::timestamptz
                            < MAX(vc.creado_en))
                """
            ).fetchall()
            for r in rows:
                tel, _ultimo, _prev_fup = r
                body = (
                    "👋 ¡Hola! Hace unos días pediste hablar con el "
                    "dueño de un inmueble en Petra.\n\n"
                    "¿Seguís buscando vivienda o ya encontraste algo?"
                )
                try:
                    _pwa.send_message(tel, {
                        "type": "buttons",
                        "text": body,
                        "buttons": [
                            {"id": "VIS_BUSC_SIGO",
                             "title": "🔎 Sigo buscando"},
                            {"id": "VIS_BUSC_ENCONTRE",
                             "title": "✅ Ya encontré"},
                        ],
                    })
                    # Marcar follow-up enviado en meta.
                    cur = conn.execute(
                        "SELECT meta FROM petra_contactos WHERE telefono=%s",
                        (tel,),
                    ).fetchone()
                    m = dict(cur[0] or {}) if cur and cur[0] else {}
                    from datetime import datetime, timezone
                    m["ultimo_fup_busc"] = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        "UPDATE petra_contactos SET meta=%s::jsonb "
                        " WHERE telefono=%s",
                        (_json.dumps(m), tel),
                    )
                    enviados += 1
                except Exception:
                    log.exception("[busc-fup] fallo tel=%s", tel)
    except Exception:
        log.exception("[busc-fup] query/loop fallo")

    log.info("[busc-fup] mensajes enviados: %s", enviados)


def _petra_nudge_mejora_busqueda():
    """N minutos después de que un buscador pidió hablar con el dueño,
    le envía un mensaje pidiendo 3 datos (zona, presupuesto, m²) para
    mejorar futuras recomendaciones.

    N configurable en petra_disparadores.delay_minutos (default 15).
    Pausable: toggle en el panel o PETRA_MEJORA_BUSQUEDA_PAUSADO=1.
    """
    try:
        from app.petra_panel import _flag
        if not _flag("disparador_mejora_busqueda", default=True):
            return
    except Exception:
        pass
    if _disparador_pausado("mejora_busqueda",
                            env_fallback="PETRA_MEJORA_BUSQUEDA_PAUSADO"):
        return
    try:
        from app import db as _db, petra_wa as _pwa
        import json as _json
    except Exception:
        log.exception("[mejora-busq] import fallo.")
        return

    # Lee delay_minutos del disparador (fallback 15).
    delay_min = 15
    try:
        with _db._conexion_directa(timeout=5) as conn:
            row = conn.execute(
                "SELECT delay_minutos FROM petra_disparadores WHERE id=%s",
                ("mejora_busqueda",),
            ).fetchone()
            if row and row[0]:
                delay_min = int(row[0])
    except Exception:
        pass

    enviados = 0
    try:
        with _db._conexion_directa(timeout=20) as conn:
            # Buscadores con contacto solicitado hace >= delay_min minutos
            # pero <= delay_min + 15 (ventana de gracia), que no hayan
            # recibido ya este mensaje.
            rows = conn.execute(
                """
                SELECT vc.telefono, MAX(vc.creado_en) AS ultimo
                  FROM visitante_contactos vc
                  JOIN petra_contactos pc ON pc.telefono = vc.telefono
                 WHERE vc.telefono IS NOT NULL AND vc.telefono <> ''
                 GROUP BY vc.telefono, pc.meta
                HAVING MAX(vc.creado_en) BETWEEN
                       NOW() - (%s::int || ' minutes')::interval - INTERVAL '15 minutes'
                       AND NOW() - (%s::int || ' minutes')::interval
                   AND (pc.meta->>'ultimo_mejora_busq' IS NULL
                        OR (pc.meta->>'ultimo_mejora_busq')::timestamptz
                            < MAX(vc.creado_en))
                """,
                (delay_min, delay_min),
            ).fetchall()
            for r in rows:
                tel, _ultimo = r
                try:
                    _pwa.send_message(tel, {
                        "type": "text",
                        "text": (
                            "✨ *Petra busca por ti!*\n"
                            "🏠 Los próximos días te enviaremos inmuebles "
                            "similares para ayudarte a encontrar más "
                            "rápido lo que buscas."
                        ),
                    })
                    _pwa.send_message(tel, {
                        "type": "text",
                        "text": (
                            "Para mejorar nuestra búsqueda contanos "
                            "estas 3 cosas:\n\n"
                            "1. 📍 *Zona*\n"
                            "2. 💰 *Presupuesto*\n"
                            "3. 📐 *Metros cuadrados*"
                        ),
                    })
                    cur = conn.execute(
                        "SELECT meta FROM petra_contactos WHERE telefono=%s",
                        (tel,),
                    ).fetchone()
                    m = dict(cur[0] or {}) if cur and cur[0] else {}
                    from datetime import datetime, timezone
                    m["ultimo_mejora_busq"] = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        "UPDATE petra_contactos SET meta=%s::jsonb "
                        " WHERE telefono=%s",
                        (_json.dumps(m), tel),
                    )
                    enviados += 1
                except Exception:
                    log.exception("[mejora-busq] fallo tel=%s", tel)
    except Exception:
        log.exception("[mejora-busq] query/loop fallo")

    if enviados:
        log.info("[mejora-busq] mensajes enviados: %s", enviados)


# =============================================================================
# EXPERIENCIA 4 — alertas sobre métricas en vivo
# =============================================================================

def _petra_chequear_alertas_metricas():
    """Cada 5 min: scan petra_paso_eventos última hora, agrupa por etapa,
    si alguna cae por debajo del umbral (% éxito < 80 con 5+ eventos),
    notifica al operador via WhatsApp.

    Cooldown por etapa: no re-alerta la misma etapa en <1h (evita flood).
    El cooldown se guarda en petra_meta.
    """
    try:
        from app import db as _db, petra_wa as _pwa
        import json as _json
    except Exception:
        log.exception("[alertas] import fallo.")
        return

    destino = (os.environ.get("PETRA_OPERADOR_PHONE") or "").strip()
    if not destino:
        log.info("[alertas] PETRA_OPERADOR_PHONE no configurado — skip.")
        return

    # Query: etapas con problemas en última hora
    sql = """
      SELECT etapa,
             COUNT(*)                                    AS total,
             COUNT(*) FILTER (WHERE resultado='ok')      AS ok,
             COUNT(*) FILTER (WHERE resultado='fallo')   AS fallo,
             (SELECT error FROM petra_paso_eventos p2
               WHERE p2.etapa = p.etapa
                 AND p2.resultado = 'fallo'
                 AND p2.ts > NOW() - INTERVAL '1 hour'
               ORDER BY p2.ts DESC LIMIT 1)              AS ultimo_error
        FROM petra_paso_eventos p
       WHERE ambiente = 'prod'
         AND ts > NOW() - INTERVAL '1 hour'
       GROUP BY etapa
      HAVING COUNT(*) >= 5
         AND (COUNT(*) FILTER (WHERE resultado='ok'))::float / COUNT(*) < 0.80
    """
    try:
        with _db._conexion_directa(timeout=5) as conn:
            rows = conn.execute(sql).fetchall()
            # Leer cooldowns ya enviados
            meta_row = conn.execute(
                "SELECT valor FROM meta WHERE clave='alertas_metricas_cooldown'"
            ).fetchone()
            cooldowns = _json.loads(meta_row[0]) if meta_row and meta_row[0] else {}
    except Exception:
        log.exception("[alertas] query fallo — skip.")
        return

    import time as _tm
    ahora = _tm.time()
    nuevas_alertas = []
    for r in rows:
        etapa, total, ok, fallo, ult_err = r[0], r[1], r[2], r[3], r[4]
        ult = cooldowns.get(etapa, 0)
        if ahora - ult < 3600:  # 1h cooldown
            continue
        pct_ok = int(ok * 100 / total) if total else 0
        nuevas_alertas.append({
            "etapa": etapa, "total": total, "ok": ok, "fallo": fallo,
            "pct_ok": pct_ok, "ult_err": ult_err or "(sin detalle)"
        })
        cooldowns[etapa] = ahora

    if not nuevas_alertas:
        return

    # Armar texto consolidado
    lineas = [f"🚨 *Alerta métricas Petra*\n"]
    lineas.append(f"Etapas degradadas en última hora (prod):")
    for a in nuevas_alertas:
        lineas.append(
            f"\n• *{a['etapa']}*\n"
            f"  {a['pct_ok']}% éxito ({a['ok']}/{a['total']}) · {a['fallo']} fallos\n"
            f"  Último error: {a['ult_err'][:150]}"
        )
    lineas.append(
        f"\n\nRevisá /panel/petra/observabilidad para más detalle.\n"
        f"Cooldown 1h por etapa — si sigue, vuelvo a avisar."
    )
    texto = "\n".join(lineas)
    try:
        _pwa.send_text(destino, texto)
    except Exception:
        log.exception("[alertas] send fallo")
        return

    # Persistir cooldowns actualizados
    try:
        with _db._conexion_directa(timeout=5) as conn:
            conn.execute(
                "INSERT INTO meta (clave, valor) VALUES ('alertas_metricas_cooldown', %s) "
                "ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor, "
                "actualizado = NOW()",
                (_json.dumps(cooldowns),))
    except Exception:
        log.exception("[alertas] persist cooldowns fallo (no crítico)")

    log.info("[alertas] enviadas %s alertas.", len(nuevas_alertas))


# ---------------------------------------------------------------------------
# Pipeline inmuebles V2 — avance automático entre etapas vía Kapso
# ---------------------------------------------------------------------------

def _petra_pipeline_inmuebles_avanzar():
    """Avanza inmuebles entre etapas disparando plantillas vía Kapso.

    Reglas (3 días entre pasos, configurable con PETRA_PIPELINE_DELAY_DIAS):
      • nuevo → bienvenida (inmediato): inmueble activo con propietario_telefono
        y bienvenida_at NULL → envía template PETRA_TPL_BIENVENIDA, marca
        bienvenida_at=NOW().
      • bienvenida (>=3d, datos completos) → oferta_servicio: precio>0 y m2>0
        y ofrecer_petra_at NULL → template PETRA_TPL_OFRECER_SERVICIO.
      • oferta_servicio (>=3d) → oferta_credito: ofrecer_credito_at NULL →
        template PETRA_TPL_OFRECER_CREDITO.

    Pausable con env PETRA_PIPELINE_INMUEBLES_PAUSADO=1.
    Rate limit: PETRA_PIPELINE_BATCH envíos por tick (default 20).
    """
    import os as _os
    if (_os.environ.get("PETRA_PIPELINE_INMUEBLES_PAUSADO") or "").strip() == "1":
        return

    # Resuelve el nombre de plantilla por slot: meta.pipeline_tpl_<slot>
    # primero, env var como fallback.
    def _resolve_tpl(slot, env_var):
        try:
            from app import db as _db
            with _db._conexion_directa(timeout=5) as conn:
                row = conn.execute(
                    "SELECT valor FROM meta WHERE clave = %s",
                    (f"pipeline_tpl_{slot}",)).fetchone()
                if row and row[0]:
                    return (row[0] or "").strip()
        except Exception:
            pass
        return (_os.environ.get(env_var) or "").strip()

    tpl_bv = _resolve_tpl("bienvenida",      "PETRA_TPL_BIENVENIDA")
    tpl_os = _resolve_tpl("oferta_servicio", "PETRA_TPL_OFRECER_SERVICIO")
    tpl_oc = _resolve_tpl("oferta_credito",  "PETRA_TPL_OFRECER_CREDITO")
    lang    = (_os.environ.get("PETRA_TPL_LANG") or "es_CO").strip()

    # Teléfono de envío por slot (dropdown "Envío por" en Activados). Si
    # un slot tiene NULL, el pipeline NO manda esa plantilla. Es el
    # mecanismo que el admin usa para apagar un paso del pipeline sin
    # tocar código.
    _slot_phone = {"bienvenida": None, "servicio": None, "credito": None}
    try:
        from app import db as __db
        with __db._conexion_directa(timeout=5) as _c:
            for _sname, _pid in _c.execute(
                "SELECT slot, phone_number_id FROM template_slots"
            ).fetchall():
                _slot_phone[_sname] = (_pid or "").strip() or None
    except Exception:
        pass
    phone_bv = _slot_phone.get("bienvenida")
    phone_os = _slot_phone.get("servicio")
    phone_oc = _slot_phone.get("credito")
    try:
        delay_dias = int(_os.environ.get("PETRA_PIPELINE_DELAY_DIAS") or "3")
    except Exception:
        delay_dias = 3
    try:
        batch_max = int(_os.environ.get("PETRA_PIPELINE_BATCH") or "20")
    except Exception:
        batch_max = 20

    if not (tpl_bv or tpl_os or tpl_oc):
        log.info("[pipeline_inm] sin templates configuradas — nada que hacer.")
        return

    from app import db as _db
    from app import petra_kapso as _k
    if not _k._is_ready():
        log.warning("[pipeline_inm] Kapso no está listo (falta API_KEY/PHONE_ID).")
        return

    enviados = 0
    try:
        with _db._conexion_directa(timeout=10) as conn:
            # Candidatos paso 1 — bienvenida
            if tpl_bv and phone_bv and enviados < batch_max:
                rows = conn.execute(
                    "SELECT id, propietario_telefono, conjunto_id "
                    "  FROM inmuebles_visitante "
                    " WHERE activo = TRUE "
                    "   AND propietario_telefono IS NOT NULL "
                    "   AND propietario_telefono <> '' "
                    "   AND bienvenida_at IS NULL "
                    " ORDER BY creado_en DESC "
                    " LIMIT %s", (batch_max - enviados,)
                ).fetchall()
                for inm_id, tel, conj in rows:
                    if enviados >= batch_max:
                        break
                    # Dedupe (tel, conjunto): si ya le mandamos bienvenida
                    # a este propietario en este conjunto por otro inmueble,
                    # solo marcamos el timestamp local y no re-enviamos.
                    _dup = None
                    if conj and tel:
                        _dup = conn.execute(
                            "SELECT id FROM inmuebles_visitante "
                            " WHERE propietario_telefono = %s "
                            "   AND conjunto_id = %s "
                            "   AND id <> %s "
                            "   AND bienvenida_at IS NOT NULL LIMIT 1",
                            (tel, conj, inm_id)).fetchone()
                    if _dup:
                        conn.execute(
                            "UPDATE inmuebles_visitante "
                            "   SET bienvenida_at = NOW() WHERE id = %s",
                            (inm_id,))
                        conn.commit()
                        enviados += 1
                        log.info("[pipeline_inm] bienvenida dedup inm=%s "
                                 "ya enviado a tel=%s en conjunto=%s (inm=%s)",
                                 inm_id, tel, conj, _dup[0])
                        continue
                    r = _k.send_template(tel, tpl_bv, language=lang,
                                         phone_number_id_override=phone_bv)
                    if r.get("ok"):
                        conn.execute(
                            "UPDATE inmuebles_visitante "
                            "   SET bienvenida_at = NOW() WHERE id = %s",
                            (inm_id,))
                        conn.commit()
                        enviados += 1
                        log.info("[pipeline_inm] bienvenida inm=%s tel=%s", inm_id, tel)
                    else:
                        log.warning("[pipeline_inm] bienvenida fallo inm=%s body=%s",
                                    inm_id, r.get("body"))

            # Candidatos paso 2 — oferta_servicio (datos confirmados >=Nd)
            if tpl_os and phone_os and enviados < batch_max:
                rows = conn.execute(
                    "SELECT id, propietario_telefono, conjunto_id "
                    "  FROM inmuebles_visitante "
                    " WHERE activo = TRUE "
                    "   AND propietario_telefono IS NOT NULL "
                    "   AND propietario_telefono <> '' "
                    "   AND datos_confirmado_at IS NOT NULL "
                    "   AND datos_confirmado_at <= NOW() - (%s || ' days')::interval "
                    "   AND ofrecer_petra_at IS NULL "
                    "   AND mandato_at IS NULL "
                    " ORDER BY datos_confirmado_at ASC "
                    " LIMIT %s", (str(delay_dias), batch_max - enviados)
                ).fetchall()
                for inm_id, tel, conj in rows:
                    if enviados >= batch_max:
                        break
                    # Dedupe (tel, conjunto).
                    _dup = None
                    if conj and tel:
                        _dup = conn.execute(
                            "SELECT id FROM inmuebles_visitante "
                            " WHERE propietario_telefono = %s "
                            "   AND conjunto_id = %s "
                            "   AND id <> %s "
                            "   AND ofrecer_petra_at IS NOT NULL LIMIT 1",
                            (tel, conj, inm_id)).fetchone()
                    if _dup:
                        conn.execute(
                            "UPDATE inmuebles_visitante "
                            "   SET ofrecer_petra_at = NOW() WHERE id = %s",
                            (inm_id,))
                        conn.commit()
                        enviados += 1
                        log.info("[pipeline_inm] oferta_servicio dedup inm=%s "
                                 "ya enviado a tel=%s en conjunto=%s (inm=%s)",
                                 inm_id, tel, conj, _dup[0])
                        continue
                    r = _k.send_template(tel, tpl_os, language=lang,
                                         phone_number_id_override=phone_os)
                    if r.get("ok"):
                        conn.execute(
                            "UPDATE inmuebles_visitante "
                            "   SET ofrecer_petra_at = NOW() WHERE id = %s",
                            (inm_id,))
                        conn.commit()
                        enviados += 1
                        log.info("[pipeline_inm] oferta_servicio inm=%s tel=%s", inm_id, tel)
                    else:
                        log.warning("[pipeline_inm] oferta_servicio fallo inm=%s body=%s",
                                    inm_id, r.get("body"))

            # Candidatos paso 3 — oferta_credito (ofrecer_petra >=Nd)
            if tpl_oc and phone_oc and enviados < batch_max:
                rows = conn.execute(
                    "SELECT id, propietario_telefono, conjunto_id "
                    "  FROM inmuebles_visitante "
                    " WHERE activo = TRUE "
                    "   AND propietario_telefono IS NOT NULL "
                    "   AND propietario_telefono <> '' "
                    "   AND ofrecer_petra_at IS NOT NULL "
                    "   AND ofrecer_petra_at <= NOW() - (%s || ' days')::interval "
                    "   AND ofrecer_credito_at IS NULL "
                    "   AND mandato_at IS NULL "
                    " ORDER BY ofrecer_petra_at ASC "
                    " LIMIT %s", (str(delay_dias), batch_max - enviados)
                ).fetchall()
                for inm_id, tel, conj in rows:
                    if enviados >= batch_max:
                        break
                    # Dedupe (tel, conjunto).
                    _dup = None
                    if conj and tel:
                        _dup = conn.execute(
                            "SELECT id FROM inmuebles_visitante "
                            " WHERE propietario_telefono = %s "
                            "   AND conjunto_id = %s "
                            "   AND id <> %s "
                            "   AND ofrecer_credito_at IS NOT NULL LIMIT 1",
                            (tel, conj, inm_id)).fetchone()
                    if _dup:
                        conn.execute(
                            "UPDATE inmuebles_visitante "
                            "   SET ofrecer_credito_at = NOW() WHERE id = %s",
                            (inm_id,))
                        conn.commit()
                        enviados += 1
                        log.info("[pipeline_inm] oferta_credito dedup inm=%s "
                                 "ya enviado a tel=%s en conjunto=%s (inm=%s)",
                                 inm_id, tel, conj, _dup[0])
                        continue
                    r = _k.send_template(tel, tpl_oc, language=lang,
                                         phone_number_id_override=phone_oc)
                    if r.get("ok"):
                        conn.execute(
                            "UPDATE inmuebles_visitante "
                            "   SET ofrecer_credito_at = NOW() WHERE id = %s",
                            (inm_id,))
                        conn.commit()
                        enviados += 1
                        log.info("[pipeline_inm] oferta_credito inm=%s tel=%s", inm_id, tel)
                    else:
                        log.warning("[pipeline_inm] oferta_credito fallo inm=%s body=%s",
                                    inm_id, r.get("body"))

        if enviados:
            log.info("[pipeline_inm] tick OK — %s plantillas enviadas.", enviados)
    except Exception:
        log.exception("[pipeline_inm] error en tick.")


def _asistente_tick():
    """Job del asistente de borradores (app/asistente.py)."""
    try:
        from app import asistente
        asistente.tick()
    except Exception:
        log.exception("[asistente] tick fallo")


# ---------------------------------------------------------------------------
# Scheduler para el servicio petra-propietarios-prod (separación bot QR vs
# número Petra/Kapso). Solo registra los 3 crons del lado Kapso:
#   - _reconciliar_bienvenidas      (reconcilia estado funnel con Kapso)
#   - _petra_pipeline_inmuebles_avanzar  (envía plantillas vía Kapso)
#   - _asistente_tick               (borradores LLM al operador)
# Se llama desde app/propietarios_server.py; nunca desde app.server.
# ---------------------------------------------------------------------------
def iniciar_propietarios():
    global _scheduler
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        log.info("[Scheduler propietarios] Sin DATABASE_URL — no se inicia.")
        return
    if (os.environ.get("MODO_STAGING") or "").strip() == "1":
        log.info("[Scheduler propietarios] MODO_STAGING=1 — no se inicia.")
        return

    from apscheduler.schedulers.background import BackgroundScheduler
    _scheduler = BackgroundScheduler(timezone="America/Bogota")

    # Solo los 3 jobs de propietarios/Kapso.
    _scheduler.add_job(_reconciliar_bienvenidas, "interval", minutes=1,
                       id="reconciliar_bienvenidas",
                       max_instances=1, coalesce=True)
    _scheduler.add_job(_petra_pipeline_inmuebles_avanzar, "interval",
                       hours=1,
                       id="petra_pipeline_inmuebles",
                       max_instances=1, coalesce=True)
    _scheduler.add_job(_asistente_tick, "interval", seconds=30,
                       id="asistente_borradores",
                       max_instances=1, coalesce=True)

    _scheduler.start()
    log.info("[Scheduler propietarios] Iniciado — 3 jobs (bienvenidas, "
             "pipeline inmuebles, asistente borradores).")
    try:
        aplicar_horarios_al_boot()
    except Exception:
        log.exception("[Scheduler propietarios] aplicar_horarios_al_boot fallo (ignorable)")
