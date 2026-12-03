"""API interna del bot QR: operación de agentes (Fase 2.10).

Kits (despachado, QR cargado, guía), citas e inmuebles Petra
(`petra_inmuebles`). El panel los pide aquí en vez de escribir esas tablas
o mandar WhatsApp con código del bot.
"""
import datetime as _dt
import json
import logging
import os
import time

from flask import Blueprint, jsonify, request

from app import db
from app.interno import VERSION, requiere_token

log = logging.getLogger("petra")

petra_operacion_bp = Blueprint("petra_operacion_interno", __name__,
                               url_prefix=f"/interno/{VERSION}")


def _d():
    return request.get_json(silent=True) or {}


def _error(msg, status=400, **extra):
    return jsonify({"ok": False, "error": msg, **extra}), status


def _agente(conn, cid=None, tel=None):
    """(cid, telefono, nombre, meta) de una agente_petra, o None."""
    campo, valor = ("c.id", cid) if cid is not None else ("c.telefono", tel)
    row = conn.execute(
        "SELECT c.id, c.telefono, c.nombre, r.metadata FROM petra_contactos c "
        "JOIN petra_contacto_roles r ON r.contacto_id=c.id AND r.rol='agente_petra' "
        f"WHERE {campo}=%s", (valor,)).fetchone()
    if not row:
        return None
    meta = row[3]
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = {}
    return row[0], row[1], row[2], dict(meta or {})


# ── Kits ────────────────────────────────────────────────────────────────────

@petra_operacion_bp.post("/agentes/<int:cid>/kit-enviado")
@requiere_token
def kit_enviado(cid):
    """El kit físico salió: pasa la agente a kit_enviado y le manda por
    WhatsApp el aviso, el video 'cómo usar', su QR y el botón
    'Ya instalé el QR'."""
    with db._conexion_directa(timeout=15) as conn:
        ag = _agente(conn, cid=cid)
        if not ag:
            return _error("no_existe", 404)
        _, telefono, _, meta = ag
        if meta.get("estado_agente") != "kit_pendiente":
            return _error("estado_invalido", estado=meta.get("estado_agente"))
        meta["estado_agente"] = "kit_enviado"
        meta["kit_enviado_at"] = _dt.datetime.utcnow().isoformat()
        conn.execute("UPDATE petra_contacto_roles SET metadata=%s::jsonb, updated_at=NOW() "
                     "WHERE contacto_id=%s AND rol='agente_petra'", (json.dumps(meta), cid))
        qr_url = None
        try:
            with conn.transaction():
                qr = conn.execute(
                    "SELECT e.qr_slug FROM qr.petra_edificios e "
                    "JOIN petra_contacto_roles r ON r.edificio_id = e.id "
                    " AND r.contacto_id = %s AND r.rol = 'agente_petra' "
                    "WHERE e.qr_slug IS NOT NULL LIMIT 1", (cid,)).fetchone()
            if qr and qr[0]:
                base = os.environ.get("PUBLIC_BASE_URL",
                                      "https://panel.soypetra.com").rstrip("/")
                qr_url = f"{base}/qr/{qr[0]}"
        except Exception as e:
            log.warning("[interno] kit_enviado qr cid=%s: %s", cid, e)
        video = conn.execute(
            "SELECT titulo, url FROM panel.petra_contenidos "
            "WHERE tipo='video_como_usar_qr' AND activo=TRUE ORDER BY orden LIMIT 1"
        ).fetchone()

    from app import petra_wa
    from app.petra_agents.flow_onboarding_agente import _sm
    from app.petra_agents.textos import t
    _sm(telefono, "activacion.msg_kit_enviado", fallback=(
        "📦 *¡Tu kit ya está en camino!*\n\n"
        "Dentro vas a encontrar tu QR + un regalito 💜. "
        "Cuando lo recibas, instalá el QR en la cartelera del conjunto "
        "o donde lo autorizó el administrador.\n\n"
        "Te paso un video rápido con el paso a paso 👇"))
    time.sleep(1)
    if video:
        petra_wa.send_text(telefono, f"📲 *{video[0]}*\n\n{video[1]}")
        time.sleep(2)
    if qr_url:
        petra_wa.send_text(telefono, f"🔗 Tu QR único: {qr_url}")
        time.sleep(1)
    petra_wa.send_buttons(telefono, t(
        "activacion.msg_qr_boton",
        fallback="Cuando lo tengas instalado, pulsá el botón 👇"),
        [{"id": "ONBAG_QR_INSTALADO", "title": "✅ Ya instalé el QR"}])
    return jsonify({"ok": True})


