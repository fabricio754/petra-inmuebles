"""API interna del bot QR: /interno/v1/* (Fase 2).

El panel la usa para cambiar datos del bot QR (conjuntos, inmuebles, ...)
sin escribir en sus tablas. Ventaja extra: el bot invalida su propio caché
al momento (antes el panel invalidaba el caché de SU proceso, no el del bot).
"""
import logging

from flask import Blueprint, jsonify, request

from app import db
from app.interno import VERSION, requiere_token

log = logging.getLogger("petra")

qr_interno_bp = Blueprint("qr_interno", __name__, url_prefix=f"/interno/{VERSION}")

# Pasos del flujo físico del QR en cada conjunto (columna con fecha).
PASOS_QR = {
    "impreso":    "qr_impreso_at",
    "bodega":     "qr_bodega_at",
    "asignado":   "qr_asignado_at",
    "enviado":    "qr_enviado_at",
    "inventario": "inventario_recibido_at",
    "material":   "material_recibido_at",
}


def _cache_bust():
    try:
        from app.petra_visitante.router import _conjunto_cache_bust
        _conjunto_cache_bust()
    except Exception:
        log.exception("[interno] no pude invalidar el caché de conjuntos")


def _json():
    return request.get_json(silent=True) or {}


def _texto(d, campo):
    return (str(d.get(campo) or "")).strip() or None


@qr_interno_bp.get("/salud")
@requiere_token
def salud():
    return jsonify({"ok": True, "servicio": "qr"})


# ── Conjuntos ───────────────────────────────────────────────────────────────

@qr_interno_bp.post("/conjuntos")
@requiere_token
def conjunto_crear():
    """Body: {codigo, nombre, ciudad?} → 201 {id} | 409 codigo_dup."""
    d = _json()
    codigo, nombre, ciudad = _texto(d, "codigo"), _texto(d, "nombre"), _texto(d, "ciudad")
    if not codigo or not nombre:
        return jsonify({"error": "falta_campo"}), 400
    with db._conexion_directa(timeout=10) as conn:
        if conn.execute("SELECT 1 FROM conjuntos_visitante WHERE codigo = %s",
                        (codigo,)).fetchone():
            return jsonify({"error": "codigo_dup"}), 409
        cid = conn.execute(
            "INSERT INTO conjuntos_visitante (codigo, nombre, ciudad) "
            "VALUES (%s, %s, %s) RETURNING id", (codigo, nombre, ciudad)).fetchone()[0]
        conn.commit()
    _cache_bust()
    log.info("[interno] conjunto %s creado (codigo=%s)", cid, codigo)
    return jsonify({"ok": True, "id": cid}), 201


@qr_interno_bp.patch("/conjuntos/<int:cid>")
@requiere_token
def conjunto_editar(cid):
    """Body: {nombre, ciudad?}."""
    d = _json()
    nombre, ciudad = _texto(d, "nombre"), _texto(d, "ciudad")
    if not nombre:
        return jsonify({"error": "falta_campo"}), 400
    with db._conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "UPDATE conjuntos_visitante SET nombre = %s, ciudad = %s "
            " WHERE id = %s RETURNING id", (nombre, ciudad, cid)).fetchone()
        conn.commit()
    if not fila:
        return jsonify({"error": "no_encontrado"}), 404
    _cache_bust()
    return jsonify({"ok": True})


@qr_interno_bp.delete("/conjuntos/<int:cid>")
@requiere_token
def conjunto_eliminar(cid):
    """No borra si el conjunto tiene inmuebles (409 tiene_inmuebles)."""
    with db._conexion_directa(timeout=10) as conn:
        n = conn.execute("SELECT COUNT(*) FROM inmuebles_visitante WHERE conjunto_id = %s",
                         (cid,)).fetchone()[0]
        if n:
            return jsonify({"error": "tiene_inmuebles", "inmuebles": n}), 409
        fila = conn.execute("DELETE FROM conjuntos_visitante WHERE id = %s RETURNING id",
                            (cid,)).fetchone()
        conn.commit()
    if not fila:
        return jsonify({"error": "no_encontrado"}), 404
    _cache_bust()
    log.info("[interno] conjunto %s eliminado", cid)
    return jsonify({"ok": True})


def _accion_valida(d, permitidas):
    accion = (d.get("accion") or "").strip()
    return accion if accion in permitidas else None


