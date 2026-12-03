"""API interna del bot QR para las acciones del panel (Fase 2.6).

El panel pide estos cambios por HTTP en vez de escribir en las tablas del
bot (casos, visitas, agentes, anuncios, mandatos, ofertas, pagos...) o de
importar código del bot (petra_core, scheduler, router de agentes).

Todas las rutas van bajo /interno/v1 y exigen PETRA_INTERNO_TOKEN.
Respuesta: {"ok": true, ...} o {"ok": false, "error": "..."} (400/404).
"""
import datetime as _dt
import json
import logging
import os

from flask import Blueprint, jsonify, request

from app import db
from app.interno import VERSION, requiere_token

log = logging.getLogger("petra")

petra_interno_bp = Blueprint("petra_interno", __name__,
                             url_prefix=f"/interno/{VERSION}")


def _datos():
    return request.get_json(silent=True) or {}


def _resultado(res):
    """Convierte el (ok, motivo) de petra_core en respuesta HTTP."""
    if isinstance(res, tuple):
        ok, motivo = res
        if not ok:
            return jsonify({"ok": False, "error": motivo}), 400
        return jsonify({"ok": True, "motivo": motivo})
    return jsonify({"ok": True})


# ── Estados de entidades del bot (wrappers de petra_core) ───────────────────

@petra_interno_bp.post("/oportunidades/<int:oid>/estado")
@requiere_token
def oportunidad_estado(oid):
    from app import petra_core
    d = _datos()
    with db._conexion_directa(timeout=10) as conn:
        res = petra_core.cambiar_estado_oportunidad(
            conn, oid, (d.get("estado") or "").strip(),
            motivo=d.get("motivo") or None, actor="panel")
    return _resultado(res)


@petra_interno_bp.post("/casos/<int:cid>/accion")
@requiere_token
def caso_accion(cid):
    """accion: primera_respuesta | resolver | escalar."""
    from app import petra_core
    d = _datos()
    accion = (d.get("accion") or "").strip()
    with db._conexion_directa(timeout=10) as conn:
        if accion == "primera_respuesta":
            conn.execute(
                """UPDATE petra_casos_soporte
                   SET primera_respuesta_at=NOW(), estado='en_gestion',
                       responsable_humano=COALESCE(responsable_humano, %s),
                       updated_at=NOW()
                   WHERE id=%s AND primera_respuesta_at IS NULL""",
                (d.get("responsable") or "panel", cid))
        elif accion == "resolver":
            row = conn.execute("SELECT estado FROM petra_casos_soporte WHERE id=%s",
                               (cid,)).fetchone()
            if not row:
                return jsonify({"ok": False, "error": "no_existe"}), 404
            if not petra_core.transicion_permitida(petra_core.CASO_TRANSICIONES,
                                                   row[0], "resuelto"):
                return jsonify({"ok": False,
                                "error": f"transicion_invalida {row[0]}->resuelto"}), 400
            conn.execute(
                """UPDATE petra_casos_soporte
                   SET estado='resuelto', resuelto_at=NOW(),
                       resolucion_nota=%s, updated_at=NOW()
                   WHERE id=%s""", (d.get("nota"), cid))
        elif accion == "escalar":
            conn.execute("UPDATE petra_casos_soporte SET estado='escalado', "
                         "updated_at=NOW() WHERE id=%s", (cid,))
        else:
            return jsonify({"ok": False, "error": "accion_invalida"}), 400
    return jsonify({"ok": True})


ESTADOS_VISITA = {"confirmada", "realizada", "cancelada", "no_show"}


@petra_interno_bp.post("/visitas/<int:vid>/estado")
@requiere_token
def visita_estado(vid):
    nuevo = (_datos().get("estado") or "").strip()
    if nuevo not in ESTADOS_VISITA:
        return jsonify({"ok": False, "error": "estado_invalido"}), 400
    with db._conexion_directa(timeout=10) as conn:
        conn.execute("UPDATE petra_visitas SET estado=%s, updated_at=NOW() "
                     "WHERE id=%s", (nuevo, vid))
    return jsonify({"ok": True})


