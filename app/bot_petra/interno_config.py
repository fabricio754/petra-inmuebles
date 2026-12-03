"""API interna del bot QR: configuración de los agentes (Fase 2.8).

Textos editables, mensajes extra, reglas de nudges, botones por estación,
simulador y disparos manuales (nudges, briefing). El panel los pide aquí en
vez de importar `app.petra_agents.*` / `app.scheduler`.

Ventaja extra: los cachés de esos módulos viven en el proceso del bot, así
que un cambio hecho por aquí se ve al instante (desde el panel tardaba
hasta 60 s).
"""
import logging

from flask import Blueprint, jsonify, request

from app import db
from app.interno import VERSION, requiere_token

log = logging.getLogger("petra")

petra_config_bp = Blueprint("petra_config_interno", __name__,
                            url_prefix=f"/interno/{VERSION}")


def _d():
    return request.get_json(silent=True) or {}


def _txt(d, k, default=""):
    v = d.get(k)
    return v.strip() if isinstance(v, str) and v.strip() else default


def _error(msg, status=400):
    return jsonify({"ok": False, "error": msg}), status


# ── Textos editables ────────────────────────────────────────────────────────

@petra_config_bp.post("/textos")
@requiere_token
def textos_upsert():
    from app.petra_agents import textos
    d = _d()
    clave, contenido = _txt(d, "clave"), d.get("contenido") or ""
    if not clave or not contenido:
        return _error("faltan_clave_o_contenido")
    variables = [str(v).strip() for v in (d.get("variables") or []) if str(v).strip()]
    ok = textos.upsert_texto(clave=clave, contenido=contenido,
                             descripcion=d.get("descripcion") or None,
                             variables=variables,
                             categoria=_txt(d, "categoria", "otro") or "otro",
                             updated_by="panel")
    return jsonify({"ok": bool(ok)}), (200 if ok else 500)


@petra_config_bp.post("/textos/eliminar")
@requiere_token
def textos_eliminar():
    from app.petra_agents import textos
    clave = _txt(_d(), "clave")
    if not clave:
        return _error("falta_clave")
    textos.eliminar_texto(clave)
    return jsonify({"ok": True})


@petra_config_bp.post("/textos/activo")
@requiere_token
def textos_activo():
    from app.petra_agents import textos
    d = _d()
    clave = _txt(d, "clave")
    if not clave:
        return _error("falta_clave")
    textos.set_activo(clave, bool(d.get("activo")))
    return jsonify({"ok": True})


@petra_config_bp.post("/textos/seed")
@requiere_token
def textos_seed():
    from app.petra_agents import textos
    ins, upd, omi = textos.seed_textos(forzar_sobrescribir=bool(_d().get("forzar")))
    return jsonify({"ok": True, "insertados": ins, "actualizados": upd, "omitidos": omi})


# ── Mensajes extra ──────────────────────────────────────────────────────────

@petra_config_bp.post("/mensajes-extra")
@requiere_token
def mensajes_extra_crear():
    from app.petra_agents import mensajes_extra
    d = _d()
    try:
        mensajes_extra.crear(_txt(d, "parent_clave"), _txt(d, "contenido"))
    except ValueError as e:
        return _error(str(e))
    return jsonify({"ok": True})


@petra_config_bp.post("/mensajes-extra/<int:mid>/eliminar")
@requiere_token
def mensajes_extra_eliminar(mid):
    from app.petra_agents import mensajes_extra
    mensajes_extra.eliminar(mid)
    return jsonify({"ok": True})


# ── Nudges ──────────────────────────────────────────────────────────────────

@petra_config_bp.post("/nudges")
@requiere_token
def nudges_upsert():
    from app.petra_agents import nudges
    d = _d()
    clave, origen, texto = _txt(d, "clave"), _txt(d, "estado_origen"), _txt(d, "texto_clave")
    try:
        horas = int(d.get("horas") or 12)
    except (TypeError, ValueError):
        horas = 0
    if not clave or not origen or not texto or horas < 1:
        return _error("datos_invalidos")
    nudges.upsert_regla(clave, origen, horas, texto,
                        descripcion=d.get("descripcion") or None,
                        activo=d.get("activo", True) is not False)
    return jsonify({"ok": True})


@petra_config_bp.post("/nudges/<clave>/alternar")
@requiere_token
def nudges_alternar(clave):
    with db._conexion_directa(timeout=10) as conn:
        row = conn.execute("UPDATE petra_nudges SET activo = NOT activo, updated_at=NOW() "
                           "WHERE clave=%s RETURNING activo", (clave,)).fetchone()
    if not row:
        return _error("no_existe", 404)
    return jsonify({"ok": True, "activo": row[0]})


@petra_config_bp.post("/nudges/<clave>/eliminar")
@requiere_token
def nudges_eliminar(clave):
    from app.petra_agents import nudges
    nudges.eliminar_regla(clave)
    return jsonify({"ok": True})


@petra_config_bp.post("/nudges/seed")
@requiere_token
def nudges_seed():
    from app.petra_agents import nudges
    ins, upd, omi = nudges.seed_reglas(forzar=bool(_d().get("forzar")))
    return jsonify({"ok": True, "insertados": ins, "actualizados": upd, "omitidos": omi})


