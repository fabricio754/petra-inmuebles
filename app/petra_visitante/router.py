"""Dispatcher principal del flujo VISITANTE (lectores de QR).

Estado persistido en `contactos.meta->>'visitante_estado'` (jsonb).
Datos auxiliares (conjunto_id, borrador de publicación, inmueble en
foco, etc.) se guardan en el mismo `contactos.meta`.

Multi-select de inmuebles — camino A' (WhatsApp Flow)
-----------------------------------------------------
Si la env `PETRA_FLOW_INMUEBLES_ID` está seteada (= flow_id publicado
en Meta), `_mostrar_lista` envía un `interactive.type=flow` con los
items en `flow_action_payload.data.items`. El visitante abre la
pantalla nativa, marca los que le interesan, confirma y el webhook
recibe un `nfm_reply` que vuelve acá como `flow_response` en
`handle_message`. Entonces `_procesar_flow_submit` persiste la
selección en `petra_interesados_qr` + `visitante_contactos` y manda UN
mensaje por inmueble con el link wa.me del propietario — sin resumen
intermedio.

Si la env NO está seteada, `_mostrar_lista` cae al carrito nativo
(camino B, PR #328) que sigue siendo el default por compat.
Setup Meta del Flow: ver `docs/WHATSAPP_FLOW_INMUEBLES.md`.

Estados (string, el router hace split por ':' para extraer sub-id):
    menu
    arriendo_lista
    arriendo_detalle:{inmueble_id}
    arriendo_contactar:{inmueble_id}
    venta_lista
    venta_detalle:{inmueble_id}
    venta_contactar:{inmueble_id}
    publicar_operacion
    publicar_tipo
    publicar_identificador
    publicar_area
    publicar_precio
    publicar_autorizacion
    publicar_hecho

Entrada ÚNICA: `handle_message(telefono, texto, button_id, list_id,
contacto_nombre, wa_msg_id)`. El webhook_worker ya hizo dedup del
wamid y mandó el typing indicator — no hace falta repetirlo acá.
"""
import json
import logging
import os
import re
import time
import unicodedata
from urllib.parse import quote

from app import db as _db
from app import petra_wa as _pwa
from app.petra_visitante import menus as _menus
from app.petra_visitante import qr_parser as _qr
from app.petra_visitante import textos as T

log = logging.getLogger(__name__)


def _petra_flow_inmuebles_id():
    """ID del WhatsApp Flow (Meta Business Manager) para el multi-select
    de inmuebles. Se lee en cada invocación — así cambia sin redeploy
    cuando Fabricio lo setea en Render. Vacío = flow deshabilitado y
    cae al carrito nativo (camino B)."""
    return (os.environ.get("PETRA_FLOW_INMUEBLES_ID") or "").strip()


def _petra_flow_publicar_id():
    """ID del WhatsApp Flow (Meta Business Manager) para publicar inmueble
    (formulario de 1 pantalla). Se lee en cada invocación. Vacío = flow
    deshabilitado y cae al chat-by-chat (publicar_tipo → publicar_identificador
    → publicar_area → publicar_precio → publicar_autorizacion).

    Doc: docs/WHATSAPP_FLOW_PUBLICAR_INMUEBLE.md
    """
    return (os.environ.get("PETRA_FLOW_PUBLICAR_ID") or "").strip()


# Límite duro de items en una pantalla de WhatsApp Flow (CheckboxGroup).
# Meta rechaza payloads con más — truncamos y avisamos en el body.
_FLOW_MAX_ITEMS = 30


# ---------------------------------------------------------------------------
# Detección de "soy visitante vs soy agente"
# ---------------------------------------------------------------------------

_GREETINGS = {
    "hola", "holaa", "holaaa", "ola", "buenas",
    "buenos dias", "buenas tardes", "buenas noches",
    "hey", "hi", "hello",
    "menu", "hogar", "inicio",
}

# Frases/palabras que gatillan el HOME MENU cuando llegan sin QR y sin
# flow activo. Match por substring o como palabra suelta — insensible a
# mayúsculas y a acentos.
_GREETINGS_HOME = (
    "hola", "buenas", "buenos dias", "buenas tardes", "buenas noches",
    "quiero info", "info", "me interesa", "hey", "hi",
)


def _strip_accents(s):
    if not s:
        return ""
    return "".join(
        c for c in unicodedata.normalize("NFD", s)
        if unicodedata.category(c) != "Mn"
    )


def _normalize(texto):
    return _strip_accents((texto or "").strip().lower())


def _es_saludo(texto):
    t = _normalize(texto).strip(" .,!¡?¿").split("\n", 1)[0]
    if not t:
        return False
    if t in _GREETINGS:
        return True
    palabras = t.split()
    primera = palabras[0] if palabras else ""
    if primera in _GREETINGS:
        return True
    # Nuevo: frases/palabras del HOME menu (substring o palabra suelta).
    tokens = set(re.findall(r"\w+", t))
    for g in _GREETINGS_HOME:
        if " " in g:
            if g in t:
                return True
        elif g in tokens:
            return True
    return False


def _hard_override_agente(texto):
    """`soy agente` fuerza salir del flujo visitante — pase lo que pase."""
    return "soy agente" in _normalize(texto)


def _leer_contacto(conn, telefono):
    """Devuelve (estado_agente, meta_dict). Si el contacto no existe, (None, {}).

    - estado_agente viene de petra_contacto_roles.metadata (donde el flow
      agente lo guarda canónicamente).
    - meta es petra_contactos.meta (jsonb) donde el flow visitante guarda su
      estado efímero: visitante_estado, visitante_conjunto_id, carrito_arr,
      carrito_ven, etc. La tabla legacy `contactos` fue eliminada en la
      limpieza Massi.
    """
    estado_c = None
    meta = {}
    try:
        row = conn.execute(
            "SELECT c.meta, r.metadata->>'estado_agente' "
            "FROM petra_contactos c "
            "LEFT JOIN petra_contacto_roles r "
            "  ON r.contacto_id = c.id AND r.rol = 'agente_petra' "
            "WHERE c.telefono = %s",
            (telefono,),
        ).fetchone()
        if row:
            if row[0]:
                meta = dict(row[0]) if isinstance(row[0], dict) else dict(row[0])
            estado_c = row[1]
    except Exception:
        pass
    return estado_c, meta


def _upsert_y_leer_contacto(conn, telefono, nombre=None):
    """Combina _upsert_contacto + _leer_contacto en 1 roundtrip con
    ON CONFLICT RETURNING. Evita el ciclo SELECT→UPDATE→SELECT que corría
    secuencial (3 roundtrips) y ahora es un solo INSERT ... DO UPDATE.
    Devuelve (contacto_id, estado_agente, meta_dict)."""
    try:
        row = conn.execute(
            "WITH ins AS ("
            "  INSERT INTO petra_contactos (telefono, nombre) "
            "  VALUES (%s, %s) "
            "  ON CONFLICT (telefono) DO UPDATE SET "
            "    nombre = COALESCE(petra_contactos.nombre, EXCLUDED.nombre), "
            "    updated_at = NOW() "
            "  RETURNING id, meta"
            ") "
            "SELECT ins.id, ins.meta, r.metadata->>'estado_agente' "
            "  FROM ins "
            "  LEFT JOIN petra_contacto_roles r "
            "    ON r.contacto_id = ins.id AND r.rol = 'agente_petra'",
            (telefono, nombre),
        ).fetchone()
        if row:
            cid = row[0]
            meta_raw = row[1]
            meta = dict(meta_raw) if isinstance(meta_raw, dict) else (meta_raw or {})
            if not isinstance(meta, dict):
                meta = {}
            estado = row[2]
            return cid, estado, meta
    except Exception:
        log.exception("[visitante] _upsert_y_leer_contacto fallo tel=%s", telefono)
    # Fallback al camino viejo (2 queries) si el combinado falla.
    _upsert_contacto(conn, telefono, nombre=nombre)
    estado, meta = _leer_contacto(conn, telefono)
    return None, estado, meta


def es_visitante(telefono, texto):
    """¿Este mensaje le toca al flujo visitante o al de agentes?

    Reglas (en orden):
      1) `soy agente` como override duro → False (y limpia visitante_estado).
      2) Marker `Cod:` en el texto (QR recién escaneado) → True SIEMPRE,
         incluso si el teléfono ya está registrado como agente. El QR es
         una acción explícita: la persona está parada frente al edificio.
      3) Visitante ya en flow (sticky) → True, incluso si el teléfono
         también es agente. Si no, los botones del menú visitante caerían
         al flow de agentes en el próximo mensaje.
      4) Si el agente está en algún estado real (recolectando, inscrito, …),
         el flow de agentes manda → False.
      5) Saludo (`hola`, `menu`, etc.) sin ser agente conocido → True.
      6) Resto → False (que lo tome la cascada legacy).
    """
    try:
        with _db._conexion_directa(timeout=5) as conn:
            estado_agente, meta = _leer_contacto(conn, telefono)
            vis_estado = (meta or {}).get("visitante_estado")

            # 1) Override duro: `soy agente` saca al visitante del flow.
            if _hard_override_agente(texto):
                if vis_estado:
                    meta.pop("visitante_estado", None)
                    meta.pop("visitante_conjunto_id", None)
                    meta.pop("visitante_pub", None)
                    _guardar_meta(conn, telefono, meta)
                return False

            # 2) QR escaneado recién — prioridad absoluta sobre estado agente.
            if _qr.tiene_marker_qr(texto):
                return True

            # 3) Visitante ya en flow — sticky, prioridad sobre agente.
            if vis_estado:
                return True

            # 4) Agente ya identificado — el agent flow manda.
            if estado_agente and estado_agente != "desconocido":
                return False

            # 5) Saludo de alguien sin flag de agente.
            if _es_saludo(texto):
                return True
    except Exception:
        log.exception("[visitante] es_visitante fallo tel=%s", telefono)
        return False
    return False


# ---------------------------------------------------------------------------
# Persistencia de estado — contactos.meta jsonb
# ---------------------------------------------------------------------------

def _upsert_contacto(conn, telefono, nombre=None):
    row = conn.execute(
        "SELECT id FROM petra_contactos WHERE telefono=%s", (telefono,),
    ).fetchone()
    if row:
        # Siempre tocamos updated_at para registrar la última interacción
        # (lo usa el panel de Usuarios para "última conexión").
        if nombre:
            conn.execute(
                "UPDATE petra_contactos "
                "   SET nombre=COALESCE(nombre, %s), updated_at=NOW() "
                " WHERE telefono=%s",
                (nombre, telefono),
            )
        else:
            conn.execute(
                "UPDATE petra_contactos SET updated_at=NOW() "
                " WHERE telefono=%s",
                (telefono,),
            )
        return row[0]
    r = conn.execute(
        "INSERT INTO petra_contactos (telefono, nombre) VALUES (%s, %s) RETURNING id",
        (telefono, nombre),
    ).fetchone()
    return r[0]


def _guardar_meta(conn, telefono, meta):
    conn.execute(
        "UPDATE petra_contactos SET meta=%s::jsonb, updated_at=NOW() "
        " WHERE telefono=%s",
        (json.dumps(meta or {}), telefono),
    )


def _set_estado(conn, telefono, estado, meta=None, extra=None):
    """Setea `visitante_estado` dentro de `meta`. `extra` son otras keys
    que se mezclan al mismo tiempo (ahorra una query)."""
    meta = dict(meta or {})
    meta["visitante_estado"] = estado
    if extra:
        meta.update(extra)
    _guardar_meta(conn, telefono, meta)
    return meta


# ---------------------------------------------------------------------------
# Resolución del conjunto a partir del contacto / QR
# Cache en memoria: los conjuntos cambian poquísimo (solo cuando creás uno
# nuevo en el panel). TTL 5 min ahorra ~100ms de latencia DB por cada
# mensaje entrante que entra al flow visitante.
# Si en el panel creás/editás un conjunto, se verá reflejado en 5min max.
# ---------------------------------------------------------------------------

import time as _time
_CONJUNTO_CACHE = {"by_codigo": {}, "by_id": {}, "ts": 0.0, "ttl": 300.0}


def _conjunto_cache_bust():
    """Invalida el cache. Llamar desde el panel cuando se crea/edita/borra
    un conjunto para que los cambios se vean sin esperar los 5 min."""
    _CONJUNTO_CACHE["by_codigo"] = {}
    _CONJUNTO_CACHE["by_id"] = {}
    _CONJUNTO_CACHE["ts"] = 0.0


def _refrescar_conjuntos_cache(conn):
    rows = conn.execute(
        "SELECT id, codigo, nombre, ciudad FROM conjuntos_visitante"
    ).fetchall()
    by_codigo, by_id = {}, {}
    for r in rows:
        d = {"id": r[0], "codigo": r[1], "nombre": r[2], "ciudad": r[3]}
        by_codigo[r[1]] = d
        by_id[r[0]] = d
    _CONJUNTO_CACHE["by_codigo"] = by_codigo
    _CONJUNTO_CACHE["by_id"] = by_id
    _CONJUNTO_CACHE["ts"] = _time.time()


