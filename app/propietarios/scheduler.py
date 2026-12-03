"""Scheduler del servicio PROPIETARIOS (número Petra vía Kapso).

Corre en `petra-propietarios-prod` (ver app/propietarios/server.py). Solo
los jobs del lado Kapso:
  - _reconciliar_bienvenidas           (reconcilia estado del funnel con Kapso)
  - _petra_pipeline_inmuebles_avanzar  (envía plantillas vía Kapso)
  - _asistente_tick                    (borradores LLM al operador)

Los crons del bot QR viven en app/scheduler.py. Este módulo no importa
nada del bot QR ni del panel (plan de separación, fase 0, paso 0.5).
"""
import logging
import os

log = logging.getLogger("petra")

_scheduler = None


def iniciar():
    """Arranca el scheduler de propietarios (3 jobs)."""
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
    registrar_jobs(_scheduler)
    _scheduler.start()
    log.info("[Scheduler propietarios] Iniciado — 3 jobs (bienvenidas, "
             "pipeline inmuebles, asistente borradores).")


def registrar_jobs(sched):
    """Agrega los 3 jobs de propietarios a `sched`.

    También lo usa app/scheduler.py mientras exista PROPIETARIOS_ENABLED=1
    (transición: el bot QR todavía puede correrlos)."""
    # Reconciliador de bienvenidas: sincroniza el funnel del panel con el
    # estado real de los mensajes (red de seguridad si el webhook pierde
    # algún status event). Idempotente.
    sched.add_job(_reconciliar_bienvenidas, "interval", minutes=1,
                  id="reconciliar_bienvenidas",
                  max_instances=1, coalesce=True)
    # Pipeline inmuebles V2: nuevo → bienvenida → oferta_servicio →
    # oferta_credito, 3 días entre pasos, plantillas vía Kapso. Pausable con
    # PETRA_PIPELINE_INMUEBLES_PAUSADO=1.
    sched.add_job(_petra_pipeline_inmuebles_avanzar, "interval", hours=1,
                  id="petra_pipeline_inmuebles",
                  max_instances=1, coalesce=True)
    # Asistente de respuestas: redacta borradores para el operador y aprende
    # de lo que él envía. Ver app/propietarios/asistente.py. Se apaga con el flag
    # asistente_borradores.
    sched.add_job(_asistente_tick, "interval", seconds=30,
                  id="asistente_borradores",
                  max_instances=1, coalesce=True)


