"""API interna del servicio propietarios: /interno/v1/* (Fase 2).

El panel la usa para cambiar datos de propietarios (hoy: las etapas del
seguimiento de cada inmueble) sin escribir en sus tablas.
"""
import logging
import threading
import time

from flask import Blueprint, jsonify, request

from app import db
from app.interno import VERSION, requiere_token

log = logging.getLogger("petra")

interno_bp = Blueprint("propietarios_interno", __name__,
                       url_prefix=f"/interno/{VERSION}")

# Etapas del seguimiento que se marcan con fecha (propietarios.seguimiento).
CAMPOS_ETAPA = (
    "datos_confirmado_at", "datos_pedidos_a_propietario_at", "bienvenida_at",
    "ofrecer_petra_at", "ofrecer_credito_at", "mandato_at",
)


@interno_bp.get("/salud")
@requiere_token
def salud():
    return jsonify({"ok": True, "servicio": "propietarios"})


def _campo_valido():
    datos = request.get_json(silent=True) or {}
    campo = datos.get("campo")
    if campo not in CAMPOS_ETAPA:
        return None, datos
    return campo, datos


def _existe(conn, iid):
    return conn.execute("SELECT 1 FROM inmuebles_visitante WHERE id = %s",
                        (iid,)).fetchone() is not None


def _marcar(conn, iid, campo, solo_si_vacio=True):
    """Pone NOW() en la etapa `campo` (debe estar en CAMPOS_ETAPA)."""
    cond = f"WHERE propietarios.seguimiento.{campo} IS NULL" if solo_si_vacio else ""
    return conn.execute(
        f"INSERT INTO propietarios.seguimiento (inmueble_id, {campo}, actualizado_en) "
        f"VALUES (%s, NOW(), NOW()) "
        f"ON CONFLICT (inmueble_id) DO UPDATE "
        f"   SET {campo} = NOW(), actualizado_en = NOW() {cond} "
        f"RETURNING {campo}", (iid,)).fetchone()


@interno_bp.post("/seguimiento/<int:iid>/marcar")
@requiere_token
def seguimiento_marcar(iid):
    """Marca una etapa con la fecha de ahora.
    Body: {"campo": "<etapa>_at", "solo_si_vacio": true}
    Con solo_si_vacio (default) no pisa una fecha que ya existe."""
    campo, datos = _campo_valido()
    if not campo:
        return jsonify({"error": "campo_invalido", "validos": CAMPOS_ETAPA}), 400
    solo_si_vacio = datos.get("solo_si_vacio", True) is not False
    with db._conexion_directa(timeout=10) as conn:
        if not _existe(conn, iid):
            return jsonify({"error": "inmueble_no_encontrado"}), 404
        fila = _marcar(conn, iid, campo, solo_si_vacio)
        conn.commit()
    log.info("[interno] seguimiento %s marcar %s (cambió=%s)", iid, campo, bool(fila))
    return jsonify({"ok": True, "cambio": bool(fila),
                    campo: fila[0].isoformat() if fila else None})


@interno_bp.post("/seguimiento/<int:iid>/limpiar")
@requiere_token
def seguimiento_limpiar(iid):
    """Borra la fecha de una etapa (deshacer / retroceder). Body: {"campo": ...}"""
    campo, _ = _campo_valido()
    if not campo:
        return jsonify({"error": "campo_invalido", "validos": CAMPOS_ETAPA}), 400
    with db._conexion_directa(timeout=10) as conn:
        if not _existe(conn, iid):
            return jsonify({"error": "inmueble_no_encontrado"}), 404
        conn.execute(
            f"UPDATE propietarios.seguimiento SET {campo} = NULL, actualizado_en = NOW() "
            f" WHERE inmueble_id = %s", (iid,))
        conn.commit()
    log.info("[interno] seguimiento %s limpiar %s", iid, campo)
    return jsonify({"ok": True})


# ── Envío de plantillas a propietarios (Kapso) ──────────────────────────────