# Pre-carga el caché de conjuntos cuando se prepara el pool de la DB, así
# la primera query del bot es instantánea (en vez de ~100ms a DB Virginia).
_db.registrar_hook_preparar(_refrescar_conjuntos_cache)


def _conjunto_por_codigo(conn, codigo):
    now = _time.time()
    if now - _CONJUNTO_CACHE["ts"] > _CONJUNTO_CACHE["ttl"]:
        try:
            _refrescar_conjuntos_cache(conn)
        except Exception:
            pass
    return _CONJUNTO_CACHE["by_codigo"].get(codigo)


def _conjunto_por_id(conn, cid):
    now = _time.time()
    if now - _CONJUNTO_CACHE["ts"] > _CONJUNTO_CACHE["ttl"]:
        try:
            _refrescar_conjuntos_cache(conn)
        except Exception:
            pass
    return _CONJUNTO_CACHE["by_id"].get(cid)


def _resolver_conjunto(conn, telefono, texto, meta):
    """Devuelve (conjunto_dict, meta_actualizada). Si el texto trae QR,
    actualiza el conjunto en meta. Si no, intenta recuperar el ya
    guardado. Si no hay nada, devuelve (None, meta)."""
    qr = _qr.parsear_qr(texto)
    if qr:
        c = _conjunto_por_codigo(conn, qr["codigo"])
        if c:
            meta = dict(meta or {})
            meta["visitante_conjunto_id"] = c["id"]
            return c, meta
        # Código no reconocido — avisa el router.
        return {"__no_encontrado__": True, "codigo": qr["codigo"]}, meta
    cid = (meta or {}).get("visitante_conjunto_id")
    if cid:
        c = _conjunto_por_id(conn, cid)
        if c:
            return c, meta
    return None, meta


# ---------------------------------------------------------------------------
# Query de inmuebles
# ---------------------------------------------------------------------------

def _listar_inmuebles(conn, conjunto_id, operacion, limite=10, excluir_ids=None):
    """Lista inmuebles activos. `excluir_ids` evita mostrar los ya elegidos
    en el carrito (multi-select PR #65 camino B)."""
    excluir_ids = list(excluir_ids or [])
    sql = (
        "SELECT id, nro, habitaciones, banos, m2, precio, fuente, tipo, "
        "       admin_valor, admin_incluida, propietario_telefono "
        "FROM inmuebles_visitante "
        "WHERE conjunto_id=%s AND operacion=%s AND activo=TRUE"
    )
    params = [conjunto_id, operacion]
    if excluir_ids:
        sql += " AND NOT (id = ANY(%s))"
        params.append(excluir_ids)
    # Orden: habitables (apto/casa/etc) primero, parqueaderos/depósitos
    # al final; dentro de cada grupo, menor a mayor por metros y precio.
    # Inmuebles SIN m² van al final del grupo; sin precio mantienen su
    # posición por m².
    sql += (" ORDER BY"
            "  CASE LOWER(COALESCE(tipo, ''))"
            "    WHEN 'apartamento' THEN 1"
            "    WHEN 'apto'        THEN 1"
            "    WHEN 'casa'        THEN 2"
            "    WHEN 'oficina'     THEN 3"
            "    WHEN 'local'       THEN 4"
            "    WHEN 'habitacion'  THEN 5"
            "    WHEN 'parqueadero' THEN 8"
            "    WHEN 'deposito'    THEN 9"
            "    ELSE 6"
            "  END ASC,"
            "  m2 ASC NULLS LAST,"
            "  (precio IS NULL OR precio = 0) ASC,"
            "  precio ASC,"
            "  creado_en DESC"
            " LIMIT %s")
    params.append(limite)
    rows = conn.execute(sql, tuple(params)).fetchall()
    return [
        {"id": r[0], "nro": r[1], "hab": r[2], "banos": r[3],
         "m2": r[4], "precio": r[5], "fuente": r[6], "tipo": r[7],
         "admin_valor": r[8], "admin_incluida": r[9],
         "propietario_telefono": r[10]}
        for r in rows
    ]


def _get_inmuebles_batch(conn, conjunto_id, ids):
    """Trae {id: dict} para una lista de ids. Útil para render del carrito."""
    if not ids:
        return {}
    try:
        rows = conn.execute(
            "SELECT id, nro, tipo FROM inmuebles_visitante "
            "WHERE conjunto_id=%s AND id = ANY(%s) AND activo=TRUE",
            (conjunto_id, list(ids)),
        ).fetchall()
    except Exception:
        log.exception("[visitante] get_inmuebles_batch fallo")
        return {}
    return {r[0]: {"id": r[0], "nro": r[1], "tipo": r[2]} for r in rows}


# --- Carrito multi-select (PR #65 camino B) --------------------------------
_CARRITO_KEY = {"arriendo": "carrito_arr", "venta": "carrito_ven"}


def _carrito_ids(meta, operacion):
    key = _CARRITO_KEY[operacion]
    val = meta.get(key) or []
    # Normaliza por si vino de JSONB como lista de str o mixto.
    out = []
    for v in val:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return out


def _carrito_set(meta, operacion, ids):
    meta[_CARRITO_KEY[operacion]] = list({int(i) for i in ids})


def _carrito_vacio(meta, operacion):
    meta.pop(_CARRITO_KEY[operacion], None)


def _get_inmueble(conn, inmueble_id, conjunto_id):
    row = conn.execute(
        "SELECT id, nro, habitaciones, banos, m2, precio, fuente, operacion, tipo "
        "FROM inmuebles_visitante "
        "WHERE id=%s AND conjunto_id=%s AND activo=TRUE",
        (inmueble_id, conjunto_id),
    ).fetchone()
    if not row:
        return None
    return {"id": row[0], "nro": row[1], "hab": row[2], "banos": row[3],
            "m2": row[4], "precio": row[5], "fuente": row[6],
            "operacion": row[7], "tipo": row[8]}


def _crear_inmueble(conn, conjunto_id, operacion, tipo, hab, banos, m2, precio,
                    propietario_telefono, nro):
    """Inserta un inmueble publicado por un visitante. `tipo` es la key
    canónica (apto/casa/parqueadero/habitacion/deposito). `nro` lo
    escribió el propietario — no se auto-genera."""
    r = conn.execute(
        "INSERT INTO inmuebles_visitante "
        "(conjunto_id, tipo, nro, operacion, habitaciones, banos, m2, precio, "
        " propietario_telefono, fuente) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'propietario') "
        "RETURNING id",
        (conjunto_id, tipo, nro, operacion, hab, banos, m2, precio,
         propietario_telefono),
    ).fetchone()
    return r[0]


# ---------------------------------------------------------------------------
# Helpers de envío
# ---------------------------------------------------------------------------

def _enviar(telefono, msg):
    try:
        _pwa.send_message(telefono, msg)
    except Exception:
        log.exception("[visitante] envío fallo tel=%s", telefono)


def _ir_a_menu(conn, telefono, conjunto, meta):
    meta = _set_estado(conn, telefono, "menu", meta=meta)
    _enviar(telefono, _menus.menu_principal(conjunto["nombre"]))
    return meta


# ---------------------------------------------------------------------------
# Dispatcher principal
# ---------------------------------------------------------------------------

_RE_NUM = re.compile(r"\d+")

ESTADOS_MENU_RESET = {"menu", None}

# Estados del HOME flow (sin conjunto). Son handleados por `_dispatch_home`
# y no requieren resolver un conjunto.
_HOME_STATES = {"home_menu", "home_mis_inmuebles", "home_mis_busquedas",
                "home_agentes_intro"}


# Intent: "quiero ser agente petra" (y variantes).  Si el texto matchea,
# arrancamos directo el flujo de inscripción, sin pasar por el home.
_RE_QUIERO_SER_AGENTE = re.compile(
    r"\b(quiero|me\s+quiero|me\s+gustar[ií]a|quisiera)\s+"
    r"(ser|unir(me)?\s+a|hacer(me)?|trabajar\s+con|aplicar)"
    r"[\w\s]{0,30}?"
    r"(agente|asesora?|petra)",
    re.IGNORECASE,
)


def _es_intent_quiero_agente(texto):
    t = (texto or "").strip().lower()
    if not t:
        return False
    if _RE_QUIERO_SER_AGENTE.search(t):
        return True
    # Matches explícitos cortos.
    if ("ser agente petra" in t) or ("quiero ser agente" in t) \
            or ("quiero ser asesora" in t) or ("ser agente de petra" in t):
        return True
    return False


def _procesar_nudge_disponibilidad(conn, telefono, button_id):
    """Respuesta al nudge de viernes '¿sigue disponible?'.

    button_id = "VIS_INM_DISP:<id>"  → confirma disponibilidad
    button_id = "VIS_INM_NODISP:<id>" → desactiva inmueble (activo=FALSE)

    Solo actúa si el inmueble pertenece al propietario que responde,
    como check de seguridad básico.
    """
    try:
        _, _, raw_id = button_id.partition(":")
        iid = int(raw_id)
    except (ValueError, TypeError):
        return

    disponible = button_id.startswith("VIS_INM_DISP:")
    try:
        row = conn.execute(
            "SELECT tipo, nro, propietario_telefono FROM inmuebles_visitante "
            " WHERE id=%s",
            (iid,),
        ).fetchone()
        if not row:
            return
        tipo, nro, prop_tel = row
        if (prop_tel or "").strip() != (telefono or "").strip():
            log.warning("[viernes-disp] tel %s intentó responder inm %s "
                        "de otro propietario %s", telefono, iid, prop_tel)
            return

        if disponible:
            _enviar(telefono, _menus.texto(
                "¡Gracias! 💜 Seguimos mostrándolo a los interesados."
            ))
            log.info("[viernes-disp] tel=%s inm=%s CONFIRMADO disponible",
                     telefono, iid)
        else:
            conn.execute(
                "UPDATE inmuebles_visitante SET activo=FALSE WHERE id=%s",
                (iid,),
            )
            tipo_cap = (tipo or "inmueble").capitalize()
            nro_txt = (f" #{nro}" if nro and nro != "(sin especificar)"
                       else "")
            _enviar(telefono, _menus.texto(
                f"✅ Listo, retiramos tu *{tipo_cap}{nro_txt}* de la lista.\n\n"
                "Cuando quieras volver a publicarlo, escribí *menú*. 💜"
            ))
            log.info("[viernes-disp] tel=%s inm=%s DESACTIVADO",
                     telefono, iid)
    except Exception:
        log.exception("[viernes-disp] procesar fallo tel=%s button=%s",
                      telefono, button_id)


def handle_message(telefono, texto, button_id=None, list_id=None,
                   contacto_nombre=None, wa_msg_id=None,
                   flow_response=None):
    """Punto de entrada único del flujo visitante. Mide tiempo + resultado
    vía app.metricas (etapa=visitante_handle_message)."""
    try:
        from app.metricas import marcar_paso
        import time as _t
        _t0 = _t.time()
    except Exception:
        marcar_paso = None
        _t0 = None
    try:
        _ret = _handle_message_impl(
            telefono, texto, button_id=button_id, list_id=list_id,
            contacto_nombre=contacto_nombre, wa_msg_id=wa_msg_id,
            flow_response=flow_response)
        if marcar_paso and _t0 is not None:
            marcar_paso("visitante_handle_message", "ok",
                        int((_t.time() - _t0) * 1000), telefono=telefono)
        return _ret
    except Exception as _e:
        if marcar_paso and _t0 is not None:
            marcar_paso("visitante_handle_message", "fallo",
                        int((_t.time() - _t0) * 1000),
                        error=f"{type(_e).__name__}: {str(_e)[:150]}",
                        telefono=telefono)
        raise