def _kit_paso(disparar, *extra):
    """Busca la agente por teléfono y corre un paso del kit v3."""
    tel = (_d().get("telefono") or "").strip().lstrip("+").replace(" ", "")
    if not tel.isdigit():
        return _error("telefono_invalido")
    with db._conexion_directa(timeout=10) as conn:
        ag = _agente(conn, tel=tel)
        if not ag:
            return _error("agente_no_encontrada", 404)
        cid, _, _, meta = ag
        estado = (meta.get("estado_agente") or "").strip()
        if estado not in ("kit_pendiente", "kit_enviado"):
            return _error("estado_invalido", estado=estado)
        if not disparar(conn, cid, tel, meta, *extra):
            return _error("no_se_pudo", estado=estado)
    return jsonify({"ok": True, "cid": cid})


@petra_operacion_bp.post("/kit/qr-cargado")
@requiere_token
def kit_qr_cargado():
    """Fotos del libro OK + QR cargado: sub-paso qr_cargado y botón
    ONBAG_QR_CARGADO. Body: {"telefono": "57..."}"""
    from app.petra_agents import kit_v3
    return _kit_paso(kit_v3.disparar_qr_cargado)


@petra_operacion_bp.post("/kit/guia")
@requiere_token
def kit_guia():
    """Guarda la guía del envío y manda el mensaje. Body: {telefono, guia}"""
    from app.petra_agents import kit_v3
    return _kit_paso(kit_v3.disparar_guia, (_d().get("guia") or "").strip())


# ── Citas ───────────────────────────────────────────────────────────────────

def fmt_fecha_es(dt):
    """Formato humano colombiano para fechas."""
    if not dt:
        return "fecha por confirmar"
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
             "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    return (f"{dias[dt.weekday()]} {dt.day} de {meses[dt.month-1]} "
            f"a las {dt.hour:02d}:{dt.minute:02d}")


@petra_operacion_bp.post("/citas")
@requiere_token
def cita_crear():
    """Crea una cita comercial (petra_visitas) y avisa a la agente con
    botones. Body: {agente_id, interesado_nombre, interesado_tel?,
    inmueble_desc?, fecha_hora: "YYYY-MM-DDTHH:MM", nota?}"""
    d = _d()
    try:
        agente_id = int(d.get("agente_id") or 0)
    except (TypeError, ValueError):
        agente_id = 0
    nombre = (d.get("interesado_nombre") or "").strip()
    tel_int = (d.get("interesado_tel") or "").strip() or None
    inmueble = (d.get("inmueble_desc") or "").strip()
    nota = (d.get("nota") or "").strip() or None
    if not agente_id or not nombre or not d.get("fecha_hora"):
        return _error("faltan_datos")
    try:
        cuando = _dt.datetime.fromisoformat(str(d["fecha_hora"]).strip())
    except ValueError:
        return _error("fecha_invalida")
    with db._conexion_directa(timeout=15) as conn:
        ag = _agente(conn, cid=agente_id)
        if not ag:
            return _error("agente_no_encontrada", 404)
        _, agente_tel, _, meta = ag
        if meta.get("estado_agente") != "activa":
            return _error("agente_no_activa")
        interesado_id = None
        if tel_int:
            r = conn.execute(
                "INSERT INTO petra_contactos (telefono, nombre) VALUES (%s, %s) "
                "ON CONFLICT (telefono) DO UPDATE SET "
                "  nombre = COALESCE(petra_contactos.nombre, EXCLUDED.nombre) "
                "RETURNING id", (tel_int, nombre)).fetchone()
            interesado_id = r[0] if r else None
        visita_id = conn.execute(
            "INSERT INTO petra_visitas "
            "(agente_id, interesado_id, tipo, programada_at, estado, observaciones) "
            "VALUES (%s, %s, 'comercial', %s, 'programada', %s) RETURNING id",
            (agente_id, interesado_id, cuando,
             (f"Inmueble: {inmueble}\n" if inmueble else "") + (nota or ""))).fetchone()[0]

    from app import petra_wa
    from app.petra_agents.textos import t
    petra_wa.send_buttons(agente_tel, t(
        "citas.msg_nueva_cita",
        fallback=("📅 *¡Nueva cita!*\n\n"
                  "👤 *Interesado:* {interesado}\n"
                  "🏠 *Inmueble:* {inmueble}\n"
                  "🕒 *Propuesta:* {cuando}\n"
                  "\n¿Podés atenderla?"),
        interesado=nombre, inmueble=inmueble or "a confirmar", cuando=fmt_fecha_es(cuando)),
        [{"id": f"ONBAG_CITA_PUEDO_{visita_id}", "title": "✅ Puedo"},
         {"id": f"ONBAG_CITA_PROPONER_{visita_id}", "title": "📅 Proponer otro día"},
         {"id": f"ONBAG_CITA_NO_PUEDO_{visita_id}", "title": "❌ No puedo"}])
    return jsonify({"ok": True, "visita_id": visita_id}), 201


# ── Inmuebles Petra (petra_inmuebles) ───────────────────────────────────────

ESTADOS_INMUEBLE = ("borrador", "activo", "pausado", "cerrado")