ESPACIADO_S = 2      # pausa entre envíos para no saturar Kapso/Meta
UMBRAL_FONDO = 5     # más de esto: responde ya y envía en segundo plano


def _enviar_uno(conn, k, cfg, inm, components, resumen=None):
    """Envía 1 plantilla, marca la etapa y registra el wamid.
    Devuelve (ok, detalle)."""
    iid, tel, conj = inm["id"], inm["telefono"], inm["conjunto_id"]
    campo = cfg["campo"]
    if campo and cfg["dedupe"] and conj:
        # Ya se le mandó esta etapa al mismo propietario en este conjunto
        # (otro inmueble suyo): solo avanza la etapa, sin reenviar.
        dup = conn.execute(
            f"SELECT iv.id FROM inmuebles_visitante iv "
            f"  JOIN propietarios.seguimiento s ON s.inmueble_id = iv.id "
            f" WHERE iv.propietario_telefono = %s AND iv.conjunto_id = %s "
            f"   AND iv.id <> %s AND s.{campo} IS NOT NULL LIMIT 1",
            (tel, conj, iid)).fetchone()
        if dup:
            _marcar(conn, iid, campo, solo_si_vacio=False)
            return True, {"id": iid, "dedupe": True, "ya_enviado_a_inm": dup[0]}
    r = k.send_template(tel, cfg["template"], language=cfg["language"],
                        components=components,
                        phone_number_id_override=cfg["phone_number_id"])
    if not r.get("ok"):
        return False, {"id": iid, "status": r.get("status"),
                       "body": str(r.get("body"))[:300]}
    if campo:
        _marcar(conn, iid, campo, solo_si_vacio=False)
    wamid = r.get("message_id")
    if wamid:
        try:
            conn.execute(
                "INSERT INTO petra_bienvenidas_enviadas "
                "  (wamid, telefono, conjunto_id, inmueble_id, template_name) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (wamid) DO NOTHING",
                (wamid, tel, conj, iid, cfg["template"]))
        except Exception as e:
            log.warning("[interno] tracking bienvenida fallo wamid=%s: %s", wamid, e)
    if resumen is not None:
        try:
            db.log_mensaje(tel, "OUT", f"kapso_template_{cfg['template']}",
                           str(resumen)[:4000],
                           payload={"template": cfg["template"], "lang": cfg["language"],
                                    "inmueble_id": iid, "kapso_response": r.get("body")},
                           wa_msg_id=wamid)
        except Exception as e:
            log.warning("[interno] log_mensaje fallo iid=%s: %s", iid, e)
    return True, {"id": iid, "message_id": wamid}


def _enviar_lote(k, cfg, lote, espaciado):
    ok, fallos = [], []
    with db._conexion_directa(timeout=60) as conn:
        # autocommit: los status de Kapso (sent/delivered) llegan mientras
        # el lote corre y necesitan ver ya la fila de petra_bienvenidas_enviadas.
        conn.autocommit = True
        for i, (inm, comps, resumen) in enumerate(lote):
            if i and espaciado:
                time.sleep(espaciado)
            try:
                exito, det = _enviar_uno(conn, k, cfg, inm, comps, resumen)
            except Exception as e:
                log.exception("[interno] envío fallo iid=%s", inm["id"])
                exito, det = False, {"id": inm["id"], "error": str(e)[:300]}
            (ok if exito else fallos).append(det)
    log.info("[interno] plantilla %s: %d ok, %d fallos", cfg["template"],
             len(ok), len(fallos))
    return ok, fallos