def _handle_message_impl(telefono, texto, button_id=None, list_id=None,
                         contacto_nombre=None, wa_msg_id=None,
                         flow_response=None):
    """Implementación real (ver docstring de handle_message).

    `flow_response` llega cuando el usuario completó un WhatsApp Flow
    (nfm_reply). Si viene, se procesa primero y se corta el resto del
    dispatch — el Flow es la fuente de verdad del turno.
    """
    try:
        with _db._conexion_directa(timeout=5) as conn:
            _, _, meta = _upsert_y_leer_contacto(conn, telefono, nombre=contacto_nombre)

            # ---- Comando global "menu" / "menú" / "opciones" / "ayuda" ----
            # Si el usuario tiene un conjunto en meta (último escaneado),
            # mostramos su menú principal. Si no, le pedimos escanear QR.
            if texto and texto.strip().lower() in (
                    "menu", "menú", "opciones", "ayuda", "help"):
                cid = (meta or {}).get("visitante_conjunto_id")
                if cid:
                    conjunto = _conjunto_por_id(conn, cid)
                    if conjunto:
                        _enviar(telefono,
                                _menus.menu_principal(conjunto["nombre"]))
                        return
                _enviar(telefono, _menus.texto(
                    "👋 ¡Hola! Para ver opciones, escaneá el QR del "
                    "conjunto en la entrada.\n\n"
                    "Si sos propietario y querés publicar tu inmueble, "
                    "también te lo guiamos desde el QR del edificio."))
                return

            # ---- Nudge viernes "¿sigue disponible?" ----------------------
            # Botones de respuesta al nudge de disponibilidad (scheduler).
            # Se maneja arriba de todo para que funcione aunque el
            # propietario no tenga flujo visitante activo.
            if button_id and (button_id.startswith("VIS_INM_DISP:") or
                              button_id.startswith("VIS_INM_NODISP:")):
                _procesar_nudge_disponibilidad(conn, telefono, button_id)
                return

            # ---- Nudge buscador: ¿sigue buscando o ya encontró? ---------
            if button_id in ("VIS_BUSC_SIGO", "VIS_BUSC_ENCONTRE"):
                if button_id == "VIS_BUSC_SIGO":
                    _enviar(telefono, _menus.texto(
                        "¡Dale! 💜 Escribí *menú* cuando quieras ver más "
                        "opciones o volver a buscar."
                    ))
                    log.info("[busc-fup] tel=%s SIGO_BUSCANDO", telefono)
                else:
                    _enviar(telefono, _menus.texto(
                        "¡Qué bueno! 🎉 Nos alegra que encontraste "
                        "lo que buscabas. Si en el futuro necesitás "
                        "algo más, acá estamos. 💜"
                    ))
                    log.info("[busc-fup] tel=%s ENCONTRE", telefono)
                return

            # ---- Submit de WhatsApp Flow (nfm_reply) ---------------------
            # El Flow trae su propio contexto; no dispatcheamos por estado.
            # Hay 2 Flows posibles: "Ver inmuebles" (multi-select) y
            # "Publicar inmueble" (formulario). Ramificamos por el flag
            # que dejamos en meta cuando enviamos cada uno.
            if flow_response is not None:
                # Routing por CONTENIDO del response (más robusto que meta,
                # que puede quedar stale si el visitante abre uno y después
                # el otro sin terminar el primero).
                # Publicar manda tipo/precio_millones/torre/apto/... en el
                # response (payload del submit del formulario).
                # Ver inmuebles manda selected_ids/selected_items/ids/items.
                _rp = flow_response if isinstance(flow_response, dict) else {}
                if "response" in _rp and isinstance(_rp.get("response"), dict):
                    _rp = _rp["response"]
                _es_ver = any(k in _rp for k in
                              ("selected_ids", "selected_items",
                               "ids", "items"))
                _es_publicar = any(k in _rp for k in
                                   ("tipo", "precio_millones", "precio",
                                    "torre", "apto", "operacion"))
                if _es_ver and not _es_publicar:
                    _procesar_flow_submit(conn, telefono, meta, flow_response)
                elif _es_publicar:
                    _procesar_flow_publicar_submit(conn, telefono, meta,
                                                   flow_response)
                elif (meta or {}).get("flow_publicar_conjunto_id"):
                    _procesar_flow_publicar_submit(conn, telefono, meta,
                                                   flow_response)
                else:
                    _procesar_flow_submit(conn, telefono, meta, flow_response)
                return

            vis_estado_raw = (meta or {}).get("visitante_estado") or ""
            base_vis = vis_estado_raw.split(":", 1)[0]
            qr_present = _qr.tiene_marker_qr(texto)

            # ---- Idle timeout 5 min --------------------------------------
            # Si el visitante vuelve a escribir con un mensaje normal (texto
            # sin botón/lista/flow/QR) después de >5 min sin actividad, le
            # mandamos un mensaje de cierre con botón Menú en vez del menú
            # de bienvenida. El próximo tap al Menú lo re-abre normal.
            _ahora_ts = int(time.time())
            _last_ts = int((meta or {}).get("ultimo_msg_ts") or 0)
            meta["ultimo_msg_ts"] = _ahora_ts
            _idle_sec = _ahora_ts - _last_ts if _last_ts else 0
            if (_last_ts and _idle_sec > 300
                    and not button_id and not list_id
                    and not qr_present):
                _guardar_meta(conn, telefono, meta)
                _enviar(telefono, {
                    "type": "buttons",
                    "text": ("💤 Tu sesión anterior se cerró por "
                             "inactividad.\n\n"
                             "Tocá el botón de abajo cuando quieras seguir."),
                    "buttons": [
                        {"id": "VIS_MENU", "title": "🏠 Menú"},
                    ],
                })
                return
            _guardar_meta(conn, telefono, meta)

            # ---- Intent "quiero ser agente petra" ------------------------
            # Si el usuario escribe directamente esa intención (sin botón),
            # saltamos todo el home y lo mandamos al flujo de inscripción.
            if (not qr_present and not button_id and not list_id
                    and _es_intent_quiero_agente(texto)):
                _start_agent_flow(conn, telefono, meta, contacto_nombre)
                return

            # ---- HOME flow (sin QR, sin conjunto) ------------------------
            # Si el usuario ya está en home_* y no mandó un QR nuevo, atiende
            # el home dispatcher. Un QR hace fall-through al flow con conjunto.
            if not qr_present and base_vis in _HOME_STATES:
                _dispatch_home(conn, telefono, texto, button_id, list_id,
                               meta, base_vis, contacto_nombre)
                return

            # Saludo sin flow activo → HOME, aunque haya un conjunto sticky.
            # Caso típico: alguien escaneó un QR hace días (Arrayanes queda
            # pegado en meta con visitante_estado=menu) y hoy escribe
            # "Hola quiero info" — queremos el home menu, no el menú de
            # Arrayanes. Consideramos "sin flow activo" tanto el estado
            # vacío como "menu" (apenas abrió el menú del conjunto, no se
            # comprometió a nada).
            _NO_LOCK_STATES = {"", "menu"}
            if (base_vis in _NO_LOCK_STATES and not qr_present
                    and _es_saludo(texto)
                    and not button_id and not list_id):
                _dispatch_home(conn, telefono, texto, button_id, list_id,
                               meta, "home_menu", contacto_nombre)
                return

            # Resolver conjunto: QR en el texto, o el persistido.
            conjunto, meta = _resolver_conjunto(conn, telefono, texto, meta)

            if conjunto and conjunto.get("__no_encontrado__"):
                _enviar(telefono, _menus.texto(T.CODIGO_INVALIDO))
                return

            if not conjunto:
                # Sin conjunto. Si no hay flow activo y parece saludo → HOME.
                if not vis_estado_raw and _es_saludo(texto):
                    _dispatch_home(conn, telefono, texto, button_id, list_id,
                                   meta, "home_menu", contacto_nombre)
                    return
                _enviar(telefono, _menus.texto(T.SIN_CONJUNTO))
                return

            # Si el texto trae QR nuevo, siempre reinicia al menú.
            if qr_present:
                _guardar_meta(conn, telefono, meta)
                _ir_a_menu(conn, telefono, conjunto, meta)
                return

            # "menu" / "hola" / "inicio" / "hogar" como escape global.
            if _es_saludo(texto) and not button_id and not list_id:
                _ir_a_menu(conn, telefono, conjunto, meta)
                return

            estado = (meta or {}).get("visitante_estado") or "menu"
            try:
                _dispatch(conn, telefono, texto, button_id, list_id,
                          conjunto, meta, estado)
            except Exception:
                log.exception(
                    "[visitante] dispatch fallo tel=%s estado=%s",
                    telefono, estado,
                )
                _enviar(telefono, _menus.texto(T.FALLBACK))
    except Exception:
        log.exception("[visitante] handle_message fatal tel=%s", telefono)


def _dispatch(conn, telefono, texto, button_id, list_id,
              conjunto, meta, estado):
    # Botones globales del menú principal — funcionan desde CUALQUIER
    # estado. Si el user clickea un botón viejo del menú mientras está
    # viendo arriendos/ventas/publicar, respeta su intención en vez de
    # devolverlo al menú principal (bug: antes el fallback de _dispatch
    # mandaba la bienvenida de nuevo).
    if button_id == "VIS_MENU":
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    if button_id == "VIS_ARRIENDO":
        _mostrar_lista(conn, telefono, conjunto, meta, "arriendo")
        return
    if button_id == "VIS_COMPRAR":
        _mostrar_lista(conn, telefono, conjunto, meta, "venta")
        return
    if button_id == "VIS_PUBLICAR":
        _publicar_inicio(conn, telefono, conjunto, meta)
        return

    base = estado.split(":", 1)[0]

    # ---------- MENU ---------------------------------------------------
    if base == "menu":
        _ir_a_menu(conn, telefono, conjunto, meta)
        return

    # ---------- PUBLICAR — preview con 3 botones ---------------------
    if base == "publicar_confirmar":
        if button_id == "VIS_PUB_CONFIRMAR":
            _publicar_insertar_pendiente(conn, telefono, conjunto, meta)
            return
        if button_id == "VIS_PUB_CORREGIR":
            # Reabre el Flow para que corrija los datos.
            meta_c = dict(meta or {})
            meta_c.pop("publicar_pending", None)
            _mostrar_flow_publicar_inmueble(conn, telefono, conjunto, meta_c,
                                             operacion=None)
            return
        if button_id == "VIS_PUB_CANCELAR":
            meta_c = dict(meta or {})
            meta_c.pop("publicar_pending", None)
            _enviar(telefono, _menus.texto(
                "Cancelado. Tu inmueble no se publicó. 💜"
            ))
            _ir_a_menu(conn, telefono, conjunto, meta_c)
            return
        # Botón no reconocido: re-mostramos el preview.
        p = (meta or {}).get("publicar_pending") or {}
        if p:
            _enviar(telefono, _preview_publicar(p))
        else:
            _ir_a_menu(conn, telefono, conjunto, meta)
        return

    # ---------- ARRIENDO / VENTA — lista + carrito --------------------
    if base in ("arriendo_lista", "venta_lista", "arriendo_carrito",
                "venta_carrito"):
        op = "arriendo" if base.startswith("arriendo") else "venta"

        # Elegir item desde la lista → agregar al carrito.
        prefix_det = "VIS_ARR_DET:" if op == "arriendo" else "VIS_VEN_DET:"
        if list_id and list_id.startswith(prefix_det):
            try:
                iid = int(list_id.split(":", 1)[1])
            except (TypeError, ValueError):
                iid = None
            if iid is not None:
                _agregar_carrito(conn, telefono, conjunto, meta, op, iid)
                return

        # Botones del carrito.
        if button_id == "VIS_CART_AGREGAR":
            _mostrar_lista(conn, telefono, conjunto, meta, op)
            return
        if button_id == "VIS_CART_VACIAR":
            _carrito_vacio(meta, op)
            _guardar_meta(conn, telefono, meta)
            _ir_a_menu(conn, telefono, conjunto, meta)
            return
        if button_id == "VIS_CART_PEDIR":
            _pedir_contactos_carrito(conn, telefono, conjunto, meta, op)
            return

        # Si no reconocemos el botón, re-mostrar carrito o lista según
        # tenga items o no.
        if _carrito_ids(meta, op):
            _mostrar_carrito(conn, telefono, conjunto, meta, op)
        else:
            _mostrar_lista(conn, telefono, conjunto, meta, op)
        return

    # ---------- PUBLICAR ---------------------------------------------
    if base == "publicar_operacion":
        if button_id and button_id.startswith("VIS_PUB_OP:"):
            op = button_id.split(":", 1)[1]
            if op in ("arriendo", "venta"):
                _publicar_set_operacion(conn, telefono, conjunto, meta, op)
                return
        _publicar_inicio(conn, telefono, conjunto, meta)
        return

    if base == "publicar_tipo":
        if list_id and list_id.startswith("VIS_PUB_TIPO:"):
            _publicar_recibir_tipo(conn, telefono, conjunto, meta, list_id)
            return
        _enviar(telefono, _menus.texto(T.PUB_ERR_TIPO))
        _enviar(telefono, _menus.lista_tipos_publicar())
        return

    if base == "publicar_identificador":
        _publicar_recibir_identificador(conn, telefono, conjunto, meta, texto)
        return

    if base == "publicar_area":
        _publicar_recibir_area(conn, telefono, conjunto, meta, texto)
        return

    if base == "publicar_precio":
        _publicar_recibir_precio(conn, telefono, conjunto, meta, texto)
        return

    if base == "publicar_autorizacion":
        if button_id == "VIS_PUB_AUTH:si":
            _publicar_confirmar(conn, telefono, conjunto, meta)
            return
        if button_id == "VIS_PUB_AUTH:no":
            _enviar(telefono, _menus.texto(T.PUB_NO_AUTORIZO))
            meta.pop("visitante_pub", None)
            _set_estado(conn, telefono, "menu", meta=meta)
            _enviar(telefono, _menus.menu_principal(conjunto["nombre"]))
            return
        # Reenvía el resumen.
        _publicar_mostrar_resumen(conn, telefono, conjunto, meta)
        return

    if base == "publicar_hecho":
        _ir_a_menu(conn, telefono, conjunto, meta)
        return

    # Fallback — llevamos al menú.
    _ir_a_menu(conn, telefono, conjunto, meta)


# ---------------------------------------------------------------------------
# Sub-flows
# ---------------------------------------------------------------------------

_MAX_TARJETAS_DIRECTAS = 10