@petra_interno_bp.post("/errores/<int:eid>/resolver")
@requiere_token
def error_resolver(eid):
    from app import petra_core
    with db._conexion_directa(timeout=10) as conn:
        petra_core.resolver_error_integracion(conn, eid, nota=_datos().get("nota"))
    return jsonify({"ok": True})


@petra_interno_bp.post("/autorizaciones/<int:aid>/estado")
@requiere_token
def autorizacion_estado(aid):
    from app import petra_core
    d = _datos()
    with db._conexion_directa(timeout=10) as conn:
        res = petra_core.actualizar_estado_autorizacion(
            conn, aid, (d.get("estado") or "").strip(), nota=d.get("nota") or None)
    return _resultado(res)


@petra_interno_bp.post("/anuncios/<int:aid>/estado")
@requiere_token
def anuncio_estado(aid):
    """estado: qr_cargado | descartado."""
    estado = (_datos().get("estado") or "").strip()
    with db._conexion_directa(timeout=10) as conn:
        if estado == "qr_cargado":
            conn.execute("""UPDATE petra_anuncios_detectados
                            SET estado='qr_cargado', cargado_at=NOW(), updated_at=NOW()
                            WHERE id=%s""", (aid,))
        elif estado == "descartado":
            conn.execute("UPDATE petra_anuncios_detectados SET estado='descartado', "
                         "updated_at=NOW() WHERE id=%s", (aid,))
        else:
            return jsonify({"ok": False, "error": "estado_invalido"}), 400
    return jsonify({"ok": True})


@petra_interno_bp.post("/mandatos/<int:mid>/firmar")
@requiere_token
def mandato_firmar(mid):
    from app import petra_core
    with db._conexion_directa(timeout=10) as conn:
        petra_core.firmar_mandato(conn, mid,
                                  auco_doc_id=_datos().get("auco_doc_id") or None)
    return jsonify({"ok": True})


@petra_interno_bp.post("/ofertas/<int:oid>/responder")
@requiere_token
def oferta_responder(oid):
    from app import petra_core
    d = _datos()
    with db._conexion_directa(timeout=10) as conn:
        res = petra_core.responder_oferta(conn, oid, (d.get("estado") or "").strip(),
                                          respuesta=d.get("respuesta") or None)
    return _resultado(res)


@petra_interno_bp.post("/pagos/<int:pid>/reportar")
@requiere_token
def pago_reportar(pid):
    from app import petra_core
    d = _datos()
    try:
        monto = int(d.get("monto_pagado") or 0)
    except (TypeError, ValueError):
        monto = 0
    with db._conexion_directa(timeout=10) as conn:
        petra_core.reportar_pago(conn, pid, monto,
                                 comprobante_url=d.get("comprobante_url") or None,
                                 nota=d.get("nota") or None)
    return jsonify({"ok": True})


# ── Agentes Petra ───────────────────────────────────────────────────────────

def _telefono(conn, cid):
    row = conn.execute("SELECT telefono FROM petra_contactos WHERE id=%s",
                       (cid,)).fetchone()
    return row[0] if row else None


@petra_interno_bp.post("/agentes/<int:cid>/avanzar")
@requiere_token
def agente_avanzar(cid):
    from app import petra_core
    with db._conexion_directa(timeout=10) as conn:
        res = petra_core.avanzar_estado_agente(
            conn, cid, (_datos().get("estado") or "").strip())
    return _resultado(res)


@petra_interno_bp.post("/agentes/<int:cid>/eliminar")
@requiere_token
def agente_eliminar(cid):
    """Quita el rol agente_petra, su capacitación y el intent activo.
    Con {"cerrar_sesion": true} cierra también la sesión de chat abierta
    (reset completo para re-probar el flujo). El contacto y su historial
    se conservan. Idempotente."""
    cerrar = bool(_datos().get("cerrar_sesion"))
    with db._conexion_directa(timeout=10) as conn:
        tel = _telefono(conn, cid)
        n_rol = conn.execute("DELETE FROM petra_contacto_roles "
                             "WHERE contacto_id=%s AND rol='agente_petra'", (cid,)).rowcount
        pasos = [("DELETE FROM petra_capacitacion_progreso WHERE contacto_id=%s", cid),
                 ("DELETE FROM petra_intent_activo WHERE telefono=%s", tel)]
        if cerrar:
            pasos.append(("UPDATE petra_sesion_chat SET cerrada_at = NOW(), "
                          "razon_cierre = 'reset_panel' "
                          "WHERE telefono = %s AND cerrada_at IS NULL", tel))
        for sql, arg in pasos:
            if arg is None:
                continue
            try:
                with conn.transaction():
                    conn.execute(sql, (arg,))
            except Exception as e:  # tabla opcional
                log.warning("[interno] agente_eliminar %s: %s", cid, e)
    return jsonify({"ok": True, "rol_eliminado": n_rol})