@interno_bp.post("/plantillas/enviar")
@requiere_token
def plantillas_enviar():
    """Envía una plantilla de WhatsApp (Kapso) a los propietarios de varios
    inmuebles. El teléfono y el conjunto salen de la DB, no del que llama.

    Body: {"template": "...", "language": "es", "phone_number_id": "...",
           "marcar_campo": "bienvenida_at" | null, "dedupe_conjunto": true,
           "espaciar": true,
           "envios": [{"inmueble_id": 1, "components": [...],
                       "resumen": "texto"  # opcional: lo guarda en mensajes
                      }, ...]}
    Hasta 5 envíos responde con el resultado; más, los manda en segundo
    plano cada 2 s y responde de una ("encolado": true).
    """
    d = request.get_json(silent=True) or {}
    campo = d.get("marcar_campo") or None
    if campo is not None and campo not in CAMPOS_ETAPA:
        return jsonify({"error": "campo_invalido", "validos": CAMPOS_ETAPA}), 400
    cfg = {
        "template": (d.get("template") or "").strip(),
        "language": (d.get("language") or "es").strip() or "es",
        "phone_number_id": (d.get("phone_number_id") or "").strip() or None,
        "campo": campo,
        "dedupe": d.get("dedupe_conjunto", True) is not False,
        "espaciado": ESPACIADO_S if d.get("espaciar", True) is not False else 0,
    }
    try:
        envios = [(int(e["inmueble_id"]), list(e.get("components") or []),
                   e.get("resumen"))
                  for e in (d.get("envios") or [])]
    except (TypeError, KeyError, ValueError):
        return jsonify({"error": "envios_invalidos"}), 400
    if not cfg["template"] or not envios:
        return jsonify({"error": "faltan_datos"}), 400

    from app.propietarios import petra_kapso as k
    if not k._is_ready():
        return jsonify({"error": "kapso_no_listo"}), 503

    ids = [e[0] for e in envios]
    with db._conexion_directa(timeout=20) as conn:
        filas = conn.execute(
            "SELECT id, propietario_telefono, conjunto_id FROM inmuebles_visitante "
            " WHERE id = ANY(%s)", (ids,)).fetchall()
    datos = {f[0]: {"id": f[0], "telefono": (f[1] or "").strip(), "conjunto_id": f[2]}
             for f in filas}
    lote, sin_tel = [], []
    for iid, comps, resumen in envios:
        inm = datos.get(iid)
        if not inm or len("".join(c for c in inm["telefono"] if c.isdigit())) < 10:
            sin_tel.append(iid)
        else:
            lote.append((inm, comps, resumen))

    if len(lote) <= UMBRAL_FONDO:
        ok, fallos = _enviar_lote(k, cfg, lote, cfg["espaciado"])
        return jsonify({"ok": ok, "fallos": fallos, "sin_telefono": sin_tel,
                        "encolado": False})

    def _fondo():
        try:
            _enviar_lote(k, cfg, lote, cfg["espaciado"])
        except Exception:
            log.exception("[interno] lote en segundo plano fallo")

    threading.Thread(target=_fondo, daemon=True).start()
    return jsonify({"ok": [], "fallos": [], "sin_telefono": sin_tel,
                    "encolado": True, "encolados": len(lote),
                    "delay_segundos": cfg["espaciado"]})


@interno_bp.post("/plantillas/prueba")
@requiere_token
def plantillas_prueba():
    """Envía UNA plantilla a un teléfono cualquiera (diagnóstico del panel).
    Body: {"to": "57...", "template": "...", "language": "es_ES"}"""
    d = request.get_json(silent=True) or {}
    to = (d.get("to") or "").strip()
    tpl = (d.get("template") or "").strip()
    if not to or not tpl:
        return jsonify({"error": "faltan_datos"}), 400
    from app.propietarios import petra_kapso as k
    if not k._is_ready():
        return jsonify({"error": "kapso_no_configurado",
                        "msg": "Faltan env vars KAPSO_API_KEY, KAPSO_BASE_URL "
                               "o KAPSO_PHONE_NUMBER_ID"}), 503
    r = k.send_template(to=to, template_name=tpl,
                        language=(d.get("language") or "es_ES").strip() or "es_ES")
    log.info("[interno] plantilla de prueba %s → %s: ok=%s", tpl, to[-4:], r.get("ok"))
    return jsonify(r), (200 if r.get("ok") else 502)