def _mostrar_tarjetas_directas(conn, telefono, conjunto, meta, operacion):
    """Camino C: envía UN mensaje interactivo por inmueble, con precio y
    botón CTA 'Hablar al dueño' que abre wa.me del propietario.

    Sin Flow, sin carrito. Topea en _MAX_TARJETAS_DIRECTAS para no spamear.
    Al final manda un mensaje con botón Menú.
    """
    inmuebles = _listar_inmuebles(conn, conjunto["id"], operacion)
    if not inmuebles:
        vacio = (T.LISTA_VACIA_ARRIENDO if operacion == "arriendo"
                 else T.LISTA_VACIA_VENTA).format(edificio=conjunto["nombre"])
        _enviar(telefono, _menus.solo_menu_boton(vacio))
        _set_estado(conn, telefono, "menu", meta=meta)
        return

    truncado = len(inmuebles) > _MAX_TARJETAS_DIRECTAS
    inmuebles_mostrar = inmuebles[:_MAX_TARJETAS_DIRECTAS]

    # Header con conteo.
    op_label = "Arriendos" if operacion == "arriendo" else "Ventas"
    cuenta = f"{len(inmuebles)}+" if truncado else str(len(inmuebles))
    _enviar(telefono, _menus.texto(
        f"🏠 *{op_label} en {conjunto['nombre']}*\n\n"
        f"✨ *{cuenta} inmuebles disponibles*"
        + (f"\n_(mostrando los {_MAX_TARJETAS_DIRECTAS} más recientes)_"
           if truncado else "")
    ))

    # Emojis + nombre por tipo.
    _TIPO_EMOJI_DIR = {
        "apartamento": "🏢 Apartamento",
        "apto": "🏢 Apartamento",
        "casa": "🏡 Casa",
        "oficina": "🏬 Oficina",
        "parqueadero": "🚗 Parqueadero",
        "deposito": "📦 Depósito",
        "habitacion": "🛏️ Habitación",
        "local": "🏪 Local",
    }

    for inm in inmuebles_mostrar:
        tipo_raw = (inm.get("tipo") or "inmueble").lower()
        tipo = _TIPO_EMOJI_DIR.get(tipo_raw, f"🏢 {tipo_raw.capitalize()}")
        nro = inm.get("nro") or inm["id"]
        precio = _fmt_precio(inm, operacion)
        m2 = inm.get("m2")
        av = inm.get("admin_valor")
        ai = inm.get("admin_incluida")

        # Línea 1: tipo + ubicación. Línea 2+: datos.
        detalles = []
        nro_str = str(nro).strip()
        if nro_str and nro_str != "(sin especificar)":
            detalles.append(f"#{nro_str}")
        if m2:
            detalles.append(f"{m2} m²")
        if operacion == "arriendo":
            if av and ai is False:
                detalles.append(f"+ admin ${av:,}")
            elif av and ai:
                detalles.append("admin incluida")
            elif ai is True:
                detalles.append("admin incluida")
            elif ai is False:
                detalles.append("+ admin")

        body = f"*{tipo}*\n{' · '.join(detalles)}"
        if precio:
            body += f"\n\n💰 *{precio}*"

        prop_tel = (inm.get("propietario_telefono") or "").strip()
        prop_clean = re.sub(r"\D", "", prop_tel)
        if prop_clean:
            # Saludo que menciona tipo + conjunto + origen (QR Petra) para
            # que el anunciante sepa de dónde viene el lead y recuerde
            # que autorizó la publicación. Reduce fricción de "¿quién eres?".
            tipo_saludo = (inm.get("tipo") or "inmueble").lower()
            saludo = (
                f"Hola, me interesa tu {tipo_saludo} en "
                f"{conjunto['nombre']}. Vi tu publicación en el QR de Petra."
            )
            url = f"https://wa.me/{prop_clean}?text={quote(saludo)}"
            try:
                _pwa.send_cta_url(
                    to=telefono,
                    body=body,
                    display_text="Enviar WhatsApp",
                    url=url,
                )
            except Exception:
                log.exception("[visitante] cards: send_cta_url fallo "
                              "tel=%s inm=%s", telefono, inm.get("id"))
                _enviar(telefono, _menus.texto(
                    f"{body}\n\n👉 Hablar: {url}"
                ))
        else:
            _enviar(telefono, _menus.texto(
                f"{body}\n_(sin contacto del propietario registrado)_"
            ))

    # Botón Menú al final.
    _enviar(telefono, {
        "type": "buttons",
        "text": "¿Querés hacer algo más? 💜",
        "buttons": [
            {"id": "VIS_MENU", "title": "🏠 Menú"},
        ],
    })
    _set_estado(conn, telefono, "menu", meta=meta)


def _mostrar_lista(conn, telefono, conjunto, meta, operacion):
    # Camino C — tarjetas directas (una por inmueble, botón "Hablar al
    # dueño"). Activo con env PETRA_INMUEBLES_CARDS=1. Sin Flow, sin
    # carrito — más visual y directo, uno a uno.
    if os.environ.get("PETRA_INMUEBLES_CARDS") == "1":
        _mostrar_tarjetas_directas(conn, telefono, conjunto, meta, operacion)
        return

    # Camino A' — WhatsApp Flow multi-select nativo (feature flag).
    # Si el env PETRA_FLOW_INMUEBLES_ID está seteado, usamos la pantalla
    # in-app de WhatsApp (checkboxes) en vez del carrito tradicional.
    if _petra_flow_inmuebles_id():
        _mostrar_flow_inmuebles(conn, telefono, conjunto, meta, operacion)
        return

    # Camino B — carrito nativo (PR #328), default por compat.
    # Excluye los inmuebles ya elegidos en el carrito así no re-aparecen.
    ya_en_carrito = _carrito_ids(meta, operacion)
    inmuebles = _listar_inmuebles(conn, conjunto["id"], operacion,
                                  excluir_ids=ya_en_carrito)
    if not inmuebles:
        # Si quedan items en carrito, el "fin de lista" lleva al carrito,
        # no al menú. Si no hay carrito y la lista era vacía, menú.
        if ya_en_carrito:
            _mostrar_carrito(conn, telefono, conjunto, meta, operacion)
            return
        vacio = (T.LISTA_VACIA_ARRIENDO if operacion == "arriendo"
                 else T.LISTA_VACIA_VENTA).format(edificio=conjunto["nombre"])
        _enviar(telefono, _menus.solo_menu_boton(vacio))
        _set_estado(conn, telefono, "menu", meta=meta)
        return
    nuevo_estado = "arriendo_lista" if operacion == "arriendo" else "venta_lista"
    _set_estado(conn, telefono, nuevo_estado, meta=meta)
    _enviar(telefono, _menus.lista_inmuebles(conjunto["nombre"],
                                             operacion, inmuebles))


# ---------------------------------------------------------------------------
# WhatsApp Flow multi-select — camino A' (PR #65)
# ---------------------------------------------------------------------------

def _fmt_precio(inm, operacion):
    """Formatea el precio para mostrar en el chat. inm['precio'] en pesos.

    - Arriendo: formato con comas (ej. $1,500,000) — más legible.
    - Venta: formato compacto en millones (ej. $650M) — valores grandes.
    """
    p = inm.get("precio") or 0
    try:
        p = int(p)
    except (TypeError, ValueError):
        return ""
    if p <= 0:
        return ""
    if operacion == "venta" and p >= 1_000_000:
        return f"${p // 1_000_000}M"
    return f"${p:,}"


# Monospace Unicode — convierte letras ASCII a su equivalente Unicode
# monospace. Da un toque "código/digital" elegante sin perder
# legibilidad de números y símbolos.
_CURSIVA_MAP = {}
_CURSIVA_UP = "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉"
_CURSIVA_LOW = "𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣"
# Nota: estos son chars múltiples bytes; iteramos sobre code points.
_up_chars = list(_CURSIVA_UP)
_low_chars = list(_CURSIVA_LOW)
for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
    if i < len(_up_chars):
        _CURSIVA_MAP[c] = _up_chars[i]
for i, c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    if i < len(_low_chars):
        _CURSIVA_MAP[c] = _low_chars[i]


def _a_cursiva(texto):
    """Convierte las letras ASCII del texto a cursiva Unicode. Deja
    números, símbolos, acentos y emojis intactos (acentos no se mapean
    porque la cursiva Mathematical Script no cubre latin-1 extended)."""
    if not texto:
        return texto
    return "".join(_CURSIVA_MAP.get(c, c) for c in texto)


_RE_TORRE = re.compile(r"torre[/\s]*(?:bloque\s*)?(\w+)", re.IGNORECASE)
_RE_BLOQUE = re.compile(r"bloque\s*(\w+)", re.IGNORECASE)
_RE_APTO = re.compile(r"apto\s*(\w+)", re.IGNORECASE)


def _nro_compacto(nro):
    """Normaliza el nro guardado (ej. 'Torre/Bloque 4 · Apto 1206') a una
    forma corta que entre en el item del Flow (title max 50 chars).

    Ejemplos:
      "Torre/Bloque 4 · Apto 1206" → "T4·1206"
      "Torre 3 · Apto 405"         → "T3·405"
      "Bloque B · Apto 15A"        → "B·15A"
      "201"                        → "201"
      "(sin especificar)"          → ""
    """
    if not nro:
        return ""
    s = str(nro).strip()
    if not s or s == "(sin especificar)":
        return ""
    torre = _RE_TORRE.search(s)
    bloque = _RE_BLOQUE.search(s)
    apto = _RE_APTO.search(s)
    partes = []
    if torre:
        partes.append(f"T{torre.group(1)}")
    elif bloque:
        partes.append(f"B{bloque.group(1)}")
    if apto:
        partes.append(apto.group(1))
    if partes:
        return "·".join(partes)
    return s[:20]


def _subtitulo_inm_flow(inm, operacion):
    """Línea secundaria del item en la pantalla del Flow. Formato COMPACTO
    (hab, baños abreviados) para que el precio quepa aunque el title del
    CheckboxGroup se trunque. Orden: precio primero (más importante),
    después hab/baños/m²."""
    partes = []
    precio = _fmt_precio(inm, operacion)
    if precio:
        partes.append(precio)
    # Admin: solo tiene sentido en arriendo. Compactamos para que entre
    # en el title (CheckboxGroup tiene ~50 chars).
    if operacion == "arriendo":
        av = inm.get("admin_valor")
        ai = inm.get("admin_incluida")
        if av and ai is False:
            # Aparte: muestra el valor compacto "+$450k"
            if av >= 1_000_000:
                partes.append(f"+${av/1_000_000:.1f}M".replace(".0M", "M"))
            elif av >= 1_000:
                partes.append(f"+${av//1_000}k")
            else:
                partes.append(f"+${av}")
        elif av and ai:
            partes.append("adm incl.")
        elif ai is True:
            partes.append("adm incl.")
        elif ai is False and not av:
            partes.append("+adm")
    m2 = inm.get("m2")
    if m2:
        partes.append(f"{m2}m²")
    return " · ".join(partes)[:80]


def _ofuscar_telefono(tel):
    """Devuelve 'XXX···YYYY' con los primeros 3 + últimos 4 dígitos del
    teléfono, ocultando los del medio. El dueño reconoce el suyo sin
    exponer el número completo al resto de visitantes.

    Normaliza E.164: si empieza con '57' y tiene 12+ dígitos, le quita el
    prefijo país antes de ofuscar.

    Devuelve None si no hay teléfono o es demasiado corto (≤6 dígitos)
    para evitar que el item parezca tener un tel válido cuando no.
    """
    if not tel:
        return None
    dig = "".join(c for c in str(tel) if c.isdigit())
    if dig.startswith("57") and len(dig) >= 12:
        dig = dig[2:]
    if len(dig) < 7:
        return None
    return f"{dig[:3]}···{dig[-4:]}"