@petra_interno_bp.post("/agentes/<int:cid>/bot-pausado")
@requiere_token
def agente_bot_pausado(cid):
    pausado = bool(_datos().get("pausado"))
    with db._conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE petra_contacto_roles "
            "SET metadata = jsonb_set(COALESCE(metadata, '{}'::jsonb), "
            "                         '{bot_pausado}', to_jsonb(%s::boolean)) "
            "WHERE contacto_id = %s AND rol = 'agente_petra'", (pausado, cid))
    return jsonify({"ok": True, "pausado": pausado})


@petra_interno_bp.post("/agentes/<int:cid>/reenviar-ultimo-paso")
@requiere_token
def agente_reenviar_ultimo_paso(cid):
    """Manda a la agente el call-to-action del paso del flow donde está."""
    with db._conexion_directa(timeout=5) as conn:
        tel = _telefono(conn, cid)
    if not tel:
        return jsonify({"ok": False, "error": "no_existe"}), 404
    from app.petra_agents.router import _enviar_recordatorio_retorno
    _enviar_recordatorio_retorno(tel)
    return jsonify({"ok": True})


CAMPOS_CORREGIBLES = {"nombre", "cedula", "ciudad", "barrio", "conjunto"}

_MSG_PEDIR_CAMPO = {
    "nombre":   "Hola! 👋 ¿Me podrías decir tu nombre completo?",
    "cedula":   "Hola {nombre}! Me faltó tu cédula. ¿Me la mandás? (solo números)",
    "ciudad":   "Hola {nombre}! ¿En qué ciudad vivís?",
    "barrio":   "Hola {nombre}! ¿En qué barrio vivís?",
    "conjunto": "Hola {nombre}! ¿Cómo se llama el conjunto o edificio donde vivís?",
}


@petra_interno_bp.post("/agentes/<int:cid>/pedir-corregir")
@requiere_token
def agente_pedir_corregir(cid):
    """Borra un dato de la agente, la vuelve a 'recolectando', cierra la
    sesión de chat y le manda un mensaje pidiendo el dato de nuevo."""
    campo = (_datos().get("campo") or "").strip()
    if campo not in CAMPOS_CORREGIBLES:
        return jsonify({"ok": False, "error": "campo_invalido"}), 400
    with db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT c.telefono, r.metadata FROM petra_contactos c "
            "JOIN petra_contacto_roles r ON r.contacto_id = c.id "
            "WHERE c.id = %s AND r.rol = 'agente_petra'", (cid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "no_existe"}), 404
        tel, meta = row[0], (row[1] or {})
        nombre = str(meta.get("nombre") or "").split(" ")[0] or ""
        meta.pop(campo, None)
        meta["estado_agente"] = "recolectando"
        conn.execute("UPDATE petra_contacto_roles SET metadata = %s::jsonb "
                     "WHERE contacto_id = %s AND rol = 'agente_petra'",
                     (json.dumps(meta), cid))
        conn.execute("UPDATE petra_sesion_chat SET cerrada_at = NOW(), "
                     "razon_cierre = 'correccion_manual_panel' "
                     "WHERE telefono = %s AND cerrada_at IS NULL", (tel,))
    plantilla = _MSG_PEDIR_CAMPO[campo]
    mensaje = plantilla.format(nombre=nombre) if "{nombre}" in plantilla else plantilla
    mensaje = mensaje.replace("Hola ! ", "Hola! ").replace("Hola !", "Hola!")
    from app import petra_wa
    r = petra_wa.send_text(tel, mensaje)
    if not r.get("ok"):
        return jsonify({"ok": False, "error": "envio_fallo",
                        "detalle": str(r)[:200]}), 502
    return jsonify({"ok": True})