@petra_config_bp.post("/nudges/evaluar")
@requiere_token
def nudges_evaluar():
    """tipo "reglas" (default; con seed=true siembra antes) o "recordatorios"."""
    from app.petra_agents import nudges
    d = _d()
    if (d.get("tipo") or "reglas") == "recordatorios":
        candidatas, enviados = nudges.evaluar_recordatorios_automaticos(
            forzar_horario=bool(d.get("forzar_horario")))
        return jsonify({"ok": True, "candidatas": candidatas, "enviados": enviados})
    seed = None
    if d.get("seed"):
        seed = dict(zip(("insertados", "actualizados", "omitidos"),
                        nudges.seed_reglas(forzar=False)))
    reglas, enviados = nudges.evaluar_y_enviar()
    return jsonify({"ok": True, "reglas": reglas, "enviados": enviados, "seed": seed})


@petra_config_bp.post("/nudges/enviar-manual")
@requiere_token
def nudges_enviar_manual():
    """Manda UN nudge a UNA agente (prueba). No marca dedup.
    Body: {"telefono": "57...", "clave": "<opcional>"}"""
    from app import petra_wa
    from app.petra_agents import nudges
    from app.petra_agents.textos import t
    d = _d()
    tel = _txt(d, "telefono").lstrip("+").replace(" ", "")
    clave = _txt(d, "clave")
    if not tel.isdigit():
        return _error("telefono_invalido")
    with db._conexion_directa(timeout=10) as conn:
        row = conn.execute(
            "SELECT c.nombre, r.metadata->>'estado_agente' FROM petra_contactos c "
            "JOIN petra_contacto_roles r ON r.contacto_id=c.id AND r.rol='agente_petra' "
            "WHERE c.telefono=%s", (tel,)).fetchone()
    if not row:
        return _error("agente_no_encontrada", 404)
    nombre, estado = row
    activas = nudges.listar_reglas(solo_activas=True)
    reglas = [r for r in activas
              if (clave and r["clave"] == clave) or (not clave and r["estado_origen"] == estado)]
    if not reglas:
        return jsonify({"ok": False, "error": "sin_regla", "estado": estado,
                        "disponibles": [r["clave"] for r in activas]}), 404
    regla = min(reglas, key=lambda r: int(r.get("horas_sin_avanzar") or 0))
    texto = t(regla["texto_clave"], fallback=f"[nudge {regla['clave']} — texto no cargado]",
              nombre=(nombre or "").split()[0] if nombre else "")
    petra_wa.send_text(tel, texto)
    return jsonify({"ok": True, "clave": regla["clave"], "estado": estado})


# ── Botones por estación ────────────────────────────────────────────────────

@petra_config_bp.post("/botones")
@requiere_token
def botones_crear():
    from app.petra_agents import botones_estacion
    d = _d()
    try:
        botones_estacion.crear_custom(
            _txt(d, "estado_key"), _txt(d, "titulo"), _txt(d, "texto_respuesta"),
            clave_texto=_txt(d, "clave_texto") or None,
            accion=_txt(d, "accion", "enviar_texto") or "enviar_texto",
            payload=_txt(d, "payload") or None)
    except ValueError as e:
        return _error(str(e))
    return jsonify({"ok": True})


@petra_config_bp.post("/botones/<int:bid>/eliminar")
@requiere_token
def botones_eliminar(bid):
    from app.petra_agents import botones_estacion
    botones_estacion.eliminar(bid)
    return jsonify({"ok": True})


@petra_config_bp.post("/botones/override")
@requiere_token
def botones_override():
    from app.petra_agents import botones_estacion
    d = _d()
    try:
        botones_estacion.toggle_override(_txt(d, "estado_key"), _txt(d, "boton_id"),
                                         bool(d.get("ocultar")))
    except ValueError as e:
        return _error(str(e))
    return jsonify({"ok": True})


# ── Simulador ───────────────────────────────────────────────────────────────

@petra_config_bp.post("/simulador/reset")
@requiere_token
def simulador_reset():
    from app.petra_agents import simulador
    simulador.reset(_txt(_d(), "preset", "nuevo") or "nuevo")
    return jsonify({"ok": True})


@petra_config_bp.post("/simulador/tick")
@requiere_token
def simulador_tick():
    from app.petra_agents import simulador
    d = _d()
    simulador.tick(texto=d.get("texto") or "", button_id=d.get("button_id") or None)
    return jsonify({"ok": True})


# ── Disparos manuales de crons ──────────────────────────────────────────────

@petra_config_bp.post("/briefing-valentina")
@requiere_token
def briefing_valentina():
    from app.scheduler import _petra_briefing_valentina
    _petra_briefing_valentina()
    return jsonify({"ok": True})


# ── Lectura para pantallas del panel ────────────────────────────────────────

def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


@petra_config_bp.get("/config/vista")
@requiere_token
def config_vista():
    """Lo que el panel muestra de la config de agentes: textos, reglas de
    nudges y presets del simulador (con su estado real). Fechas en ISO."""
    from app.petra_agents import nudges, simulador, textos
    lista_textos = [{**t, "updated_at": _iso(t.get("updated_at"))}
                    for t in textos.listar_textos()]
    reglas = [{**r, "created_at": _iso(r.get("created_at")),
               "updated_at": _iso(r.get("updated_at"))}
              for r in nudges.listar_reglas(solo_activas=False)]
    presets = []
    for k, v in simulador.PRESETS.items():
        presets.append({
            "key": k, "label": v["label"], "contexto": v.get("contexto", ""),
            "grupo": v.get("grupo", "otros"), "categoria": v.get("categoria", "otros"),
            "textos_claves": list(v.get("textos_claves", [])),
            "transiciones": v.get("transiciones", []),
            "estado_real": simulador.estado_real_del_preset(k),
        })
    return jsonify({"ok": True, "textos": lista_textos, "nudges": reglas,
                    "presets": presets})