def _mostrar_flow_inmuebles(conn, telefono, conjunto, meta, operacion):
    """Envía el mensaje con botón que abre el WhatsApp Flow multi-select."""
    inmuebles = _listar_inmuebles(conn, conjunto["id"], operacion,
                                  limite=_FLOW_MAX_ITEMS + 1)
    if not inmuebles:
        vacio = (T.LISTA_VACIA_ARRIENDO if operacion == "arriendo"
                 else T.LISTA_VACIA_VENTA).format(edificio=conjunto["nombre"])
        _enviar(telefono, _menus.solo_menu_boton(vacio))
        _set_estado(conn, telefono, "menu", meta=meta)
        return

    truncado = len(inmuebles) > _FLOW_MAX_ITEMS
    inmuebles = inmuebles[:_FLOW_MAX_ITEMS]

    # Nota: el CheckboxGroup de WhatsApp Flows SOLO acepta {id, title} por
    # item — rechaza cualquier otra propiedad (incluido subtitle). Por eso
    # concatenamos el subtítulo con separador " · " dentro del title.
    # Meta limita cada title a ~30 chars; truncamos si se pasa.
    items = []
    for inm in inmuebles:
        # Tipo abreviado para que entre el precio en el title (CheckboxGroup
        # trunca títulos largos; algunos clientes a 30, otros a 50).
        # Emojis + nombre completo para que el visitante vea de un vistazo
        # qué tipo de inmueble está mirando (los QRs mezclan tipos).
        _TIPO_EMOJI = {
            "apartamento": "🏢 Apto",
            "apto": "🏢 Apto",
            "casa": "🏡 Casa",
            "oficina": "🏬 Oficina",
            "parqueadero": "🚗 Parq.",
            "deposito": "📦 Depósito",
            "habitacion": "🛏️ Hab.",
            "local": "🏪 Local",
        }
        _TIPO_ABREV = {
            "apartamento": "Apto", "apto": "Apto",
            "casa": "Casa",
            "local": "Local",
            "oficina": "Oficina",
            "parqueadero": "Parq",
        }
        tipo_raw = (inm.get("tipo") or "inmueble").lower()
        tipo = _TIPO_EMOJI.get(tipo_raw,
                                _TIPO_ABREV.get(tipo_raw, tipo_raw.capitalize()))
        nro = inm.get("nro") or inm["id"]
        nro_corto = _nro_compacto(nro)
        sub = _subtitulo_inm_flow(inm, operacion)
        # Tipo PRIMERO (con emoji) para que se lea de un vistazo qué es;
        # después el nro corto (Torre·Apto) y el subtítulo (precio · m²).
        partes_title = [tipo]
        if nro_corto:
            partes_title.append(nro_corto)
        if sub:
            partes_title.append(sub)
        title_base = " · ".join(partes_title)
        # Teléfono ofuscado al final: solo si cabe en el límite de 50 chars.
        # Permite al dueño reconocer su publicación sin exponer teléfonos
        # completos al resto de visitantes.
        tel_ofuscado = _ofuscar_telefono(inm.get("propietario_telefono"))
        if tel_ofuscado:
            con_tel = f"{title_base} · {tel_ofuscado}"
            title_full = con_tel if len(con_tel) <= 50 else title_base
        else:
            title_full = title_base
        items.append({
            "id": str(inm["id"]),
            # Meta oficialmente limita item title del CheckboxGroup a 30
            # chars, pero algunos clientes aceptan hasta 50-80. Pasamos 50
            # para que el precio quepa; si Meta rechaza, baja a 30.
            "title": title_full[:50],
        })

    # Guardamos el contexto del Flow en meta para interpretar el nfm_reply
    # cuando vuelva (puede tardar segundos si el visitante lee despacio).
    meta_nuevo = dict(meta or {})
    meta_nuevo["flow_operacion"] = operacion
    meta_nuevo["flow_conjunto_id"] = conjunto["id"]
    # Limpiamos marcas de Publicar por si quedó stale.
    meta_nuevo.pop("flow_publicar_operacion", None)
    meta_nuevo.pop("flow_publicar_conjunto_id", None)
    meta_nuevo.pop("publicar_pending", None)
    nuevo_estado = "arriendo_flow" if operacion == "arriendo" else "venta_flow"
    _set_estado(conn, telefono, nuevo_estado, meta=meta_nuevo)

    operacion_label = "Arriendos" if operacion == "arriendo" else "Ventas"
    cuenta = f"{len(inmuebles)}+" if truncado else str(len(inmuebles))
    body_lines = [
        f"🏠 *{operacion_label} en {conjunto['nombre']}*",
        "",
        f"✨ Hay *{cuenta} inmuebles disponibles* esperándote.",
    ]
    if truncado:
        body_lines.append("")
        body_lines.append(
            f"_(mostrando los primeros {_FLOW_MAX_ITEMS} más recientes)_"
        )

    flow_token = f"inm:{conjunto['id']}:{operacion}:{telefono}:{int(time.time())}"
    try:
        _pwa.send_flow(
            to=telefono,
            flow_id=_petra_flow_inmuebles_id(),
            flow_token=flow_token,
            flow_cta="📋 Ver inmuebles",
            flow_action_payload={
                "screen": "WELCOME_SCREEN",
                "data": {
                    "edificio": conjunto["nombre"],
                    "operacion_label": operacion_label,
                    "items": items,
                },
            },
            body="\n".join(body_lines),
        )
    except Exception:
        log.exception("[visitante] send_flow fallo tel=%s conjunto=%s",
                      telefono, conjunto.get("codigo"))
        # Fallback: carrito normal, para no dejar al visitante colgado.
        _enviar(telefono, _menus.lista_inmuebles(conjunto["nombre"],
                                                 operacion, inmuebles))


# ---------------------------------------------------------------------------
# WhatsApp Flow — Publicar inmueble (formulario 1 pantalla)
# ---------------------------------------------------------------------------

def _mostrar_flow_publicar_inmueble(conn, telefono, conjunto, meta, operacion):
    """Envía el Flow nativo (1 pantalla con form) para publicar un inmueble.

    El visitante ya eligió operación (arriendo/venta) en el chat previo —
    acá sólo mandamos el formulario con dirección, tipo, precio,
    habitaciones y baños. Al confirmar en el Flow, el nfm_reply vuelve
    al webhook y lo procesa `_procesar_flow_publicar_submit`.

    Doc Meta: docs/WHATSAPP_FLOW_PUBLICAR_INMUEBLE.md
    """
    # Guardamos el contexto del Flow en meta — conjunto es imprescindible;
    # operación puede venir dentro del Flow si no la elegimos antes.
    meta_nuevo = dict(meta or {})
    if operacion:
        meta_nuevo["flow_publicar_operacion"] = operacion
    else:
        meta_nuevo.pop("flow_publicar_operacion", None)
    meta_nuevo["flow_publicar_conjunto_id"] = conjunto["id"]
    # Limpiamos marcas de Ver inmuebles por si quedó stale.
    meta_nuevo.pop("flow_operacion", None)
    meta_nuevo.pop("flow_conjunto_id", None)
    nuevo_estado = ("publicar_arriendo_flow" if operacion == "arriendo"
                    else "publicar_venta_flow" if operacion == "venta"
                    else "publicar_flow")
    _set_estado(conn, telefono, nuevo_estado, meta=meta_nuevo)

    if operacion:
        op_label = "arriendo" if operacion == "arriendo" else "venta"
        body = (
            f"📋 *Publicar inmueble en {conjunto['nombre']}*\n"
            f"Operación: *{op_label}*\n\n"
            "Tocá el botón para completar los datos."
        )
    else:
        body = (
            f"📋 *Publicar inmueble en {conjunto['nombre']}*\n\n"
            "Tocá el botón para completar los datos."
        )

    flow_token = (f"pub:{conjunto['id']}:{operacion}:{telefono}:"
                  f"{int(time.time())}")
    try:
        _pwa.send_flow(
            to=telefono,
            flow_id=_petra_flow_publicar_id(),
            flow_token=flow_token,
            flow_cta="Completar datos",  # 15 chars, dentro del límite 20.
            # Nota: Meta rechaza `data: {}` con "must be of type
            # dynamic_object". Como este Flow no necesita data inicial
            # (el form captura todo), omitimos la key `data` del payload.
            flow_action_payload={
                "screen": "WELCOME_SCREEN",
            },
            body=body,
        )
    except Exception:
        log.exception("[visitante] send_flow publicar fallo tel=%s conjunto=%s",
                      telefono, conjunto.get("codigo"))
        # Fallback: caer al chat-by-chat clásico — más lento pero no deja
        # al visitante colgado.
        meta_fb = dict(meta_nuevo)
        meta_fb.pop("flow_publicar_operacion", None)
        meta_fb.pop("flow_publicar_conjunto_id", None)
        _set_estado(conn, telefono, "publicar_tipo", meta=meta_fb)
        _enviar(telefono, _menus.lista_tipos_publicar())


_TIPOS_PUBLICAR_VALIDOS = {
    "apartamento", "casa", "oficina", "parqueadero", "deposito", "habitacion",
}


def _normalizar_tipo_publicar(raw):
    """Acepta el ID del dropdown del Flow y devuelve un tipo válido para
    inmuebles_visitante.tipo. Fallback: 'apartamento'."""
    if not raw:
        return "apartamento"
    t = str(raw).strip().lower()
    # Quita acentos simples.
    t = (t.replace("á", "a").replace("é", "e").replace("í", "i")
          .replace("ó", "o").replace("ú", "u"))
    return t if t in _TIPOS_PUBLICAR_VALIDOS else "apartamento"


def _normalizar_entero_dropdown(raw, default=0):
    """Dropdown de hab/baños manda IDs como "0".."5". Fallback: default."""
    if raw is None:
        return default
    try:
        return int(str(raw).strip())
    except (ValueError, TypeError):
        return default


def _normalizar_precio_pesos(raw):
    """Precio del Flow (input number) → BIGINT pesos. Acepta números con
    o sin separadores de miles, con o sin decimales. Devuelve None si no
    se puede parsear."""
    if raw is None:
        return None
    s = str(raw).strip()
    # Deja solo dígitos — descarta separadores de miles, símbolos de peso, etc.
    digitos = re.sub(r"\D", "", s)
    if not digitos:
        return None
    try:
        v = int(digitos)
    except ValueError:
        return None
    # Si parece venir en millones (ej. el visitante tipeó "650" para 650M),
    # convertimos. Umbral: valores menores a 1 millón se interpretan como
    # millones si tienen menos de 7 dígitos y mayores a 50 (arbitrario pero
    # funciona: 2.5M arriendo = 2500000 queda igual; 650M venta tipeado
    # como "650" pasa a 650_000_000).
    #
    # Nota: en el Flow pedimos "precio en pesos" explícitamente, así que
    # el visitante típicamente va a tipear el valor completo. Esta
    # heurística es solo para no romper si tipea en millones.
    if v > 0 and v < 10_000:
        v = v * 1_000_000
    return v


def _normalizar_precio_millones(raw):
    """Precio del Flow (input number) expresado en MILLONES → BIGINT pesos.
    Ejemplo: visitante tipea "2.5" para 2.500.000, o "650" para
    650.000.000. Devuelve None si no se puede parsear.

    Heurística anti-tipeo: si el visitante tipea un número tan grande
    que al multiplicarlo por millones daría un valor absurdo (>50B COP),
    asumimos que ya tipeó pesos y NO multiplicamos. Casos:
      1.5        → 1.500.000   (millones correcto)
      650        → 650.000.000 (millones correcto)
      1500000    → 1.500.000   (ya era pesos; literal)
      150000     → 150.000.000 (ambiguo pero más cerca)
    """
    if raw is None:
        return None
    s = str(raw).strip().replace(",", ".")
    # Deja dígitos y un posible punto decimal.
    s = re.sub(r"[^\d.]", "", s)
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if v <= 0:
        return None
    # Si el número ya parece pesos (>= 1 millón), devolvemos literal.
    # Un arriendo o venta real no se expresa en millones con un valor >=1M.
    if v >= 1_000_000:
        return int(round(v))
    return int(round(v * 1_000_000))


def _procesar_flow_publicar_submit(conn, telefono, meta, flow_response):
    """Submit del Flow de publicar inmueble. Inserta en inmuebles_visitante
    con `gestionado_por_petra=TRUE`, `fuente='petra'`, `activo=TRUE`,
    `propietario_telefono=<el que publicó>`.
    """
    # Operación: primero vemos el response del Flow (si tiene el campo
    # porque el nuevo JSON incluye el Dropdown operación), sino caemos
    # al meta (chat previo). Default arriendo si todo falla.
    _resp_pre = flow_response if isinstance(flow_response, dict) else {}
    if "operacion" not in _resp_pre and isinstance(_resp_pre.get("response"), dict):
        _resp_pre = _resp_pre["response"]
    op_del_flow = (_resp_pre.get("operacion") or "").strip().lower()
    operacion = (op_del_flow
                 or (meta or {}).get("flow_publicar_operacion")
                 or "arriendo")
    if operacion not in ("arriendo", "venta"):
        operacion = "arriendo"
    conjunto_id = (meta or {}).get("flow_publicar_conjunto_id")

    if not conjunto_id:
        log.warning("[visitante] flow publicar: sin conjunto en meta tel=%s "
                    "flow_response=%s", telefono, flow_response)
        _enviar(telefono, _menus.texto(
            "Se me perdió el contexto del edificio. "
            "Escribí *like* o escaneá el QR de nuevo para empezar. 💜"
        ))
        return

    conjunto = _conjunto_por_id(conn, conjunto_id)
    if not conjunto:
        log.warning("[visitante] flow publicar: conjunto %s no encontrado "
                    "tel=%s", conjunto_id, telefono)
        _enviar(telefono, _menus.texto(
            "No encontré el edificio. "
            "Escribí *like* o escaneá el QR de nuevo. 💜"
        ))
        return

    # El nfm_reply trae `response` o directamente dict con las keys del form.
    resp = flow_response if isinstance(flow_response, dict) else {}
    # El payload puede venir anidado bajo "response" (según el handler).
    if "direccion" not in resp and isinstance(resp.get("response"), dict):
        resp = resp["response"]

    tipo = _normalizar_tipo_publicar(resp.get("tipo"))
    # Precio viene en MILLONES desde el Flow (campo "precio_millones").
    # Legacy: si llega "precio" en pesos tal cual, lo aceptamos también.
    precio_m = resp.get("precio_millones")
    if precio_m is not None and str(precio_m).strip():
        precio = _normalizar_precio_millones(precio_m)
    else:
        precio = _normalizar_precio_pesos(resp.get("precio"))
    habitaciones = _normalizar_entero_dropdown(resp.get("habitaciones"), 0)
    banos = _normalizar_entero_dropdown(resp.get("banos"), 1)
    m2 = _normalizar_entero_dropdown(resp.get("m2"), 0) or None
    # Administración: aplica típicamente a arriendo pero algunos propietarios
    # también la informan en venta — parseamos siempre, el panel decide qué
    # hacer con ella.
    av = _normalizar_precio_pesos(resp.get("admin_valor"))
    admin_valor = av if av and av > 0 else None
    admin_incluida = None
    ai_raw = (resp.get("admin_incluida") or "").strip().lower()
    if ai_raw in ("si", "sí", "incluida", "true", "1"):
        admin_incluida = True
    elif ai_raw in ("no", "aparte", "false", "0"):
        admin_incluida = False
    # "Dirección" ahora se compone de torre + apto. Si no viene nada,
    # placeholder visible en el panel para que la agente lo complete al
    # ir a fotos.
    torre = (resp.get("torre") or "").strip()
    apto_num = (resp.get("apto") or resp.get("apto_num") or "").strip()
    direccion = (resp.get("direccion") or "").strip()
    if torre or apto_num:
        partes_dir = []
        if torre:
            partes_dir.append(f"Torre/Bloque {torre}")
        if apto_num:
            partes_dir.append(f"Apto {apto_num}")
        nro_db = " · ".join(partes_dir)[:200]
    elif direccion:
        nro_db = direccion[:200]
    else:
        nro_db = "(sin especificar)"

    # NO insertamos todavía: guardamos pendiente en meta y mostramos preview
    # con botones Confirmar / Corregir / Cancelar.
    meta_prev = dict(meta or {})
    meta_prev["publicar_pending"] = {
        "conjunto_id": conjunto["id"],
        "tipo": tipo,
        "nro": nro_db,
        "operacion": operacion,
        "habitaciones": habitaciones,
        "banos": banos,
        "m2": m2,
        "precio": precio,
        "admin_valor": admin_valor,
        "admin_incluida": admin_incluida,
    }
    # Limpiamos marcas del Flow (ya no estamos esperando el nfm_reply).
    meta_prev.pop("flow_publicar_operacion", None)
    meta_prev.pop("flow_publicar_conjunto_id", None)
    _set_estado(conn, telefono, "publicar_confirmar", meta=meta_prev)
    _enviar(telefono, _preview_publicar(meta_prev["publicar_pending"]))