@qr_interno_bp.post("/conjuntos/<int:cid>/qr-paso")
@requiere_token
def conjunto_qr_paso(cid):
    """Body: {paso: impreso|...|conectado, accion: toggle|marcar|limpiar}
    → {marcado}."""
    d = _json()
    paso = (d.get("paso") or "").strip()
    accion = _accion_valida(d, ("toggle", "marcar", "limpiar"))
    if not accion or (paso != "conectado" and paso not in PASOS_QR):
        return jsonify({"error": "paso_o_accion_invalida"}), 400
    with db._conexion_directa(timeout=10) as conn:
        if paso == "conectado":
            nuevo = {"toggle": "NOT qr_instalado", "marcar": "TRUE",
                     "limpiar": "FALSE"}[accion]
            fila = conn.execute(
                f"UPDATE conjuntos_visitante "
                f"   SET qr_instalado = {nuevo}, "
                f"       qr_instalado_en = CASE WHEN {nuevo} "
                f"            THEN COALESCE(CASE WHEN qr_instalado THEN qr_instalado_en END, NOW()) "
                f"            ELSE NULL END "
                f" WHERE id = %s RETURNING qr_instalado, qr_instalado_en", (cid,)).fetchone()
            marcado = bool(fila[0]) if fila else None
            extra = {"qr_instalado_en": fila[1].isoformat() if fila and fila[1] else None}
        else:
            col = PASOS_QR[paso]
            nuevo = {"toggle": f"CASE WHEN {col} IS NULL THEN NOW() ELSE NULL END",
                     "marcar": f"COALESCE({col}, NOW())", "limpiar": "NULL"}[accion]
            fila = conn.execute(
                f"UPDATE conjuntos_visitante SET {col} = {nuevo} "
                f" WHERE id = %s RETURNING {col}", (cid,)).fetchone()
            marcado = (fila[0] is not None) if fila else None
            extra = {}
        conn.commit()
    if not fila:
        return jsonify({"error": "no_encontrado"}), 404
    _cache_bust()
    return jsonify({"ok": True, "paso": paso, "marcado": marcado, **extra})


@qr_interno_bp.post("/conjuntos/qr-paso-todos")
@requiere_token
def conjuntos_qr_paso_todos():
    """Marca o limpia un paso en TODOS los conjuntos.
    Body: {paso, accion: marcar|limpiar} → {cambiados}."""
    d = _json()
    paso = (d.get("paso") or "").strip()
    accion = _accion_valida(d, ("marcar", "limpiar"))
    if not accion or (paso != "conectado" and paso not in PASOS_QR):
        return jsonify({"error": "paso_o_accion_invalida"}), 400
    with db._conexion_directa(timeout=15) as conn:
        if paso == "conectado":
            sql = ("UPDATE conjuntos_visitante SET qr_instalado = TRUE, "
                   "       qr_instalado_en = COALESCE(qr_instalado_en, NOW()) "
                   " WHERE qr_instalado = FALSE" if accion == "marcar" else
                   "UPDATE conjuntos_visitante SET qr_instalado = FALSE, "
                   "       qr_instalado_en = NULL WHERE qr_instalado = TRUE")
        else:
            col = PASOS_QR[paso]
            sql = (f"UPDATE conjuntos_visitante SET {col} = NOW() WHERE {col} IS NULL"
                   if accion == "marcar" else
                   f"UPDATE conjuntos_visitante SET {col} = NULL WHERE {col} IS NOT NULL")
        n = conn.execute(sql).rowcount
        conn.commit()
    _cache_bust()
    log.info("[interno] qr-paso %s %s en todos: %s conjuntos", paso, accion, n)
    return jsonify({"ok": True, "paso": paso, "accion": accion, "cambiados": n})


# ── Marca «Listo para INM» (Petra Inmobiliaria) ─────────────────────────────
# listo_inm_at: NULL = no listo; con fecha = listo y desde cuándo.
_LISTO_INM = {"toggle": "CASE WHEN listo_inm_at IS NULL THEN NOW() ELSE NULL END",
              "marcar": "COALESCE(listo_inm_at, NOW())", "limpiar": "NULL"}


def _listo_inm(tabla, fid):
    accion = _accion_valida(_json(), tuple(_LISTO_INM))
    if not accion:
        return None, (jsonify({"error": "accion_invalida"}), 400)
    with db._conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            f"UPDATE {tabla} SET listo_inm_at = {_LISTO_INM[accion]} "
            f" WHERE id = %s RETURNING listo_inm_at", (fid,)).fetchone()
        conn.commit()
    if not fila:
        return None, (jsonify({"error": "no_encontrado"}), 404)
    log.info("[interno] listo-inm %s %s → %s", tabla, fid, accion)
    return fila[0], None