# ---------------------------------------------------------------------------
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
    from app.propietarios.petra_kapso import _marcar_estado_bienvenida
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
                FROM propietarios.mensajes m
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
                    "SELECT valor FROM " + _db.tabla_meta(conn, 'panel') + " WHERE clave = %s",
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
    from app.propietarios import petra_kapso as _k
    if not _k._is_ready():
        log.warning("[pipeline_inm] Kapso no está listo (falta API_KEY/PHONE_ID).")
        return

    enviados = 0
    try:
        with _db._conexion_directa(timeout=10) as conn:
            # Candidatos paso 1 — bienvenida
            if tpl_bv and phone_bv and enviados < batch_max:
                rows = conn.execute(
                    "SELECT i.id, i.propietario_telefono, i.conjunto_id "
                    "  FROM inmuebles_visitante i "
                    "  JOIN propietarios.seguimiento s ON s.inmueble_id = i.id "
                    " WHERE i.activo = TRUE "
                    "   AND i.propietario_telefono IS NOT NULL "
                    "   AND i.propietario_telefono <> '' "
                    "   AND s.bienvenida_at IS NULL "
                    " ORDER BY i.creado_en DESC "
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
                            "SELECT i.id FROM inmuebles_visitante i "
                            "  JOIN propietarios.seguimiento s ON s.inmueble_id = i.id "
                            " WHERE i.propietario_telefono = %s "
                            "   AND i.conjunto_id = %s "
                            "   AND i.id <> %s "
                            "   AND s.bienvenida_at IS NOT NULL LIMIT 1",
                            (tel, conj, inm_id)).fetchone()
                    if _dup:
                        conn.execute(
                            "UPDATE propietarios.seguimiento "
                            "   SET bienvenida_at = NOW() WHERE inmueble_id = %s",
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
                            "UPDATE propietarios.seguimiento "
                            "   SET bienvenida_at = NOW() WHERE inmueble_id = %s",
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
                    "SELECT i.id, i.propietario_telefono, i.conjunto_id "
                    "  FROM inmuebles_visitante i "
                    "  JOIN propietarios.seguimiento s ON s.inmueble_id = i.id "
                    " WHERE i.activo = TRUE "
                    "   AND i.propietario_telefono IS NOT NULL "
                    "   AND i.propietario_telefono <> '' "
                    "   AND s.datos_confirmado_at IS NOT NULL "
                    "   AND s.datos_confirmado_at <= NOW() - (%s || ' days')::interval "
                    "   AND s.ofrecer_petra_at IS NULL "
                    "   AND s.mandato_at IS NULL "
                    " ORDER BY s.datos_confirmado_at ASC "
                    " LIMIT %s", (str(delay_dias), batch_max - enviados)
                ).fetchall()
                for inm_id, tel, conj in rows:
                    if enviados >= batch_max:
                        break
                    # Dedupe (tel, conjunto).
                    _dup = None
                    if conj and tel:
                        _dup = conn.execute(
                            "SELECT i.id FROM inmuebles_visitante i "
                            "  JOIN propietarios.seguimiento s ON s.inmueble_id = i.id "
                            " WHERE i.propietario_telefono = %s "
                            "   AND i.conjunto_id = %s "
                            "   AND i.id <> %s "
                            "   AND s.ofrecer_petra_at IS NOT NULL LIMIT 1",
                            (tel, conj, inm_id)).fetchone()
                    if _dup:
                        conn.execute(
                            "UPDATE propietarios.seguimiento "
                            "   SET ofrecer_petra_at = NOW() WHERE inmueble_id = %s",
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
                            "UPDATE propietarios.seguimiento "
                            "   SET ofrecer_petra_at = NOW() WHERE inmueble_id = %s",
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
                    "SELECT i.id, i.propietario_telefono, i.conjunto_id "
                    "  FROM inmuebles_visitante i "
                    "  JOIN propietarios.seguimiento s ON s.inmueble_id = i.id "
                    " WHERE i.activo = TRUE "
                    "   AND i.propietario_telefono IS NOT NULL "
                    "   AND i.propietario_telefono <> '' "
                    "   AND s.ofrecer_petra_at IS NOT NULL "
                    "   AND s.ofrecer_petra_at <= NOW() - (%s || ' days')::interval "
                    "   AND s.ofrecer_credito_at IS NULL "
                    "   AND s.mandato_at IS NULL "
                    " ORDER BY s.ofrecer_petra_at ASC "
                    " LIMIT %s", (str(delay_dias), batch_max - enviados)
                ).fetchall()
                for inm_id, tel, conj in rows:
                    if enviados >= batch_max:
                        break
                    # Dedupe (tel, conjunto).
                    _dup = None
                    if conj and tel:
                        _dup = conn.execute(
                            "SELECT i.id FROM inmuebles_visitante i "
                            "  JOIN propietarios.seguimiento s ON s.inmueble_id = i.id "
                            " WHERE i.propietario_telefono = %s "
                            "   AND i.conjunto_id = %s "
                            "   AND i.id <> %s "
                            "   AND s.ofrecer_credito_at IS NOT NULL LIMIT 1",
                            (tel, conj, inm_id)).fetchone()
                    if _dup:
                        conn.execute(
                            "UPDATE propietarios.seguimiento "
                            "   SET ofrecer_credito_at = NOW() WHERE inmueble_id = %s",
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
                            "UPDATE propietarios.seguimiento "
                            "   SET ofrecer_credito_at = NOW() WHERE inmueble_id = %s",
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
    """Job del asistente de borradores (app/propietarios/asistente.py)."""
    try:
        from app.propietarios import asistente
        asistente.tick()
    except Exception:
        log.exception("[asistente] tick fallo")