@petra_interno_bp.post("/contactos/<int:cid>/responder")
@requiere_token
def contacto_responder(cid):
    """Respuesta manual del panel a un contacto por WhatsApp (queda en el
    chat del bot como un mensaje saliente). Body: {"texto": "..."}"""
    texto = (_datos().get("texto") or "").strip()
    if not texto:
        return jsonify({"ok": False, "error": "texto_vacio"}), 400
    with db._conexion_directa(timeout=10) as conn:
        row = conn.execute("SELECT telefono FROM petra_contactos WHERE id = %s",
                           (cid,)).fetchone()
    if not row:
        return jsonify({"ok": False, "error": "no_existe"}), 404
    from app import petra_wa
    r = petra_wa.send_text(row[0], texto)
    if not r.get("ok"):
        return jsonify({"ok": False, "error": "envio_fallo",
                        "detalle": str(r)[:200]}), 502
    return jsonify({"ok": True})

def _reset_cap(m, videos=False):
    m.pop("cap_dia_enviado", None)
    m.pop("cap_ultimo_envio_fecha", None)
    if videos:
        m.pop("videos_vistos", None)


@petra_interno_bp.post("/agentes/<int:cid>/revertir-cap")
@requiere_token
def agente_revertir_cap(cid):
    """Reinicia la capacitación de una agente."""
    with db._conexion_directa(timeout=10) as conn:
        row = conn.execute("SELECT metadata FROM petra_contacto_roles "
                           "WHERE contacto_id=%s AND rol='agente_petra'",
                           (cid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "no_existe"}), 404
        m = row[0] or {}
        _reset_cap(m, videos=True)
        if m.get("estado_agente") == "en_capacitacion":
            m["estado_agente"] = "esperando_capacitacion_dia1"
        conn.execute("UPDATE petra_contacto_roles SET metadata=%s::jsonb "
                     "WHERE contacto_id=%s AND rol='agente_petra'",
                     (json.dumps(m), cid))
    return jsonify({"ok": True})


@petra_interno_bp.post("/agentes/revertir-cap-hoy")
@requiere_token
def agentes_revertir_cap_hoy():
    """Deshace el envío de capacitación de HOY (Bogotá) para las agentes que
    no están en PETRA_PILOTO_WHITELIST (a ellas no les llegó)."""
    try:
        from zoneinfo import ZoneInfo
        hoy = _dt.datetime.now(ZoneInfo("America/Bogota")).date().isoformat()
    except Exception:
        hoy = _dt.datetime.utcnow().date().isoformat()
    wl = (os.environ.get("PETRA_PILOTO_WHITELIST") or "").strip()
    whitelist = {s.strip() for s in wl.split(",") if s.strip()}
    revertidos = 0
    with db._conexion_directa(timeout=15) as conn:
        filas = conn.execute(
            "SELECT c.id, c.telefono, r.metadata FROM petra_contactos c "
            "JOIN petra_contacto_roles r ON r.contacto_id=c.id "
            "WHERE r.rol='agente_petra' "
            "AND r.metadata->>'cap_ultimo_envio_fecha' = %s", (hoy,)).fetchall()
        for cid, tel, meta in filas:
            if tel in whitelist:
                continue
            m = meta or {}
            _reset_cap(m)
            if m.get("estado_agente") == "en_capacitacion" and not m.get("videos_vistos"):
                m["estado_agente"] = "esperando_capacitacion_dia1"
            conn.execute("UPDATE petra_contacto_roles SET metadata = %s::jsonb "
                         "WHERE contacto_id=%s AND rol='agente_petra'",
                         (json.dumps(m), cid))
            revertidos += 1
    return jsonify({"ok": True, "revertidos": revertidos})


@petra_interno_bp.post("/capacitacion/ejecutar")
@requiere_token
def capacitacion_ejecutar():
    """Corre ya el cron de capacitación diaria (respeta whitelist y apagado)."""
    from app.scheduler import _petra_enviar_capacitacion_diaria
    _petra_enviar_capacitacion_diaria(
        ignorar_dedup_fecha=bool(_datos().get("ignorar_dedup_fecha")))
    return jsonify({"ok": True})