def _preview_publicar(p):
    """Mensaje de preview con botones Confirmar / Corregir / Cancelar."""
    precio_txt = _fmt_precio({"precio": p["precio"]}, p["operacion"]) if p.get("precio") else ""
    op_txt = "arriendo" if p["operacion"] == "arriendo" else "venta"
    resumen = "📝 *Revisá los datos antes de publicar:*\n\n"
    resumen += f"*Tipo:* {p['tipo'].capitalize()}\n"
    resumen += f"*Operación:* {op_txt}\n"
    if p.get("nro") and p["nro"] != "(sin especificar)":
        resumen += f"*Ubicación:* {p['nro']}\n"
    if precio_txt:
        resumen += f"*Precio:* {precio_txt}\n"
    if p.get("m2"):
        resumen += f"*Área:* {p['m2']} m²\n"
    if p.get("admin_valor") or p.get("admin_incluida") is not None:
        incl_txt = ("incluida en el canon" if p.get("admin_incluida")
                    else "aparte del canon" if p.get("admin_incluida") is False
                    else "")
        av = p.get("admin_valor")
        if av and incl_txt:
            resumen += f"*Administración:* ${av:,} ({incl_txt})\n"
        elif av:
            resumen += f"*Administración:* ${av:,}\n"
        elif incl_txt:
            resumen += f"*Administración:* {incl_txt}\n"
    resumen += "\n¿Todo correcto?"
    return {
        "type": "buttons",
        "text": resumen,
        "buttons": [
            {"id": "VIS_PUB_CONFIRMAR", "title": "✅ Confirmar"},
            {"id": "VIS_PUB_CORREGIR", "title": "✏️ Corregir"},
            {"id": "VIS_PUB_CANCELAR", "title": "❌ Cancelar"},
        ],
    }


def _publicar_insertar_pendiente(conn, telefono, conjunto, meta):
    """Inserta en DB el inmueble guardado en meta.publicar_pending."""
    p = (meta or {}).get("publicar_pending") or {}
    if not p:
        _ir_a_menu(conn, telefono, conjunto, meta)
        return

    inm_id = None
    try:
        row = conn.execute(
            "INSERT INTO inmuebles_visitante "
            "(conjunto_id, tipo, nro, operacion, habitaciones, banos, m2, "
            " precio, admin_valor, admin_incluida, "
            " propietario_telefono, fuente, activo, gestionado_por_petra) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "        'petra', TRUE, FALSE) "
            "RETURNING id",
            (p["conjunto_id"], p["tipo"], p["nro"], p["operacion"],
             p.get("habitaciones"), p.get("banos"), p.get("m2"), p.get("precio"),
             p.get("admin_valor"), p.get("admin_incluida"), telefono),
        ).fetchone()
        if row:
            inm_id = row[0]
    except Exception:
        log.exception(
            "[visitante] flow publicar: insert fallo tel=%s conjunto=%s",
            telefono, conjunto.get("codigo") if conjunto else None,
        )
        _enviar(telefono, _menus.texto(
            "Tuve un problema guardando tu inmueble. "
            "Volvé a intentar en unos minutos. 🙏"
        ))
        meta_err = dict(meta or {})
        meta_err.pop("publicar_pending", None)
        _set_estado(conn, telefono, "menu", meta=meta_err)
        return

    log.info("[visitante] FLOW_PUBLICAR_INSERT tel=%s conjunto=%s op=%s "
             "tipo=%s precio=%s m2=%s inm_id=%s",
             telefono, (conjunto or {}).get("codigo"), p["operacion"],
             p["tipo"], p.get("precio"), p.get("m2"), inm_id)

    _enviar(telefono, {
        "type": "buttons",
        "text": ("✅ *¡Listo! Tu inmueble ya está publicado.* 💜\n\n"
                 "Pronto empezarás a recibir contactos de interesados."),
        "buttons": [
            {"id": "VIS_MENU", "title": "🏠 Menú"},
        ],
    })

    meta_fin = dict(meta or {})
    meta_fin.pop("publicar_pending", None)
    meta_fin.pop("flow_publicar_operacion", None)
    meta_fin.pop("flow_publicar_conjunto_id", None)
    meta_fin.pop("visitante_pub", None)
    _set_estado(conn, telefono, "menu", meta=meta_fin)


def _flow_response_extraer_ids(flow_response):
    """Normaliza las keys que el Flow puede devolver a una lista de ints.
    Soporta `selected_ids`, `selected_items`, `ids`, `items`. Si viene
    como lista de dicts (p.ej. [{id: "12", ...}]) extrae el id."""
    if not isinstance(flow_response, dict):
        return []
    seleccion = None
    for k in ("selected_ids", "selected_items", "ids", "items"):
        v = flow_response.get(k)
        if isinstance(v, list):
            seleccion = v
            break
    if not seleccion:
        return []
    ids = []
    for s in seleccion:
        if isinstance(s, dict):
            s = s.get("id")
        if s is None:
            continue
        try:
            ids.append(int(s))
        except (TypeError, ValueError):
            continue
    # Preserva orden y elimina duplicados.
    vistos = set()
    out = []
    for i in ids:
        if i not in vistos:
            vistos.add(i)
            out.append(i)
    return out


def _procesar_flow_submit(conn, telefono, meta, flow_response):
    """Submit del WhatsApp Flow multi-select de inmuebles.

    Persiste la selección en petra_interesados_qr + visitante_contactos
    y manda UN mensaje por inmueble seleccionado con el link wa.me del
    propietario pre-cargado. Según el mockup del user, NO envía resumen
    intermedio entre el Flow y los N mensajes individuales.
    """
    operacion = (meta or {}).get("flow_operacion") or "arriendo"
    conjunto_id = (meta or {}).get("flow_conjunto_id")

    seleccion_ids = _flow_response_extraer_ids(flow_response)
    if not seleccion_ids:
        _enviar(telefono, _menus.texto(
            "No seleccionaste ningún inmueble. "
            "Escribí *menú* para volver al inicio. 💜"
        ))
        return

    conjunto = _conjunto_por_id(conn, conjunto_id) if conjunto_id else None
    if not conjunto:
        log.warning("[visitante] flow submit sin conjunto en meta tel=%s "
                    "flow_response=%s", telefono, flow_response)
        _enviar(telefono, _menus.texto(
            "Se me perdió el contexto del edificio. "
            "Escribí *like* o escaneá el QR de nuevo para empezar. 💜"
        ))
        return

    # Carga completa de los items seleccionados (con propietario_telefono).
    rows = []
    try:
        rows = conn.execute(
            "SELECT id, nro, tipo, habitaciones, banos, m2, precio, "
            "       propietario_telefono "
            "FROM inmuebles_visitante "
            "WHERE conjunto_id=%s AND id = ANY(%s) AND activo=TRUE",
            (conjunto["id"], list(seleccion_ids)),
        ).fetchall()
    except Exception:
        log.exception("[visitante] flow submit: query items fallo tel=%s",
                      telefono)
    items_map = {
        r[0]: {
            "id": r[0], "nro": r[1], "tipo": r[2],
            "hab": r[3], "banos": r[4], "m2": r[5], "precio": r[6],
            "propietario_telefono": r[7],
        }
        for r in rows
    }
    # Respeta el orden en que el visitante los eligió en la pantalla.
    items = [items_map[i] for i in seleccion_ids if i in items_map]
    if not items:
        _enviar(telefono, _menus.texto(
            "Los inmuebles que elegiste ya no están disponibles. "
            "Escribí *menú* para ver lo nuevo. 💜"
        ))
        return

    # Nombre + username del interesado (para petra_interesados_qr).
    nombre_in = None
    username_in = None
    try:
        r = conn.execute(
            "SELECT nombre, username FROM petra_contactos WHERE telefono=%s",
            (telefono,),
        ).fetchone()
        if r:
            nombre_in = r[0]
            username_in = r[1]
    except Exception:
        log.exception("[visitante] flow submit: nombre fallo tel=%s", telefono)

    # 1) petra_interesados_qr: una fila con todos los inmueble_ids.
    try:
        conn.execute(
            "INSERT INTO qr.petra_interesados_qr "
            "(interesado_telefono, interesado_nombre, interesado_username, "
            " conjunto_id, inmueble_ids) "
            "VALUES (%s, %s, %s, %s, %s)",
            (telefono, nombre_in, username_in,
             conjunto["id"], [int(i["id"]) for i in items]),
        )
    except Exception:
        log.exception("[visitante] flow submit: insert interesados_qr fallo tel=%s",
                      telefono)

    # 2) visitante_contactos: una fila por inmueble (compat con lo existente).
    for inm in items:
        try:
            conn.execute(
                "INSERT INTO qr.visitante_contactos "
                "(telefono, contacto_nombre, conjunto_id, inmueble_id) "
                "VALUES (%s, %s, %s, %s)",
                (telefono, nombre_in, conjunto["id"], int(inm["id"])),
            )
        except Exception:
            log.exception(
                "[visitante] flow submit: insert visitante_contactos fallo "
                "tel=%s inm=%s", telefono, inm.get("id"),
            )

    log.info("[visitante] FLOW_SUBMIT tel=%s conjunto=%s op=%s ids=%s",
             telefono, conjunto["codigo"], operacion, seleccion_ids)

    # 3) UN mensaje por inmueble — directo, sin resumen previo (según mockup).
    # Emoji + nombre por tipo para que la tarjeta se lea de un vistazo.
    _TIPO_EMOJI_TARJETA = {
        "apartamento": "🏢 Apartamento",
        "apto": "🏢 Apartamento",
        "casa": "🏡 Casa",
        "oficina": "🏬 Oficina",
        "parqueadero": "🚗 Parqueadero",
        "deposito": "📦 Depósito",
        "habitacion": "🛏️ Habitación",
        "local": "🏪 Local",
    }
    for inm in items:
        tipo_raw = (inm.get("tipo") or "inmueble").lower()
        tipo = _TIPO_EMOJI_TARJETA.get(tipo_raw, f"🏢 {tipo_raw.capitalize()}")
        nro = inm.get("nro") or inm["id"]
        precio = _fmt_precio(inm, operacion)
        m2 = inm.get("m2")
        meta_bits = []
        # Si el nro es placeholder ("(sin especificar)") lo omitimos:
        # no aporta info al visitante y se ve feo.
        nro_str = str(nro).strip()
        if nro_str and nro_str != "(sin especificar)":
            meta_bits.append(f"#{nro_str}")
        if m2:
            meta_bits.append(f"{m2}m²")
        if precio:
            meta_bits.append(precio)
        cabecera = f"*{tipo}*\n" + " · ".join(meta_bits)
        prop_tel = (inm.get("propietario_telefono") or "").strip()
        prop_clean = re.sub(r"\D", "", prop_tel)
        if prop_clean:
            # Saludo que menciona tipo + conjunto + origen (QR Petra) para
            # que el anunciante sepa de dónde viene el lead y recuerde
            # que autorizó la publicación. Reduce fricción de "¿quién eres?".
            tipo_saludo = (inm.get("tipo") or "inmueble").lower()
            saludo = (
                f"Hola, me interesa tu {tipo_saludo} en "
                f"{conjunto['nombre']}. Vi tu publicación en el QR de Petra."
            )
            url = f"https://wa.me/{prop_clean}?text={quote(saludo)}"
            # Mensaje interactivo con un solo botón CTA que abre wa.me del
            # anunciante directo. Mucho más limpio que mandar el URL
            # pelado en el texto. "Escribir al anunciante" cabe en 20 chars
            # (límite Meta para display_text).
            try:
                _pwa.send_cta_url(
                    to=telefono,
                    body=cabecera,
                    display_text="Enviar WhatsApp",
                    url=url,
                )
            except Exception:
                log.exception("[visitante] flow: send_cta_url fallo "
                              "tel=%s inm=%s", telefono, inm.get("id"))
                # Fallback: texto plano con el URL si el CTA fallara.
                _enviar(telefono, _menus.texto(
                    f"{cabecera}\n👉 Hablar sobre este inmueble: {url}"
                ))
        else:
            _enviar(telefono, _menus.texto(
                f"{cabecera}\n_(sin contacto de propietario registrado — "
                f"el equipo Petra te contactará)_"
            ))

    # 4) Mensaje final con botón Menú para que pueda volver fácil.
    _enviar(telefono, {
        "type": "buttons",
        "text": "¿Querés hacer algo más? 💜",
        "buttons": [
            {"id": "VIS_MENU", "title": "🏠 Menú"},
        ],
    })

    # 5) Cerramos el estado del Flow — próximo mensaje va al menú del edificio.
    meta_fin = dict(meta or {})
    meta_fin.pop("flow_operacion", None)
    meta_fin.pop("flow_conjunto_id", None)
    _set_estado(conn, telefono, "menu", meta=meta_fin)