def _resp_listo(fecha):
    return jsonify({"ok": True, "listo": fecha is not None,
                    "listo_inm_at": fecha.isoformat() if fecha else None})


@qr_interno_bp.post("/conjuntos/<int:cid>/listo-inm")
@requiere_token
def conjunto_listo_inm(cid):
    """Body: {accion: toggle|marcar|limpiar} → {listo, listo_inm_at}."""
    fecha, error = _listo_inm("conjuntos_visitante", cid)
    if error:
        return error
    _cache_bust()
    return _resp_listo(fecha)


@qr_interno_bp.post("/inmuebles/<int:iid>/listo-inm")
@requiere_token
def inmueble_listo_inm(iid):
    """Body: {accion: toggle|marcar|limpiar} → {listo, listo_inm_at}."""
    fecha, error = _listo_inm("inmuebles_visitante", iid)
    if error:
        return error
    return _resp_listo(fecha)


# ── Inmuebles (inmuebles_visitante: datos del inmueble) ─────────────────────
# Las etapas del seguimiento (bienvenida_at, datos_confirmado_at, ...) NO van
# aquí: son de propietarios (/interno/v1/seguimiento/... en ese servicio).

TIPOS_INMUEBLE = {"apartamento", "casa", "oficina", "parqueadero",
                  "deposito", "habitacion", "local"}
_NUMEROS = ("habitaciones", "banos", "m2", "precio")
_EDITABLES = ("nro", "operacion", "tipo", *_NUMEROS, "propietario_telefono",
              "propietario_username")
_ALTERNABLES = ("activo", "es_inmobiliaria")


def _datos_inmueble(d, parcial):
    """Valida y normaliza los campos. Devuelve (campos, error)."""
    campos = {}
    if "operacion" in d or not parcial:
        if d.get("operacion") not in ("arriendo", "venta"):
            return None, "operacion_invalida"
        campos["operacion"] = d["operacion"]
    if "tipo" in d or not parcial:
        tipo = (d.get("tipo") or "").strip().lower()
        if tipo in TIPOS_INMUEBLE:
            campos["tipo"] = tipo
        elif not parcial:
            campos["tipo"] = "apartamento"
    if "nro" in d or not parcial:
        campos["nro"] = (str(d.get("nro") or "")).strip() or "(sin especificar)"
    for n in _NUMEROS:
        if n in d or not parcial:
            v = d.get(n)
            if v in (None, ""):
                v = 0 if n == "precio" else None
            try:
                v = None if v is None else int(v)
            except (TypeError, ValueError):
                return None, "valores_invalidos"
            if v is not None and v < 0:
                if n == "precio":
                    v = 0
                else:
                    return None, "valores_invalidos"
            campos[n] = v
    if "propietario_telefono" in d or not parcial:
        campos["propietario_telefono"] = _texto(d, "propietario_telefono")
    if "propietario_username" in d or not parcial:
        # Usuario de WhatsApp sin la @ inicial; vacío = NULL.
        u = str(d.get("propietario_username") or "").strip().lstrip("@").strip()
        campos["propietario_username"] = u or None
    return campos, None