@petra_operacion_bp.post("/petra-inmuebles/<int:iid>/estado")
@requiere_token
def petra_inmueble_estado(iid):
    estado = (_d().get("estado") or "").strip()
    if estado not in ESTADOS_INMUEBLE:
        return _error("estado_invalido")
    with db._conexion_directa(timeout=10) as conn:
        n = conn.execute(
            "UPDATE petra_inmuebles SET estado=%s, updated_at=NOW(), "
            "publicado_at = CASE WHEN %s='activo' AND publicado_at IS NULL "
            "                    THEN NOW() ELSE publicado_at END "
            "WHERE id=%s", (estado, estado, iid)).rowcount
    return jsonify({"ok": True}) if n else _error("no_existe", 404)


@petra_operacion_bp.post("/petra-inmuebles/<int:iid>/fotos")
@requiere_token
def petra_inmueble_foto(iid):
    """Agrega una foto por URL. Body: {url, fuente: panel_url|panel_upload}"""
    d = _d()
    url = (d.get("url") or "").strip()
    if not url.startswith(("http://", "https://", "/")):
        return _error("url_invalida")
    fuente = d.get("fuente") if d.get("fuente") in ("panel_url", "panel_upload") else "panel_url"
    with db._conexion_directa(timeout=10) as conn:
        n = conn.execute(
            "UPDATE petra_inmuebles "
            "SET fotos = COALESCE(fotos, '[]'::jsonb) || %s::jsonb, updated_at=NOW() "
            "WHERE id=%s", (json.dumps([{"url": url, "fuente": fuente}]), iid)).rowcount
    return jsonify({"ok": True}) if n else _error("no_existe", 404)


@petra_operacion_bp.post("/petra-inmuebles/<int:iid>/notas")
@requiere_token
def petra_inmueble_notas(iid):
    notas = (_d().get("notas") or "").strip() or None
    with db._conexion_directa(timeout=10) as conn:
        n = conn.execute("UPDATE petra_inmuebles SET notas=%s, updated_at=NOW() "
                         "WHERE id=%s", (notas, iid)).rowcount
    return jsonify({"ok": True}) if n else _error("no_existe", 404)


# ── Scheduler del bot (disparadores y estado) ───────────────────────────────

def _disparadores():
    from app import scheduler
    return {
        "viernes_disponible": scheduler._petra_nudge_viernes_disponibles,
        "buscador_followup": scheduler._petra_nudge_buscador_seguimiento,
        "mejora_busqueda": scheduler._petra_nudge_mejora_busqueda,
    }


@petra_operacion_bp.post("/disparadores/<disp_id>/reprogramar")
@requiere_token
def disparador_reprogramar(disp_id):
    """Relee el horario de panel.petra_disparadores y reprograma el job en
    el scheduler del bot (el que de verdad corre)."""
    if disp_id not in _disparadores():
        return _error("no_existe", 404)
    from app import scheduler
    scheduler.reprogramar_disparador(disp_id)
    return jsonify({"ok": True})


@petra_operacion_bp.post("/disparadores/<disp_id>/ejecutar")
@requiere_token
def disparador_ejecutar(disp_id):
    """Corre el disparador ya, sin esperar el horario."""
    fn = _disparadores().get(disp_id)
    if not fn:
        return _error("no_existe", 404)
    fn()
    return jsonify({"ok": True})


@petra_operacion_bp.get("/scheduler/estado")
@requiere_token
def scheduler_estado():
    from app import scheduler
    s = getattr(scheduler, "_scheduler", None)
    if s is None or not getattr(s, "running", False):
        return jsonify({"ok": True, "corriendo": False, "jobs": 0, "proximo": None})
    jobs = s.get_jobs()
    proximos = [j.next_run_time for j in jobs if j.next_run_time]
    return jsonify({"ok": True, "corriendo": True, "jobs": len(jobs),
                    "proximo": min(proximos).strftime("%Y-%m-%d %H:%M") if proximos else None})


@petra_operacion_bp.post("/smoke/whatsapp")
@requiere_token
def smoke_whatsapp():
    """Manda un WhatsApp de prueba (API de Meta del bot) a PETRA_OPERADOR_PHONE."""
    destino = (os.environ.get("PETRA_OPERADOR_PHONE") or "").strip()
    if not destino:
        return _error("PETRA_OPERADOR_PHONE no configurado")
    from app import whatsapp
    marca = _dt.datetime.now().strftime("%H:%M:%S")
    resp = whatsapp.send_text(destino, f"🧪 Smoke test de Petra — {marca}\n\n"
                                       "Si ves este mensaje, la salida WA funciona end-to-end.")
    wa_id = ((resp or {}).get("messages") or [{}])[0].get("id", "?")
    return jsonify({"ok": True, "wa_msg_id": wa_id, "destino": destino, "hora": marca})