def _agregar_carrito(conn, telefono, conjunto, meta, operacion, iid):
    """Agrega un inmueble al carrito del visitante y muestra confirmación."""
    inm = _get_inmueble(conn, iid, conjunto["id"])
    if not inm:
        _mostrar_carrito(conn, telefono, conjunto, meta, operacion)
        return
    ids = _carrito_ids(meta, operacion)
    if iid not in ids:
        ids.append(iid)
    _carrito_set(meta, operacion, ids)
    _guardar_meta(conn, telefono, meta)
    estado_nuevo = "arriendo_carrito" if operacion == "arriendo" else "venta_carrito"
    _set_estado(conn, telefono, estado_nuevo, meta=meta)
    disponibles = _listar_inmuebles(conn, conjunto["id"], operacion,
                                    excluir_ids=ids)
    _enviar(telefono, _menus.carrito_item_agregado(
        operacion, inm, len(ids), bool(disponibles),
    ))


def _mostrar_carrito(conn, telefono, conjunto, meta, operacion):
    ids = _carrito_ids(meta, operacion)
    if not ids:
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    items_map = _get_inmuebles_batch(conn, conjunto["id"], ids)
    items = [items_map[i] for i in ids if i in items_map]
    # Si todos los items quedaron huerfanos (desactivados), vaciamos
    # carrito y volvemos al menú — mejor que mostrar un carrito vacío
    # con botón Contactar(0).
    if not items:
        _carrito_vacio(meta, operacion)
        _guardar_meta(conn, telefono, meta)
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    disponibles = _listar_inmuebles(conn, conjunto["id"], operacion,
                                    excluir_ids=ids)
    estado_nuevo = "arriendo_carrito" if operacion == "arriendo" else "venta_carrito"
    _set_estado(conn, telefono, estado_nuevo, meta=meta)
    _enviar(telefono, _menus.carrito_estado(operacion, items,
                                            bool(disponibles)))


def _pedir_contactos_carrito(conn, telefono, conjunto, meta, operacion):
    """Procesa el carrito completo: guarda la solicitud en petra_interesados_qr
    + visitante_contactos (una fila por inmueble) y responde al visitante con
    el link del contacto Watt.1 (igual que _marcar_contactar hoy)."""
    ids = _carrito_ids(meta, operacion)
    if not ids:
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    items_map = _get_inmuebles_batch(conn, conjunto["id"], ids)
    items = [items_map[i] for i in ids if i in items_map]
    if not items:
        _carrito_vacio(meta, operacion)
        _guardar_meta(conn, telefono, meta)
        _ir_a_menu(conn, telefono, conjunto, meta)
        return

    nombre_in = None
    username_in = None
    try:
        r = conn.execute(
            "SELECT nombre, username FROM petra_contactos WHERE telefono=%s",
            (telefono,),
        ).fetchone()
        if r:
            nombre_in = r[0]
            username_in = r[1]
    except Exception:
        log.exception("[visitante] carrito: lectura nombre fallo tel=%s",
                      telefono)

    # 1) petra_interesados_qr: una sola fila con todos los inmueble_ids.
    try:
        conn.execute(
            "INSERT INTO qr.petra_interesados_qr "
            "(interesado_telefono, interesado_nombre, interesado_username, "
            " conjunto_id, inmueble_ids) "
            "VALUES (%s, %s, %s, %s, %s)",
            (telefono, nombre_in, username_in,
             conjunto["id"], [int(i["id"]) for i in items]),
        )
    except Exception:
        log.exception("[visitante] carrito: insert interesados_qr fallo tel=%s",
                      telefono)

    # 2) visitante_contactos: una fila por inmueble (compat con lo existente).
    for inm in items:
        try:
            conn.execute(
                "INSERT INTO qr.visitante_contactos "
                "(telefono, contacto_nombre, conjunto_id, inmueble_id) "
                "VALUES (%s, %s, %s, %s)",
                (telefono, nombre_in, conjunto["id"], int(inm["id"])),
            )
        except Exception:
            log.exception(
                "[visitante] carrito: insert visitante_contactos fallo tel=%s inm=%s",
                telefono, inm.get("id"),
            )
    log.info("[visitante] CARRITO_SUBMIT tel=%s conjunto=%s op=%s ids=%s",
             telefono, conjunto["codigo"], operacion, ids)

    # 3) Confirmación al visitante.
    emoji_op = "🏠" if operacion == "arriendo" else "💰"
    tipos_resumen = ", ".join(
        f"{emoji_op} {(x.get('tipo') or 'Inmueble').capitalize()} #{x.get('nro') or x['id']}"
        for x in items
    )
    _enviar(telefono, _menus.texto(
        f"¡Listo! Guardamos tu solicitud por *{len(items)} inmueble"
        f"{'s' if len(items) != 1 else ''}*:\n{tipos_resumen}"
    ))

    # 4) Link único del contacto Watt.1 — como hoy; el equipo Petra se
    # encarga del handoff con el/los propietario(s). Si no hay link
    # activo, silencio (mejor que un link roto).
    try:
        row = conn.execute(
            "SELECT url FROM petra_contenidos "
            "WHERE titulo=%s AND activo=TRUE "
            "ORDER BY id DESC LIMIT 1",
            ("Watt.1",),
        ).fetchone()
        if row and row[0]:
            _enviar(telefono, _menus.texto(
                "Para avanzar con los propietarios, escribinos acá 👇\n\n"
                + row[0]
            ))
    except Exception:
        log.exception("[visitante] carrito: buscar Watt.1 fallo tel=%s",
                      telefono)

    _carrito_vacio(meta, operacion)
    _guardar_meta(conn, telefono, meta)
    _set_estado(conn, telefono, "menu", meta=meta)
    _enviar(telefono, _menus.menu_principal(conjunto["nombre"]))


def _mostrar_detalle(conn, telefono, conjunto, meta, operacion, inmueble_id):
    try:
        iid = int(inmueble_id)
    except (TypeError, ValueError):
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    inm = _get_inmueble(conn, iid, conjunto["id"])
    if not inm:
        _enviar(telefono, _menus.texto(T.FALLBACK))
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    nuevo = f"{'arriendo' if operacion == 'arriendo' else 'venta'}_detalle:{iid}"
    _set_estado(conn, telefono, nuevo, meta=meta)
    _enviar(telefono, _menus.detalle_inmueble(conjunto["nombre"], operacion, inm))


def _mostrar_confirmar_contactar(conn, telefono, conjunto, meta, operacion,
                                 inmueble_id):
    try:
        iid = int(inmueble_id)
    except (TypeError, ValueError):
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    inm = _get_inmueble(conn, iid, conjunto["id"])
    if not inm:
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    nuevo = f"{'arriendo' if operacion == 'arriendo' else 'venta'}_contactar:{iid}"
    _set_estado(conn, telefono, nuevo, meta=meta)
    _enviar(telefono, _menus.confirmar_contactar(inm["nro"], iid, operacion))


def _marcar_contactar(conn, telefono, conjunto, meta, operacion, inmueble_id):
    try:
        iid = int(inmueble_id)
    except (TypeError, ValueError):
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    inm = _get_inmueble(conn, iid, conjunto["id"])
    if not inm:
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    log.info(
        "[visitante] CONTACT_REQ tel=%s inmueble=%s conjunto=%s op=%s",
        telefono, iid, conjunto["codigo"], operacion,
    )
    # Best-effort: persistir la solicitud para el panel. Si falla, no romper
    # el flujo — el log de CONTACT_REQ sigue siendo la fuente de verdad.
    try:
        nombre = None
        try:
            r = conn.execute(
                "SELECT nombre FROM petra_contactos WHERE telefono=%s", (telefono,)
            ).fetchone()
            if r:
                nombre = r[0]
        except Exception:
            nombre = None
        conn.execute(
            "INSERT INTO qr.visitante_contactos "
            "(telefono, contacto_nombre, conjunto_id, inmueble_id) "
            "VALUES (%s, %s, %s, %s)",
            (telefono, nombre, conjunto["id"], iid),
        )
    except Exception:
        log.exception(
            "[visitante] fallo guardando visitante_contactos tel=%s inm=%s",
            telefono, iid,
        )
    _enviar(telefono, _menus.texto(T.CONTACTAR_OK.format(nro=inm["nro"])))
    # Link editable desde el panel (petra_contenidos.titulo='Watt.1'). Si no
    # existe o está inactivo, no mandamos nada extra — mejor silencio que un
    # link roto. El panel es la fuente de verdad del link.
    try:
        row = conn.execute(
            "SELECT url FROM petra_contenidos "
            "WHERE titulo=%s AND activo=TRUE "
            "ORDER BY id DESC LIMIT 1",
            ("Watt.1",),
        ).fetchone()
        if row and row[0]:
            _enviar(
                telefono,
                _menus.texto(
                    "Aquí te paso el link de WhatsApp para que te "
                    "comuniques con él 👇\n\n" + row[0]
                ),
            )
    except Exception:
        log.exception(
            "[visitante] fallo buscando Watt.1 tel=%s inm=%s", telefono, iid
        )
    _set_estado(conn, telefono, "menu", meta=meta)
    _enviar(telefono, _menus.menu_principal(conjunto["nombre"]))


# -------- Publicar sub-flow -------------------------------------------------

def _publicar_inicio(conn, telefono, conjunto, meta):
    meta = dict(meta or {})
    meta["visitante_pub"] = {}
    # Si el Flow Publicar está habilitado, saltamos la pregunta de
    # arriendo/venta en chat — la operación se elige DENTRO del Flow como
    # un Dropdown. Más limpio: un solo formulario con todo.
    if _petra_flow_publicar_id():
        _mostrar_flow_publicar_inmueble(conn, telefono, conjunto, meta,
                                         operacion=None)
        return
    # Fallback chat-by-chat (sin Flow): sí seguimos preguntando operación.
    _set_estado(conn, telefono, "publicar_operacion", meta=meta)
    _enviar(telefono, _menus.pub_operacion(conjunto["nombre"]))


def _publicar_set_operacion(conn, telefono, conjunto, meta, operacion):
    meta = dict(meta or {})
    pub = dict(meta.get("visitante_pub") or {})
    pub["operacion"] = operacion
    meta["visitante_pub"] = pub

    # Si el env PETRA_FLOW_PUBLICAR_ID está seteado, saltamos el chat-by-chat
    # (publicar_tipo → publicar_identificador → publicar_area → publicar_precio
    # → publicar_autorizacion) y mandamos el Flow nativo con un formulario de
    # 1 pantalla. El sub-flow chat sigue como fallback cuando la env está
    # vacía — no se eliminó.
    if _petra_flow_publicar_id():
        _mostrar_flow_publicar_inmueble(conn, telefono, conjunto, meta,
                                         operacion)
        return

    _set_estado(conn, telefono, "publicar_tipo", meta=meta)
    _enviar(telefono, _menus.lista_tipos_publicar())


def _parse_num(texto):
    """Extrae el primer entero positivo del texto, o None."""
    if not texto:
        return None
    m = _RE_NUM.search(texto)
    if not m:
        return None
    try:
        return int(m.group(0))
    except Exception:
        return None