@qr_interno_bp.post("/inmuebles")
@requiere_token
def inmueble_crear():
    """Body: {conjunto_id, operacion, tipo?, nro?, habitaciones?, banos?,
    m2?, precio?, propietario_telefono?, propietario_username?} → 201 {id}."""
    d = _json()
    try:
        cid = int(d.get("conjunto_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "falta_campo"}), 400
    campos, error = _datos_inmueble(d, parcial=False)
    if error:
        return jsonify({"error": error}), 400
    cols = ", ".join(campos)
    marcas = ", ".join(["%s"] * len(campos))
    with db._conexion_directa(timeout=10) as conn:
        if not conn.execute("SELECT 1 FROM conjuntos_visitante WHERE id = %s",
                            (cid,)).fetchone():
            return jsonify({"error": "conjunto_no_encontrado"}), 404
        iid = conn.execute(
            f"INSERT INTO inmuebles_visitante (conjunto_id, {cols}, fuente, activo) "
            f"VALUES (%s, {marcas}, 'petra', TRUE) RETURNING id",
            (cid, *campos.values())).fetchone()[0]
        conn.commit()
    log.info("[interno] inmueble %s creado en conjunto %s", iid, cid)
    return jsonify({"ok": True, "id": iid, "conjunto_id": cid}), 201


@qr_interno_bp.patch("/inmuebles/<int:iid>")
@requiere_token
def inmueble_editar(iid):
    """Cambia solo los campos enviados (de _EDITABLES). Un tipo inválido se
    ignora. → {ok, conjunto_id}."""
    d = {k: v for k, v in _json().items() if k in _EDITABLES}
    campos, error = _datos_inmueble(d, parcial=True)
    if error:
        return jsonify({"error": error}), 400
    if not campos:
        return jsonify({"error": "sin_campos", "editables": _EDITABLES}), 400
    sets = ", ".join(f"{c} = %s" for c in campos)
    with db._conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            f"UPDATE inmuebles_visitante SET {sets} WHERE id = %s RETURNING conjunto_id",
            (*campos.values(), iid)).fetchone()
        conn.commit()
    if not fila:
        return jsonify({"error": "no_encontrado"}), 404
    return jsonify({"ok": True, "conjunto_id": fila[0]})


@qr_interno_bp.post("/inmuebles/<int:iid>/alternar")
@requiere_token
def inmueble_alternar(iid):
    """Invierte un flag. Body: {campo: activo|es_inmobiliaria} → {valor}."""
    campo = _json().get("campo")
    if campo not in _ALTERNABLES:
        return jsonify({"error": "campo_invalido", "validos": _ALTERNABLES}), 400
    with db._conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            f"UPDATE inmuebles_visitante SET {campo} = NOT COALESCE({campo}, FALSE) "
            f" WHERE id = %s RETURNING conjunto_id, {campo}", (iid,)).fetchone()
        conn.commit()
    if not fila:
        return jsonify({"error": "no_encontrado"}), 404
    return jsonify({"ok": True, "conjunto_id": fila[0], "valor": fila[1]})


@qr_interno_bp.post("/inmuebles/<int:iid>/gestion-petra")
@requiere_token
def inmueble_gestion_petra(iid):
    """Alterna gestionado_por_petra. Al activarlo guarda el teléfono del
    propietario y pone el del operador. Body: {operador_telefono}.
    → {gestionado} | 400 falta_operador."""
    operador = _texto(_json(), "operador_telefono")
    with db._conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "SELECT conjunto_id, gestionado_por_petra FROM inmuebles_visitante "
            " WHERE id = %s FOR UPDATE", (iid,)).fetchone()
        if not fila:
            return jsonify({"error": "no_encontrado"}), 404
        if not fila[1]:
            if not operador:
                return jsonify({"error": "falta_operador"}), 400
            conn.execute(
                "UPDATE inmuebles_visitante SET gestionado_por_petra = TRUE, "
                "  propietario_telefono_original = "
                "      COALESCE(propietario_telefono_original, propietario_telefono), "
                "  propietario_telefono = %s WHERE id = %s", (operador, iid))
        else:
            conn.execute(
                "UPDATE inmuebles_visitante SET gestionado_por_petra = FALSE, "
                "  propietario_telefono = "
                "      COALESCE(propietario_telefono_original, propietario_telefono), "
                "  propietario_telefono_original = NULL WHERE id = %s", (iid,))
        conn.commit()
    return jsonify({"ok": True, "conjunto_id": fila[0], "gestionado": not fila[1]})


@qr_interno_bp.delete("/inmuebles/<int:iid>")
@requiere_token
def inmueble_eliminar(iid):
    """Borra el inmueble (definitivo). → {ok, conjunto_id}."""
    with db._conexion_directa(timeout=10) as conn:
        fila = conn.execute("DELETE FROM inmuebles_visitante WHERE id = %s "
                            "RETURNING conjunto_id", (iid,)).fetchone()
        conn.commit()
    if not fila:
        return jsonify({"error": "no_encontrado"}), 404
    log.info("[interno] inmueble %s eliminado", iid)
    return jsonify({"ok": True, "conjunto_id": fila[0]})


@qr_interno_bp.post("/inmuebles/eliminar")
@requiere_token
def inmuebles_eliminar_varios():
    """Body: {ids: [..]} → {eliminados}."""
    try:
        ids = [int(i) for i in (_json().get("ids") or [])]
    except (TypeError, ValueError):
        return jsonify({"error": "ids_invalidos"}), 400
    if not ids:
        return jsonify({"error": "sin_ids"}), 400
    with db._conexion_directa(timeout=15) as conn:
        n = conn.execute("DELETE FROM inmuebles_visitante WHERE id = ANY(%s)",
                         (ids,)).rowcount
        conn.commit()
    log.info("[interno] %s inmuebles eliminados", n)
    return jsonify({"ok": True, "eliminados": n})