def _publicar_recibir_tipo(conn, telefono, conjunto, meta, list_id):
    key = (list_id or "").split(":", 1)[1] if ":" in (list_id or "") else ""
    key = key.strip().lower()
    if key not in T.TIPOS_VALIDOS:
        _enviar(telefono, _menus.texto(T.PUB_ERR_TIPO))
        _enviar(telefono, _menus.lista_tipos_publicar())
        return
    pub = dict((meta or {}).get("visitante_pub") or {})
    pub["tipo"] = key
    new_meta = dict(meta or {})
    new_meta["visitante_pub"] = pub
    _set_estado(conn, telefono, "publicar_identificador", meta=new_meta)
    _enviar(telefono, _menus.texto(
        T.PUB_PEDIR_ID.format(tipo=T.tipo_label(key))
    ))


def _publicar_recibir_identificador(conn, telefono, conjunto, meta, texto):
    nro = (texto or "").strip()
    if not nro:
        _enviar(telefono, _menus.texto(T.PUB_ERR_ID))
        return
    # Cap defensivo — también lo valida WhatsApp con los límites de texto.
    if len(nro) > 60:
        nro = nro[:60].strip()
    if not nro:
        _enviar(telefono, _menus.texto(T.PUB_ERR_ID))
        return
    pub = dict((meta or {}).get("visitante_pub") or {})
    pub["nro"] = nro
    new_meta = dict(meta or {})
    new_meta["visitante_pub"] = pub
    _set_estado(conn, telefono, "publicar_area", meta=new_meta)
    _enviar(telefono, _menus.texto(T.PUB_PEDIR_AREA.format(nro=nro)))


def _publicar_recibir_area(conn, telefono, conjunto, meta, texto):
    n = _parse_num(texto)
    if n is None or n < 1 or n > 10000:
        _enviar(telefono, _menus.texto(T.PUB_ERR_AREA))
        return
    pub = dict((meta or {}).get("visitante_pub") or {})
    pub["m2"] = n
    new_meta = dict(meta or {})
    new_meta["visitante_pub"] = pub
    _set_estado(conn, telefono, "publicar_precio", meta=new_meta)
    tpl = T.PUB_PRECIO_ARRIENDO if pub.get("operacion") == "arriendo" else T.PUB_PRECIO_VENTA
    _enviar(telefono, _menus.texto(tpl.format(m2=n)))


def _publicar_recibir_precio(conn, telefono, conjunto, meta, texto):
    # El precio puede traer puntos/espacios/comas — los quitamos antes
    # de parsear.
    limpio = re.sub(r"[^\d]", "", texto or "")
    if not limpio:
        _enviar(telefono, _menus.texto(T.PUB_ERR_PRECIO))
        return
    try:
        n = int(limpio)
    except Exception:
        _enviar(telefono, _menus.texto(T.PUB_ERR_PRECIO))
        return
    if n <= 0:
        _enviar(telefono, _menus.texto(T.PUB_ERR_PRECIO))
        return
    pub = dict((meta or {}).get("visitante_pub") or {})
    pub["precio"] = n
    new_meta = dict(meta or {})
    new_meta["visitante_pub"] = pub
    _set_estado(conn, telefono, "publicar_autorizacion", meta=new_meta)
    _publicar_mostrar_resumen(conn, telefono, conjunto, new_meta)


def _publicar_mostrar_resumen(conn, telefono, conjunto, meta):
    pub = (meta or {}).get("visitante_pub") or {}
    _enviar(telefono, _menus.pub_resumen(
        edificio=conjunto["nombre"],
        operacion=pub.get("operacion") or "arriendo",
        tipo=pub.get("tipo") or "apto",
        nro=pub.get("nro") or "-",
        m2=pub.get("m2"),
        precio=pub.get("precio"),
    ))


def _publicar_confirmar(conn, telefono, conjunto, meta):
    pub = (meta or {}).get("visitante_pub") or {}
    op = pub.get("operacion") or "arriendo"
    tipo = pub.get("tipo") or "apto"
    nro = pub.get("nro") or ""
    m2 = pub.get("m2")
    precio = pub.get("precio")
    if not nro:
        # Defensa: no deberíamos llegar acá sin identificador, pero si pasó,
        # mandamos al usuario al inicio del flujo.
        _enviar(telefono, _menus.texto(T.FALLBACK))
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    try:
        iid = _crear_inmueble(
            conn, conjunto["id"], op, tipo,
            hab=None, banos=None, m2=m2, precio=precio,
            propietario_telefono=telefono, nro=nro,
        )
        log.info(
            "[visitante] PUBLICADO tel=%s inmueble=%s conjunto=%s op=%s tipo=%s nro=%s",
            telefono, iid, conjunto["codigo"], op, tipo, nro,
        )
    except Exception:
        log.exception("[visitante] insert inmueble fallo tel=%s", telefono)
        _enviar(telefono, _menus.texto(T.FALLBACK))
        _ir_a_menu(conn, telefono, conjunto, meta)
        return
    _enviar(telefono, _menus.texto(T.PUB_PUBLICADO.format(
        titulo=T.row_title(tipo, nro),
        edificio=conjunto["nombre"],
        m2=m2 if m2 is not None else "-",
        precio_fmt=T.formatear_precio(precio),
        operacion="Arriendo" if op == "arriendo" else "Venta",
    )))
    new_meta = dict(meta or {})
    new_meta.pop("visitante_pub", None)
    _set_estado(conn, telefono, "menu", meta=new_meta)
    _enviar(telefono, _menus.menu_principal(conjunto["nombre"]))


# ---------------------------------------------------------------------------
# HOME flow (sin QR / sin conjunto)
# ---------------------------------------------------------------------------

def _dispatch_home(conn, telefono, texto, button_id, list_id,
                   meta, estado_base, contacto_nombre):
    """Dispatcher del flujo HOME (entry point cuando no hay QR).

    Estados: home_menu, home_mis_inmuebles, home_mis_busquedas.
    """
    # Botón global para volver al home desde cualquier parte.
    if button_id == "HOME_MENU":
        _mostrar_home(conn, telefono, meta)
        return

    if estado_base == "home_menu":
        if button_id == "HOME_MIS_INMUEBLES":
            _mostrar_mis_inmuebles(conn, telefono, meta)
            return
        if button_id == "HOME_MIS_BUSQUEDAS":
            _mostrar_mis_busquedas(conn, telefono, meta)
            return
        if button_id == "HOME_AGENTES":
            _handle_home_agentes(conn, telefono, meta, contacto_nombre)
            return
        # Cualquier otro input desde home_menu → re-mostrar home.
        _mostrar_home(conn, telefono, meta)
        return

    if estado_base in ("home_mis_inmuebles", "home_mis_busquedas"):
        # Cualquier otro input que no sea HOME_MENU → re-mostrar home.
        # (HOME_MENU ya se interceptó arriba).
        _mostrar_home(conn, telefono, meta)
        return

    if estado_base == "home_agentes_intro":
        if button_id == "HOME_AGENTES_START":
            _start_agent_flow(conn, telefono, meta, contacto_nombre)
            return
        # Cualquier otro input → re-mostrar la intro (HOME_MENU ya interceptado).
        _enviar(telefono, _menus.home_agentes_intro())
        return

    # Estado raro — fallback.
    _mostrar_home(conn, telefono, meta)


def _mostrar_home(conn, telefono, meta):
    _set_estado(conn, telefono, "home_menu", meta=meta)
    _enviar(telefono, _menus.home_menu())


def _listar_mis_inmuebles(conn, telefono):
    rows = conn.execute(
        "SELECT i.id, i.tipo, i.nro, i.operacion, i.m2, i.precio, i.activo, "
        "       c.nombre, c.codigo "
        "FROM inmuebles_visitante i "
        "JOIN conjuntos_visitante c ON c.id=i.conjunto_id "
        "WHERE i.propietario_telefono = %s "
        "ORDER BY i.creado_en DESC LIMIT 10",
        (telefono,),
    ).fetchall()
    return [
        {"id": r[0], "tipo": r[1], "nro": r[2], "operacion": r[3],
         "m2": r[4], "precio": r[5], "activo": r[6],
         "conjunto": r[7], "codigo": r[8]}
        for r in rows
    ]


def _listar_mis_busquedas(conn, telefono):
    rows = conn.execute(
        "SELECT v.id, v.creado_en, i.tipo, i.nro, i.operacion, i.precio, "
        "       c.nombre "
        "FROM qr.visitante_contactos v "
        "JOIN inmuebles_visitante i ON i.id=v.inmueble_id "
        "JOIN conjuntos_visitante c ON c.id=v.conjunto_id "
        "WHERE v.telefono = %s "
        "ORDER BY v.creado_en DESC LIMIT 10",
        (telefono,),
    ).fetchall()
    return [
        {"id": r[0], "fecha": r[1], "tipo": r[2], "nro": r[3],
         "operacion": r[4], "precio": r[5], "conjunto": r[6]}
        for r in rows
    ]


def _render_mis_inmuebles(rows):
    partes = [T.HOME_MIS_INMUEBLES_HEADER.format(n=len(rows))]
    for i, r in enumerate(rows, 1):
        titulo = T.row_title(r.get("tipo"), r.get("nro") or r["id"])
        op_label = "Arriendo" if r.get("operacion") == "arriendo" else "Venta"
        precio_fmt = T.formatear_precio(r.get("precio"))
        m2 = r.get("m2") if r.get("m2") is not None else "-"
        estado = "Activo" if r.get("activo") else "Pausado"
        partes.append(
            f"{i}. {titulo} · {r.get('conjunto') or '-'}\n"
            f"   {op_label} · {precio_fmt} · {m2}m² · {estado}"
        )
    return "\n\n".join(partes)


def _render_mis_busquedas(rows):
    partes = [T.HOME_MIS_BUSQUEDAS_HEADER.format(n=len(rows))]
    for i, r in enumerate(rows, 1):
        titulo = T.row_title(r.get("tipo"), r.get("nro") or r["id"])
        op_label = "Arriendo" if r.get("operacion") == "arriendo" else "Venta"
        precio_fmt = T.formatear_precio(r.get("precio"))
        fecha = r.get("fecha")
        try:
            fecha_fmt = fecha.strftime("%d/%m/%Y") if fecha else "-"
        except Exception:
            fecha_fmt = "-"
        partes.append(
            f"{i}. {titulo} · {r.get('conjunto') or '-'}\n"
            f"   {op_label} · {precio_fmt}\n"
            f"   📅 {fecha_fmt}"
        )
    return "\n\n".join(partes)


def _mostrar_mis_inmuebles(conn, telefono, meta):
    try:
        rows = _listar_mis_inmuebles(conn, telefono)
    except Exception:
        log.exception("[visitante] query mis_inmuebles fallo tel=%s", telefono)
        rows = []
    _set_estado(conn, telefono, "home_mis_inmuebles", meta=meta)
    if not rows:
        _enviar(telefono, _menus.home_volver_boton(T.HOME_MIS_INMUEBLES_VACIO))
        return
    _enviar(telefono, _menus.texto(_render_mis_inmuebles(rows)))
    _enviar(telefono, _menus.home_volver_boton(T.HOME_VOLVER_PROMPT))


def _mostrar_mis_busquedas(conn, telefono, meta):
    try:
        rows = _listar_mis_busquedas(conn, telefono)
    except Exception:
        log.exception("[visitante] query mis_busquedas fallo tel=%s", telefono)
        rows = []
    _set_estado(conn, telefono, "home_mis_busquedas", meta=meta)
    if not rows:
        _enviar(telefono, _menus.home_volver_boton(T.HOME_MIS_BUSQUEDAS_VACIO))
        return
    _enviar(telefono, _menus.texto(_render_mis_busquedas(rows)))
    _enviar(telefono, _menus.home_volver_boton(T.HOME_VOLVER_PROMPT))


def _handle_home_agentes(conn, telefono, meta, contacto_nombre):
    """Muestra la intro de Agentes Petra con un botón 'Quiero ser agente'.
    El flow de reclutamiento sólo se dispara cuando piquen ese botón."""
    _set_estado(conn, telefono, "home_agentes_intro", meta=meta)
    _enviar(telefono, _menus.home_agentes_intro())


def _start_agent_flow(conn, telefono, meta, contacto_nombre):
    """Limpia estado visitante y arranca el flow de reclutamiento."""
    new_meta = dict(meta or {})
    new_meta.pop("visitante_estado", None)
    new_meta.pop("visitante_conjunto_id", None)
    new_meta.pop("visitante_pub", None)
    try:
        _guardar_meta(conn, telefono, new_meta)
    except Exception:
        log.exception(
            "[visitante] AGENTES_START clear meta fallo tel=%s", telefono,
        )
    try:
        from app import petra_agents  # import local — evita ciclo
        petra_agents.handle_message(
            telefono=telefono, texto="quiero ser agente petra",
            button_id=None, list_id=None,
            contacto_nombre=contacto_nombre, wa_msg_id=None,
        )
    except Exception:
        log.exception(
            "[visitante] AGENTES_START → petra_agents fallo tel=%s", telefono,
        )
        _enviar(telefono, _menus.texto(T.HOME_AGENTES_FALLBACK))
