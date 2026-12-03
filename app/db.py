"""Almacenamiento en PostgreSQL (se activa con la variable DATABASE_URL).

state.py llama a estas funciones; bot.py no sabe que existen. Al
arrancar se crean las tablas (schema.sql) y, la primera vez, se copian
los datos que había en la Google Sheet (o el inventario base si no hay
Sheet).

Spool a disco de OUTs
---------------------
Durante el piloto 6-oct se perdieron 6 filas de `mensajes` sentido='out'
porque `log_mensaje` fallo con `PoolTimeout` (pool DB saturado por
corrupcion TLS en la red interna de Render). El WA ya se habia enviado
exitosamente, pero perdimos la trazabilidad en DB.

Ahora `log_mensaje` cae a un spool en disco (`OUT_SPOOL_DIR`,
por default `/var/data/media/log_mensaje_spool`) cuando no logra escribir
en la DB. El scheduler drena el spool cada 10 min, y al arrancar el
servicio (ver `_drenar_spool_log_mensaje`). Patron equivalente al de
`app/webhook_worker.py` para los IN.
"""
import glob
import json
import logging
import os
import tempfile
import threading
import time
import uuid

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

log = logging.getLogger("petra")

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")

_pool = None
_pool_lock = threading.Lock()

# === Spool a disco para `log_mensaje` (fallback cuando el pool esta saturado) ===
#
# En Render `/var/data/media` es un disco persistente (ver render.yaml); fuera
# de Render cae a tempdir. Se mantiene separado del spool de IN
# (`WEBHOOK_SPOOL`) para no mezclar formatos.
_DEFAULT_OUT_SPOOL = "/var/data/media/log_mensaje_spool"
OUT_SPOOL_DIR = os.environ.get("OUT_SPOOL_DIR", _DEFAULT_OUT_SPOOL)

# Cuantos archivos procesa `_drenar_spool_log_mensaje()` por tanda. Si hay
# cientos acumulados (ej. porque el pool DB estuvo caido), no bloqueamos el
# thread minutos. El scheduler re-llama cada 10 min hasta drenar todo.
OUT_SPOOL_DRAIN_BATCH = int(os.environ.get("OUT_SPOOL_DRAIN_BATCH", "20"))

# Kill-switch: si el spool esta roto o enorme, se puede saltar el drenaje
# inicial poniendo OUT_SPOOL_DRAIN_ON_START=false. Default true: el piloto
# 6-oct mostro payloads huerfanos tras reinicios.
OUT_SPOOL_DRAIN_ON_START = os.environ.get("OUT_SPOOL_DRAIN_ON_START", "true").lower() != "false"


def _pool_conexion(timeout=20.0):
    """Igual que `_conexion()` pero con timeout parametrizable. Útil en
    hot-paths (p. ej. webhook_worker.encolar) donde queremos fallar rápido
    si el pool está saturado en vez de bloquear el gthread 20s mientras
    Meta reintenta y cascadea más carga."""
    _asegurar_pool()
    return _pool.connection(timeout=timeout)


def _conexion():
    """Pool de conexiones, creado (y la base preparada) en el primer uso."""
    _asegurar_pool()
    return _pool.connection(timeout=20.0)


def _preparar_url(url):
    """DSN lista para conectar: normalizada y con el usuario del servicio."""
    return _url_con_rol(_normalizar_url(url))


def _normalizar_url(url):
    """Normaliza la DSN: agrega keepalives, connect_timeout y sslmode=prefer
    si no están ya presentes. Compartido entre el pool y las conns directas
    para asegurar que ambas usen los mismos parámetros TCP/SSL."""
    import re as _re

    # TCP keepalives: kernel-managed, work in all threads.
    # After 30s idle the kernel probes the connection; 3 failed probes
    # (15s total) close the socket with a real error instead of hanging.
    if "keepalives" not in url:
        sep = "&" if "?" in url else "?"
        url = (f"{url}{sep}keepalives=1&keepalives_idle=30"
               "&keepalives_interval=5&keepalives_count=3")
    if "connect_timeout" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}connect_timeout=10"
    # sslmode=prefer: try SSL first, fall back to plain — Render's internal
    # PostgreSQL may require SSL; sslmode=disable can cause the server to
    # drop the connection silently.
    if "sslmode" in url:
        url = _re.sub(r"sslmode=[^&\s]*", "sslmode=prefer", url)
    else:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}sslmode=prefer"
    return url


# Un usuario de DB por servicio (migración 011). Cada servicio se pasa al
# suyo con la env PETRA_DB_ROL; la clave viene del env group
# petra-shared-secrets. El bot QR no la usa: es el dueño del schema.
USUARIOS_SERVICIO = {
    "petra_prop": "PETRA_DB_PASS_PROP",
    "petra_panel": "PETRA_DB_PASS_PANEL",
    "petra_social": "PETRA_DB_PASS_SOCIAL",
}


def rol_db():
    """Usuario de DB con el que conecta este servicio ('' = el de DATABASE_URL)."""
    return (os.environ.get("PETRA_DB_ROL") or "").strip()


def _url_con_rol(url):
    rol = rol_db()
    if not rol:
        return url
    clave = (os.environ.get(USUARIOS_SERVICIO.get(rol, "")) or "").strip()
    if rol not in USUARIOS_SERVICIO or not clave:
        # Mejor seguir con el usuario de siempre que tumbar el servicio.
        log.error("[DB] PETRA_DB_ROL=%s pero falta su clave (%s) o el rol no "
                  "existe — sigo con el usuario de DATABASE_URL.",
                  rol, USUARIOS_SERVICIO.get(rol, "rol desconocido"))
        return url
    from psycopg.conninfo import make_conninfo
    return make_conninfo(url, user=rol, password=clave)


def _conexion_directa(timeout=10):
    """Abre una conn directa a Postgres, bypassing el pool compartido.

    Usar SOLO en rutas de baja frecuencia (ej. panel) donde no vale la pena
    pelear por una conn del pool compartido. Paga 200-500ms extra de TCP
    + handshake TLS por request, pero es inmune a la corrupción del pool
    (errores SSL 'bad record mac' en la red interna de Render que dejan
    conns muertas ocupando slots)."""
    url = DATABASE_URL
    if not url:
        raise RuntimeError("[DB] DATABASE_URL no configurada")
    url = _preparar_url(url)
    # connect_timeout aquí sobre-escribe el de la DSN con el que pide el caller.
    return psycopg.connect(url, connect_timeout=timeout)


def _asegurar_pool():
    """Crea el pool (y prepara el schema) la primera vez. Hilo-seguro."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                import re as _re

                url = DATABASE_URL
                if not url:
                    raise Exception("[DB] DATABASE_URL no configurado")

                url = _preparar_url(url)

                safe_url = _re.sub(r":[^@]+@", ":***@", url)
                safe_url = _re.sub(r"password=('[^']*'|\S+)", "password=***", safe_url)
                log.info("[DB] Conectando a: %s", safe_url)

                # connect_timeout via kwargs: psycopg3 handles this with select(),
                # which works in all threads — unlike connect_timeout in the DSN
                # which libpq resolves with alarm() (main thread only).
                # min_size=1: pool keeps one live connection so requests reuse it
                # without creating new TCP connections from worker threads.
                # check=ConnectionPool.check_connection: antes de servir una
                # conn al cliente la validamos con un SELECT 1 — si la conn
                # está muerta por error SSL (bad record mac) el pool la
                # descarta y abre una nueva, en vez de dejarla ocupando un
                # slot fantasma hasta reiniciar el proceso.
                # max_lifetime=600: recicla cada conn a los 10 min, antes de
                # que lleve suficiente tráfico TLS como para corromperse.
                # max_idle=180: cierra conns ociosas >3 min (menos presión
                # de slots inactivos).
                # reconnect_timeout=30: no se queda colgado reconectando.
                p = ConnectionPool(
                    url,
                    min_size=1,
                    max_size=int(os.environ.get("DB_POOL_MAX_SIZE", "20")),
                    open=True,
                    check=ConnectionPool.check_connection,
                    max_lifetime=600,
                    max_idle=180,
                    reconnect_timeout=30,
                    kwargs={"connect_timeout": 12},
                )
                _preparar(p)
                _pool = p


# Hooks que corren al preparar el pool (después del schema). Los registra
# cada módulo de negocio al importarse, así la capa DB no depende de ningún
# bot. Ej: el bot QR registra la pre-carga del caché de conjuntos.
_HOOKS_AL_PREPARAR = []

# Id fijo del advisory lock que serializa la aplicación de schema.sql entre
# servicios/instancias que arrancan a la vez contra la misma DB.
_SCHEMA_LOCK_ID = 7_202_612_020


def registrar_hook_preparar(fn):
    """Registra `fn(conn)` para que corra al preparar el pool. Idempotente.

    Si el pool ya estaba preparado, el hook no corre retroactivamente:
    debe ser solo una optimización (ej. pre-cargar un caché)."""
    if fn not in _HOOKS_AL_PREPARAR:
        _HOOKS_AL_PREPARAR.append(fn)
    return fn


def aplica_schema():
    """True si este servicio es el dueño del schema y debe aplicarlo.

    Env `APLICAR_SCHEMA` (default "1"). Solo el bot QR lo deja en 1; el
    panel y propietarios corren con 0 para no aplicar schema.sql los tres
    a la vez contra la misma DB al arrancar."""
    return (os.environ.get("APLICAR_SCHEMA") or "1").strip() != "0"


def _correr_hooks_preparar(conn):
    for fn in list(_HOOKS_AL_PREPARAR):
        try:
            fn(conn)
        except Exception:
            log.exception("[DB] hook al preparar falló (%s) — no crítico",
                          getattr(fn, "__name__", fn))


# Schemas de servicio (plan de separación, fase 1). Ver petra_ddl en schema.sql.
_SCHEMAS_SERVICIO = ("public", "qr", "panel", "propietarios", "social")


def tabla_real(conn, nombre):
    """Nombre calificado (schema.tabla) de la tabla REAL `nombre`.

    Para DDL en runtime (ALTER TABLE / CREATE INDEX): las tablas movidas a
    su schema dejan una vista en public, y Postgres no deja alterar vistas.
    Si no la encuentra devuelve `nombre` tal cual (que falle con el error
    normal de Postgres)."""
    fila = conn.execute(
        "SELECT format('%%I.%%I', n.nspname, c.relname) "
        "  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        " WHERE c.relname = %s AND c.relkind IN ('r', 'p') "
        "   AND n.nspname = ANY(%s) "
        " ORDER BY (n.nspname = 'public') LIMIT 1",
        (nombre, list(_SCHEMAS_SERVICIO)),
    ).fetchone()
    return fila[0] if fila else nombre


def _preparar(pool):
    with pool.connection() as conn:
        if not aplica_schema():
            log.info("[DB] APLICAR_SCHEMA=0 — no aplico schema.sql (otro "
                     "servicio es el dueño).")
            _correr_hooks_preparar(conn)
            return
        # Serializa con otros servicios que arranquen a la vez. Se libera
        # al commit de esta transacción.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK_ID,))
        # schema.sql (legado) dentro de un savepoint: si alguna sentencia
        # falla, se revierte solo schema.sql y el servicio arranca igual con
        # las tablas que ya existen (mismo criterio que las migraciones).
        try:
            with conn.transaction():
                with open(SCHEMA_PATH, encoding="utf-8") as f:
                    conn.execute(f.read())
        except Exception:
            log.exception("[schema.sql] FALLÓ — se revirtió; el servicio "
                          "sigue con el schema anterior. Revisar YA.")
        # Cambios nuevos de schema: migraciones versionadas (mismo lock y
        # misma transacción que schema.sql).
        # Si una migración falla, se revierte SOLO esa parte (savepoint) y el
        # servicio sigue arrancando con el schema anterior: una migración rota
        # no debe tumbar el bot. Queda en logs/Sentry como error.
        from app import migraciones
        try:
            with conn.transaction():
                migraciones.aplicar(conn)
        except Exception:
            log.exception("[migraciones] FALLÓ — se revirtió; el servicio "
                          "sigue con el schema anterior. Revisar YA.")
        _activar_usuarios(conn)
        _sembrar_propietarios_dummy_al_boot(conn)
        _corregir_precios_inmuebles_al_boot(conn)
        _desactivar_inmuebles_al_boot(conn)
        _agentes_viejos_a_pendiente_al_boot(conn)
        _correr_hooks_preparar(conn)
        ya = conn.execute("SELECT 1 FROM " + tabla_meta(conn, 'qr') + " WHERE clave = 'datos_iniciales'").fetchone()
        if ya:
            return
        _cargar_datos_iniciales(conn)
        conn.execute(
            "INSERT INTO " + tabla_meta(conn, 'qr') + " (clave, valor) VALUES ('datos_iniciales', 'ok') "
            "ON CONFLICT (clave) DO NOTHING"
        )
    log.info("[Postgres] Base preparada.")


def _activar_usuarios(conn):
    """Lo corre el dueño del schema (bot QR) al arrancar, después de las
    migraciones: recalcula los permisos de los usuarios por servicio (cubre
    tablas nuevas) y les pone clave (LOGIN) a los que tengan su
    PETRA_DB_PASS_* en el entorno. Después prueba que cada uno pueda entrar.
    Nunca tumba el arranque."""
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    try:
        with conn.transaction():
            if conn.execute("SELECT to_regprocedure('public.petra_permisos()')").fetchone()[0]:
                conn.execute("SELECT public.petra_permisos()")
    except Exception:
        log.exception("[usuarios] petra_permisos() FALLÓ — revisar.")
        return
    conn.commit()
    url = _normalizar_url(DATABASE_URL)

    def _entra(rol, clave):
        try:
            with psycopg.connect(make_conninfo(url, user=rol, password=clave),
                                 connect_timeout=10) as c:
                c.execute("SELECT 1")
            return None
        except Exception as e:
            return type(e).__name__

    for rol, env in USUARIOS_SERVICIO.items():
        clave = (os.environ.get(env) or "").strip()
        if not clave:
            continue
        # Si ya entra con esa clave no la reescribimos (que no viaje en cada
        # arranque ni quede en los logs de Postgres).
        if _entra(rol, clave) is None:
            log.info("[usuarios] %s puede entrar a la DB — OK", rol)
            continue
        try:
            with conn.transaction():
                if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s",
                                    (rol,)).fetchone():
                    continue
                conn.execute(sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                    sql.Identifier(rol), sql.Literal(clave)))
            conn.commit()  # guardada antes de probarla
        except Exception:
            log.exception("[usuarios] no pude activar %s", rol)
            continue
        error = _entra(rol, clave)
        if error:
            log.error("[usuarios] %s NO puede entrar a la DB: %s", rol, error)
        else:
            log.info("[usuarios] %s activado: puede entrar a la DB — OK", rol)


def _sembrar_propietarios_dummy_al_boot(conn):
    """Si la env PETRA_SEMBRAR_PROP_DUMMY está seteada a un teléfono, pisa
    propietario_telefono en inmuebles_visitante activos que no lo tengan.
    Idempotente: al próximo boot con la misma env solo pisa inmuebles que
    todavía no tengan ese valor (los que ya se pisaron en una pasada
    anterior quedan).

    Útil para pruebas sin tener propietarios reales cargados y sin tener
    que llamar a un endpoint manual. Para desactivar: borrá la env.
    """
    tel = (os.environ.get("PETRA_SEMBRAR_PROP_DUMMY") or "").strip().lstrip("+")
    if not tel or not tel.isdigit() or len(tel) < 10:
        return
    try:
        cur = conn.execute(
            "UPDATE inmuebles_visitante SET propietario_telefono=%s "
            "WHERE activo=TRUE "
            "  AND (propietario_telefono IS NULL OR propietario_telefono='') "
            "RETURNING id",
            (tel,),
        )
        n = len(cur.fetchall())
        if n:
            log.info("[boot] propietarios dummy sembrados: %d inmueble(s) con "
                     "propietario_telefono=%s", n, tel)
    except Exception:
        log.exception("[boot] sembrar propietarios dummy fallo")


def _corregir_precios_inmuebles_al_boot(conn):
    """One-shot: corrige precios mal cargados en inmuebles_visitante.

    Formato de la env PETRA_FIX_PRECIO_INM:
        "id1:precio1,id2:precio2,..."
    Ejemplo: "31:1500000,32:1500000,33:1500000"

    Idempotente: el UPDATE deja los valores como están si ya corren.
    Para desactivar: borrá la env.
    """
    raw = (os.environ.get("PETRA_FIX_PRECIO_INM") or "").strip()
    if not raw:
        return
    pares = []
    for parte in raw.split(","):
        if ":" not in parte:
            continue
        iid, pr = parte.split(":", 1)
        try:
            pares.append((int(iid.strip()), int(pr.strip())))
        except ValueError:
            continue
    if not pares:
        return
    try:
        for iid, pr in pares:
            conn.execute(
                "UPDATE inmuebles_visitante SET precio=%s WHERE id=%s",
                (pr, iid),
            )
        log.info("[boot] precios corregidos: %s", pares)
    except Exception:
        log.exception("[boot] fix precios inmuebles fallo")


def _desactivar_inmuebles_al_boot(conn):
    """One-shot: desactiva inmuebles de inmuebles_visitante por conjunto o
    todos. Soft delete (activo=FALSE), no borra filas.

    Formato de la env PETRA_DESACTIVAR_INM:
        "all"      → desactiva TODOS los inmuebles activos
        "1001"     → desactiva los del conjunto codigo=1001
        "1001,2530" → desactiva los de varios códigos

    Idempotente. Para desactivar la env: borrála.
    """
    raw = (os.environ.get("PETRA_DESACTIVAR_INM") or "").strip()
    if not raw:
        return
    try:
        if raw.lower() == "all":
            cur = conn.execute(
                "UPDATE inmuebles_visitante SET activo=FALSE "
                "WHERE activo=TRUE RETURNING id"
            )
            n = len(cur.fetchall())
            log.info("[boot] desactivados TODOS los inmuebles: %d", n)
            return
        codigos = [c.strip() for c in raw.split(",") if c.strip()]
        if not codigos:
            return
        cur = conn.execute(
            "UPDATE inmuebles_visitante SET activo=FALSE "
            "WHERE activo=TRUE AND conjunto_id IN ("
            "  SELECT id FROM conjuntos_visitante WHERE codigo = ANY(%s)"
            ") RETURNING id",
            (codigos,),
        )
        n = len(cur.fetchall())
        log.info("[boot] desactivados inmuebles de conjuntos %s: %d",
                 codigos, n)
    except Exception:
        log.exception("[boot] desactivar inmuebles fallo")


def _cargar_datos_iniciales(conn):
    """No-op post-Massi. El bootstrap de inventario/sesiones/leads legacy
    quedó en 0; sólo se escribe el flag `meta.datos_iniciales` arriba
    para que esta función no se vuelva a invocar."""
    return


def _agentes_viejos_a_pendiente_al_boot(conn):
    """One-shot: pasa todas las agentes 'legacy' (que no estén ya activas,
    certificadas o pausadas) a estado 'pendiente' — el estado nuevo que
    significa 'se contactaron alguna vez pero no supimos más, hay que
    re-contactar'.

    Idempotente via flag meta.agentes_migracion_pendiente_v1.
    """
    try:
        ya = conn.execute(
            "SELECT 1 FROM " + tabla_meta(conn, 'qr') + " WHERE clave = 'agentes_migracion_pendiente_v1'"
        ).fetchone()
        if ya:
            return
        cur = conn.execute(
            "UPDATE petra_contacto_roles "
            "   SET metadata = jsonb_set(COALESCE(metadata,'{}'::jsonb), "
            "                            '{estado_agente}', '\"pendiente\"'::jsonb) "
            " WHERE rol = 'agente_petra' "
            "   AND COALESCE(metadata->>'estado_agente','') NOT IN "
            "       ('activa','certificado','pausada') "
            "RETURNING id"
        )
        n = len(cur.fetchall())
        conn.execute(
            "INSERT INTO " + tabla_meta(conn, 'qr') + " (clave, valor) "
            "VALUES ('agentes_migracion_pendiente_v1', 'ok') "
            "ON CONFLICT (clave) DO NOTHING"
        )
        log.info("[boot] agentes viejos → 'pendiente': %d filas", n)
    except Exception:
        log.exception("[boot] migracion agentes a pendiente fallo")


def load_inventario():
    with _conexion() as conn:
        filas = conn.execute("SELECT datos FROM inventario ORDER BY creado, id").fetchall()
    return [f[0] for f in filas]


def save_inmueble(apto):
    with _conexion() as conn:
        conn.execute(
            "INSERT INTO inventario (id, datos) VALUES (%s, %s) "
            "ON CONFLICT (id) DO UPDATE SET datos = EXCLUDED.datos",
            (apto["id"], Jsonb(apto)),
        )


def get_session(phone):
    with _conexion() as conn:
        fila = conn.execute("SELECT datos FROM sesiones WHERE telefono = %s", (phone,)).fetchone()
    return dict(fila[0]) if fila else {}


def save_session(phone, session):
    with _conexion() as conn:
        conn.execute(
            "INSERT INTO sesiones (telefono, estado, datos, ultima_actividad) "
            "VALUES (%s, %s, %s, NOW()) "
            "ON CONFLICT (telefono) DO UPDATE SET estado = EXCLUDED.estado, "
            "datos = EXCLUDED.datos, ultima_actividad = NOW()",
            (phone, session.get("flow"), Jsonb(session)),
        )


def append_lead(lead):
    # json.loads(json.dumps(...)) asegura que todo sea serializable.
    datos = json.loads(json.dumps(lead, ensure_ascii=False, default=str))
    with _conexion() as conn:
        conn.execute(
            "INSERT INTO leads (telefono, operacion, datos) VALUES (%s, %s, %s)",
            (lead.get("telefono"), lead.get("operacion"), Jsonb(datos)),
        )


def save_pipeline(data):
    with _conexion() as conn:
        conn.execute(
            "INSERT INTO pipeline "
            "(telefono, nombre, cedula, edad, email, direccion_inmueble, ciudad, "
            "tipo_inmueble, estrato, es_ph, objetivo_prestamo, valor_solicitado, "
            "avaluo_comercial, "
            "requiere_paz_salvo, autorizacion_datos_en, estado) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                data.get("telefono"),
                data.get("nombre"),
                data.get("cedula"),
                data.get("edad"),
                data.get("email"),
                data.get("direccion_inmueble"),
                data.get("ciudad"),
                data.get("tipo_inmueble"),
                data.get("estrato"),
                data.get("es_ph"),
                data.get("objetivo_prestamo"),
                data.get("valor_solicitado"),
                data.get("avaluo_comercial"),
                bool(data.get("requiere_paz_salvo", False)),
                data.get("autorizacion_datos_en"),
                data.get("estado", "NUEVO"),
            ),
        )


def set_no_contactar(phone, valor):
    # Quien escribe por su cuenta no está en contactos (eso lo llena el
    # raspador), así que se inserta si no existe.
    with _conexion() as conn:
        conn.execute(
            "INSERT INTO contactos (telefono, no_contactar) VALUES (%s, %s) "
            "ON CONFLICT (telefono) DO UPDATE SET no_contactar = EXCLUDED.no_contactar",
            (phone, valor),
        )


def esta_bloqueado(telefono):
    """True si el teléfono tiene no_contactar=TRUE en contactos (opt-out).

    Usado por el bot al inicio del handler de IN para quedarse mudo tras
    un opt-out, en vez de seguir contestando (loop de consent, etc.).
    No lanza: si la DB falla devuelve False y el bot responde normal.
    """
    try:
        with _conexion() as conn:
            fila = conn.execute(
                "SELECT no_contactar FROM contactos WHERE telefono = %s",
                (telefono,),
            ).fetchone()
        return bool(fila and fila[0])
    except Exception as exc:
        log.warning("[esta_bloqueado] no se pudo consultar (%s): %s", telefono, exc)
        return False


_TABLAS_PARTIDAS = set()


def _tabla_de_servicio(conn, esquema, nombre):
    """`esquema.nombre` si ya existe (migraciones 014/015); si no, `nombre`
    (la tabla vieja de public). Así el código nuevo funciona aunque el
    servicio se despliegue antes de que el bot aplique la migración."""
    q = f"{esquema}.{nombre}"
    if q in _TABLAS_PARTIDAS:
        return q
    if conn.execute("SELECT to_regclass(%s)", (q,)).fetchone()[0]:
        _TABLAS_PARTIDAS.add(q)
        return q
    return nombre


def tabla_mensajes(conn, tipo=None):
    """Tabla donde se ESCRIBE un mensaje (migración 014): los de Kapso
    (tipo 'kapso_*') van a propietarios.mensajes, el resto a qr.mensajes.
    Para LEER la conversación completa se usa la vista `mensajes`."""
    esquema = "propietarios" if (tipo or "").startswith("kapso_") else "qr"
    return _tabla_de_servicio(conn, esquema, "mensajes")


def tabla_meta(conn, servicio):
    """Tabla clave-valor `meta` del servicio (migración 015):
    'qr', 'panel' o 'propietarios'."""
    return _tabla_de_servicio(conn, servicio, "meta")


def log_mensaje(telefono, direccion, tipo, resumen, payload=None, wa_msg_id=None):
    """Inserta una fila en `mensajes`. Nunca lanza excepcion al caller.

    Fast path con 3 niveles para que los mensajes IN del webhook y OUT del
    bot aparezcan en el chat del panel al instante aun con el pool saturado:

      1. Pool con timeout corto (3s). Lo normal.
      2. `_conexion_directa` (bypass del pool). Si el pool esta saturado
         pero la DB responde, abrir una conn directa cuesta ~200-500ms
         extra pero no espera 20s. pgBouncer multiplexa, costo ok.
      3. Spool a disco. Ultimo recurso: si tambien falla la directa (DB
         caida, red rota, etc.), serializa args a JSON y los deja en
         `OUT_SPOOL_DIR` para que `_drenar_spool_log_mensaje()` los retire
         cuando la DB vuelva. El scheduler lo drena c/10 min.

    `wa_msg_id` es el id que devuelve Meta al aceptar un OUT. Se guarda en
    columna propia para que `actualizar_estado_entrega()` pueda matchear
    los eventos de status (sent/delivered/read/failed) contra la fila.

    El spool se escribe en el thread actual (sync), no asincrono: si el
    proceso muere aca no perdemos nada.
    """
    import json as _json

    sql = ("INSERT INTO {} "
           "(telefono, direccion, tipo, resumen, payload, wa_msg_id) "
           "VALUES (%s, %s, %s, %s, %s::jsonb, %s)")
    payload_json = _json.dumps(payload) if payload is not None else None
    values = (str(telefono)[:150], direccion[:4], (tipo or "")[:40],
              (resumen or "")[:4000], payload_json, wa_msg_id)

    # Nivel 1: pool con timeout corto (3s en vez de 20s).
    try:
        with _pool_conexion(timeout=3.0) as conn:
            conn.execute(sql.format(tabla_mensajes(conn, tipo)), values)
        return
    except PoolTimeout:
        log.warning("[log_mensaje] pool_timeout (3s, %s) — intentando conexion directa.",
                    direccion)
    except Exception as exc:
        log.warning("[log_mensaje] fallo pool (%s, %s) — intentando conexion directa.",
                    direccion, exc)

    # Nivel 2: conn directa (bypass del pool). ~200-500ms extra pero no se
    # queda esperando una slot del pool.
    try:
        with _conexion_directa(timeout=5) as conn:
            conn.execute(sql.format(tabla_mensajes(conn, tipo)), values)
        return
    except Exception as exc:
        log.warning("[log_mensaje] fallo conexion directa (%s, %s) — cayendo al spool.",
                    direccion, exc)

    # Nivel 3: spool a disco. El drain c/10 min reintenta.
    _spool_log_mensaje(telefono, direccion, tipo, resumen, payload,
                       motivo="pool_y_directa_fallaron",
                       wa_msg_id=wa_msg_id)


# Ranking monotonico para los estados de entrega. Se usa en el UPDATE para
# que un evento mas atrasado (ej. 'sent' que llega despues de 'delivered')
# no "baje" el estado. 'failed' es un caso aparte: siempre pisa.
_ESTADO_ENTREGA_ORDEN = {"sent": 1, "delivered": 2, "read": 3, "failed": 99}


def actualizar_estado_entrega(wa_msg_id, estado, timestamp_unix, error_text=None,
                              kapso=False):
    """Actualiza el estado de entrega de un OUT identificado por `wa_msg_id`.

    Idempotente y monotonica:
      - sent -> delivered -> read: solo "sube".
      - cualquier estado -> failed: siempre pisa.
      - failed NO se puede sobreescribir con sent/delivered/read.

    Si el `wa_msg_id` no existe en `mensajes`, el UPDATE no afecta filas
    y no lanza (puede pasar si el OUT se envio desde otra instancia o si
    nunca se logueo el OUT).

    `kapso=True` para los status del número de Petra (propietarios.mensajes).

    Usa `_conexion_directa` para no pelear por una slot del pool: los
    webhooks de status llegan en rafagas (sent + delivered + read por
    cada OUT) y a veces coinciden con un backlog del worker.
    """
    if not wa_msg_id or not estado:
        return

    nuevo_rank = _ESTADO_ENTREGA_ORDEN.get(estado, 0)
    try:
        with _conexion_directa(timeout=5) as conn:
            tabla = tabla_mensajes(conn, "kapso_" if kapso else None)
            conn.execute(
                """
                UPDATE {}
                SET estado_entrega = %s,
                    estado_entrega_at = to_timestamp(%s),
                    estado_entrega_error = %s
                WHERE wa_msg_id = %s
                  AND (
                      estado_entrega IS NULL
                      OR %s = 'failed'
                      OR (
                          estado_entrega <> 'failed'
                          AND CASE estado_entrega
                              WHEN 'sent' THEN 1
                              WHEN 'delivered' THEN 2
                              WHEN 'read' THEN 3
                              WHEN 'failed' THEN 99
                              ELSE 0
                          END < %s
                      )
                  )
                """.format(tabla),
                (estado, int(timestamp_unix) if timestamp_unix else 0,
                 error_text, wa_msg_id, estado, nuevo_rank),
            )
    except Exception:
        log.exception("[actualizar_estado_entrega] fallo wa_msg_id=%s estado=%s",
                      wa_msg_id, estado)


# ---------------------------------------------------------------------------
# Spool a disco para `log_mensaje` (fallback cuando el pool esta saturado)
# ---------------------------------------------------------------------------

def _out_spool_dir():
    """Devuelve el directorio del spool, creandolo si hace falta. Cae a
    tempdir si el disco persistente no existe (desarrollo local)."""
    for d in (OUT_SPOOL_DIR, os.path.join(tempfile.gettempdir(), "petra_log_mensaje_spool")):
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            continue
    return None


def _spool_log_mensaje(telefono, direccion, tipo, resumen, payload,
                       motivo="unknown", wa_msg_id=None):
    """Serializa los args de `log_mensaje` a JSON en disco. Nunca lanza — el
    caller ya tuvo que decidir que no podia escalar el error."""
    try:
        d = _out_spool_dir()
        if not d:
            log.error("[LogMensajeSpool] Sin spool dir — LOG PERDIDO. motivo=%s", motivo)
            return
        row = {
            "telefono": telefono,
            "direccion": direccion,
            "tipo": tipo,
            "resumen": resumen,
            "payload": payload,
            "wa_msg_id": wa_msg_id,
            "spooled_at_ms": int(time.time() * 1000),
            "motivo": motivo,
        }
        nombre = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}.json"
        tmp = os.path.join(d, nombre + ".tmp")
        final = os.path.join(d, nombre)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(row, f, ensure_ascii=False, default=str)
        # Rename atomico: el drenador nunca ve archivos a medio escribir.
        os.replace(tmp, final)
        log.warning("[LogMensajeSpool] fila spooled a %s (motivo=%s).", final, motivo)
    except Exception:
        log.exception("[LogMensajeSpool] No se pudo spoolear fila. motivo=%s", motivo)


def _drenar_spool_log_mensaje():
    """Lee hasta `OUT_SPOOL_DRAIN_BATCH` archivos del spool y reintenta
    `log_mensaje` por cada uno. Si funciona, borra el archivo. Si falla, lo
    deja para la proxima ronda (el scheduler lo re-llama c/10 min).

    Devuelve cuantos archivos se drenaron OK (para el log).
    """
    d = _out_spool_dir()
    if not d:
        return 0
    # Ordenamos por nombre (empieza con timestamp ms) → FIFO.
    archivos = sorted(glob.glob(os.path.join(d, "*.json")))[:OUT_SPOOL_DRAIN_BATCH]
    if not archivos:
        return 0
    ok = 0
    for ruta in archivos:
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                row = json.load(f)
        except Exception:
            log.exception("[LogMensajeSpool] Spool corrupto, removiendo: %s", ruta)
            try:
                os.remove(ruta)
            except Exception:
                pass
            continue
        try:
            payload_json = (json.dumps(row.get("payload"))
                            if row.get("payload") is not None else None)
            with _conexion() as conn:
                conn.execute(
                    "INSERT INTO " + tabla_mensajes(conn, row.get("tipo")) + " "
                    "(telefono, direccion, tipo, resumen, payload, wa_msg_id) "
                    "VALUES (%s, %s, %s, %s, %s::jsonb, %s)",
                    (str(row.get("telefono"))[:150],
                     (row.get("direccion") or "")[:4],
                     (row.get("tipo") or "")[:40],
                     (row.get("resumen") or "")[:4000],
                     payload_json,
                     row.get("wa_msg_id")),
                )
            os.remove(ruta)
            ok += 1
        except PoolTimeout:
            # Sigue contendido: dejamos este y los que falten para la proxima
            # ronda. No vale la pena seguir probando con los demas si el pool
            # ya nos nego una conn.
            log.warning("[LogMensajeSpool] pool_timeout re-drenando %s — se deja.", ruta)
            break
        except Exception:
            log.exception("[LogMensajeSpool] Error re-insertando %s — se deja para reintento.",
                          ruta)
            # Un error de datos (ej. row corrupta a nivel esquema) va a quedar
            # trabando los que vienen detras. Rompemos el loop para no spamear
            # el log; proxima ronda sigue intentando y eventualmente la
            # removemos como "corrupta" si ya fallo con json decode.
            break
    if ok:
        log.info("[LogMensajeSpool] %d archivo(s) drenados.", ok)
    return ok


# === Captación (Hito 7) ======================================================

def guardar_contacto(c):
    """Inserta un anuncio capturado. Devuelve True si es nuevo, False si el
    teléfono ya existía (no se toca: ni se recontacta ni se pisa no_contactar).

    Usa `_conexion_directa` (bypass del pool) porque el endpoint que llama a
    esta función (`/scraper/ingest`) es de baja frecuencia (~1 req/20s desde
    Apps Script) y el pool compartido ha mostrado quedarse pegado tras
    errores iniciales (slots zombie, nunca escala a max_size). pgBouncer en
    6432 multiplexa las conns directas, así que el costo extra es mínimo."""
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "INSERT INTO contactos (telefono, nombre, direccion, barrio, ciudad, tipo_inmueble, "
            "precio_publicado, estrato, requiere_ph, url_listing, portal, foto_url, "
            "monto_hasta_millones) "
            "VALUES (%(telefono)s, %(nombre)s, %(direccion)s, %(barrio)s, %(ciudad)s, %(tipo)s, "
            "%(precio)s, %(estrato)s, %(requiere_ph)s, %(url)s, %(portal)s, %(foto)s, "
            "%(monto_hasta)s) "
            "ON CONFLICT (telefono) DO NOTHING RETURNING id",
            c,
        ).fetchone()
    return fila is not None


def contactos_por_enviar(limite, desde=None):
    """desde: solo contactos capturados a partir de esa fecha (deja fuera pruebas)."""
    with _conexion() as conn:
        filas = conn.execute(
            "SELECT telefono, tipo_inmueble, portal, monto_hasta_millones FROM contactos "
            "WHERE NOT contactado AND NOT COALESCE(no_contactar, FALSE) "
            "AND monto_hasta_millones IS NOT NULL "
            "AND (%s::timestamptz IS NULL OR fecha_scraping >= %s::timestamptz) "
            "ORDER BY fecha_scraping LIMIT %s",
            (desde, desde, limite),
        ).fetchall()
    return [dict(zip(("telefono", "tipo", "portal", "monto_hasta"), f)) for f in filas]


def get_contacto(telefono):
    """Devuelve tipo_inmueble y monto_hasta_millones del contacto (o None si no existe)."""
    with _conexion() as conn:
        fila = conn.execute(
            "SELECT tipo_inmueble, monto_hasta_millones FROM contactos WHERE telefono = %s",
            (telefono,),
        ).fetchone()
    return {"tipo_inmueble": fila[0], "monto_hasta": fila[1]} if fila else None


def enviados_desde(desde):
    with _conexion() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM contactos WHERE fecha_contacto >= %s", (desde,)
        ).fetchone()[0]


def marcar_contactado(telefono, resultado):
    with _conexion() as conn:
        conn.execute(
            "UPDATE contactos SET contactado = TRUE, fecha_contacto = NOW(), "
            "resultado_contacto = %s WHERE telefono = %s",
            (resultado, telefono),
        )


def marcar_respuesta(telefono, resultado):
    with _conexion() as conn:
        conn.execute(
            "UPDATE contactos SET resultado_contacto = %s WHERE telefono = %s AND contactado",
            (resultado, telefono),
        )


# === Pipeline / Sureti (Hito 8) =============================================

def leads_nuevos():
    """Leads en estado NUEVO sin sureti_lead_id (pendientes de registrar)."""
    with _conexion() as conn:
        filas = conn.execute(
            "SELECT id, telefono, nombre, cedula, edad, email, direccion_inmueble, ciudad, "
            "tipo_inmueble, estrato, es_ph, objetivo_prestamo, valor_solicitado, "
            "requiere_paz_salvo "
            "FROM pipeline WHERE (estado = 'NUEVO' OR estado IS NULL) "
            "AND sureti_lead_id IS NULL",
        ).fetchall()
    cols = ("id", "telefono", "nombre", "cedula", "edad", "email", "direccion_inmueble",
            "ciudad", "tipo_inmueble", "estrato", "es_ph", "objetivo_prestamo",
            "valor_solicitado", "requiere_paz_salvo")
    return [dict(zip(cols, f)) for f in filas]


def leads_en_seguimiento():
    """Leads registrados en Sureti con estado REGISTRADO, EN_ESTUDIO o APROBADO."""
    with _conexion() as conn:
        filas = conn.execute(
            "SELECT id, telefono, nombre, sureti_lead_id, estado "
            "FROM pipeline WHERE estado IN ('REGISTRADO', 'EN_ESTUDIO', 'APROBADO') "
            "AND sureti_lead_id IS NOT NULL",
        ).fetchall()
    return [dict(zip(("id", "telefono", "nombre", "sureti_lead_id", "estado"), f))
            for f in filas]


def marcar_registrado_sureti(pipeline_id, sureti_lead_id):
    with _conexion() as conn:
        conn.execute(
            "UPDATE pipeline SET sureti_lead_id = %s, estado = 'REGISTRADO' WHERE id = %s",
            (sureti_lead_id, pipeline_id),
        )


def actualizar_estado_lead(pipeline_id, estado, monto=None, razon=None):
    with _conexion() as conn:
        conn.execute(
            "UPDATE pipeline SET estado = %s, monto_aprobado = COALESCE(%s, monto_aprobado), "
            "razon_no_aprobado = COALESCE(%s, razon_no_aprobado), "
            "fecha_aprobacion = CASE WHEN %s = 'APROBADO' THEN NOW() ELSE fecha_aprobacion END "
            "WHERE id = %s",
            (estado, monto, razon, estado, pipeline_id),
        )


def documentos_de(telefono):
    """Devuelve los documentos disponibles para un teléfono."""
    with _conexion() as conn:
        filas = conn.execute(
            "SELECT tipo, media_id, url_storage FROM documentos WHERE telefono = %s",
            (telefono,),
        ).fetchall()
    return [dict(zip(("tipo", "media_id", "url_storage"), f)) for f in filas]


def update_chip(telefono, chip):
    """Guarda el CHIP catastral en el registro de pipeline más reciente."""
    with _conexion() as conn:
        conn.execute(
            "UPDATE pipeline SET chip = %s WHERE telefono = %s AND id = ("
            "  SELECT id FROM pipeline WHERE telefono = %s ORDER BY fecha_ingreso DESC LIMIT 1"
            ")",
            (chip, telefono, telefono),
        )


def registrar_documento(telefono, tipo, media_id, url_storage):
    with _conexion() as conn:
        conn.execute(
            "INSERT INTO documentos (telefono, tipo, media_id, url_storage) "
            "VALUES (%s, %s, %s, %s)",
            (telefono, tipo, media_id, url_storage),
        )


def update_avaluo(telefono, avaluo, direccion=None, matricula=None):
    """Actualiza el avalúo catastral y opcionalmente la dirección/matrícula en pipeline."""
    with _conexion() as conn:
        conn.execute(
            "UPDATE pipeline SET avaluo_catastral = %s, "
            "matricula_numero = COALESCE(%s, matricula_numero) "
            "WHERE telefono = %s AND id = ("
            "  SELECT id FROM pipeline WHERE telefono = %s ORDER BY fecha_ingreso DESC LIMIT 1"
            ")",
            (avaluo, matricula, telefono, telefono),
        )


# === Remarketing (Hito 8 — Paso 5) ==========================================

def contactos_sin_respuesta(dias: int, tipo_remarketing: str) -> list[dict]:
    """Contactos con resultado 'no_responde' cuya fecha_contacto fue hace N días
    y que aún no recibieron el tipo de remarketing indicado."""
    with _conexion() as conn:
        filas = conn.execute(
            "SELECT telefono, nombre, direccion, precio_publicado FROM contactos "
            "WHERE resultado_contacto = 'no_responde' "
            "AND NOT COALESCE(no_contactar, FALSE) "
            "AND fecha_contacto IS NOT NULL "
            "AND (fecha_contacto AT TIME ZONE 'America/Bogota')::date = "
            "    (CURRENT_TIMESTAMP AT TIME ZONE 'America/Bogota')::date - %s "
            "AND telefono NOT IN ("
            "    SELECT telefono FROM remarketing WHERE tipo = %s"
            ")",
            (dias, tipo_remarketing),
        ).fetchall()
    return [dict(zip(("telefono", "nombre", "direccion", "precio_publicado"), f))
            for f in filas]


def registrar_remarketing_envio(telefono: str, tipo: str, mensaje: str) -> None:
    with _conexion() as conn:
        conn.execute(
            "INSERT INTO remarketing (telefono, tipo, mensaje_enviado, fecha_envio) "
            "VALUES (%s, %s, %s, NOW())",
            (telefono, tipo, mensaje),
        )


def cerrar_contacto(telefono: str) -> None:
    with _conexion() as conn:
        conn.execute(
            "UPDATE contactos SET resultado_contacto = 'cerrado' WHERE telefono = %s",
            (telefono,),
        )


# === Comisión y desembolso (Hito 10) =========================================

def calcular_comision(monto_aprobado: int) -> int | None:
    """Escala: 3.5 % ($15M–$99M), 3 % ($100M–$399M), 2.5 % ($400M+)."""
    if not monto_aprobado or monto_aprobado <= 0:
        return None
    if monto_aprobado < 100_000_000:
        return round(monto_aprobado * 0.035)
    if monto_aprobado < 400_000_000:
        return round(monto_aprobado * 0.030)
    return round(monto_aprobado * 0.025)


def registrar_desembolso(pipeline_id: int, monto: int, fecha=None) -> int | None:
    """Marca el lead como DESEMBOLSADO y guarda la comisión calculada."""
    comision = calcular_comision(monto)
    with _conexion() as conn:
        conn.execute(
            "UPDATE pipeline SET estado = 'DESEMBOLSADO', "
            "fecha_desembolso = COALESCE(%s::timestamptz, NOW()), "
            "comision = %s "
            "WHERE id = %s",
            (fecha, comision, pipeline_id),
        )
    return comision


def marcar_comision_cobrada(pipeline_id: int) -> None:
    with _conexion() as conn:
        conn.execute(
            "UPDATE pipeline SET comision_cobrada = TRUE WHERE id = %s",
            (pipeline_id,),
        )


def marcar_requiere_humano(
    telefono: str, motivo: str, cooldown_minutos: int = 15
) -> dict:
    """Marca `contactos.requiere_humano = true` y decide si disparar alerta.

    Retorna dict con dos claves:
      - `nuevo`: True si `requiere_humano` pasó de FALSE → TRUE en esta llamada.
      - `debe_alertar`: True si es `nuevo` O si pasaron ≥ `cooldown_minutos`
        desde la última alerta (`requiere_humano_at`). Si `debe_alertar` es
        True, el UPDATE refresca `requiere_humano_at = NOW()`.

    Contexto: antes esta función retornaba un bool "es la primera vez". El
    caller (bot._enviar_alerta_lead_caliente) solo alertaba la 1ª vez; si el
    cliente volvía a pedir llamada horas después y nadie lo atendió, no se
    re-disparaba. Ahora re-dispara pasado el cooldown.

    Usa `_conexion_directa` (bypass del pool) por los mismos motivos que
    `guardar_contacto`: ruta de baja frecuencia y resistente al pool roto.
    """
    from datetime import datetime, timedelta, timezone

    with _conexion_directa(timeout=10) as conn:
        cur = conn.execute(
            "SELECT requiere_humano, requiere_humano_at FROM contactos "
            "WHERE telefono = %s FOR UPDATE",
            (telefono,),
        )
        row = cur.fetchone()
        if row is None:
            return {"nuevo": False, "debe_alertar": False}

        req_prev, at_prev = row[0], row[1]
        nuevo = not req_prev
        if nuevo or at_prev is None:
            debe_alertar = True
        else:
            # at_prev viene de Postgres TIMESTAMPTZ con tzinfo; comparamos
            # contra ahora en UTC. Si fuera naive (no debería), lo tratamos
            # como UTC para no romper.
            ahora = datetime.now(timezone.utc)
            if at_prev.tzinfo is None:
                at_prev = at_prev.replace(tzinfo=timezone.utc)
            debe_alertar = (ahora - at_prev) >= timedelta(minutes=cooldown_minutos)

        if debe_alertar:
            conn.execute(
                "UPDATE contactos SET requiere_humano = TRUE, "
                "requiere_humano_motivo = %s, requiere_humano_at = NOW() "
                "WHERE telefono = %s",
                (motivo, telefono),
            )
        else:
            # Mantener flag en TRUE y refrescar motivo, pero NO tocar
            # requiere_humano_at (ventana de cooldown corre desde la última
            # alerta efectiva).
            conn.execute(
                "UPDATE contactos SET requiere_humano = TRUE, "
                "requiere_humano_motivo = %s WHERE telefono = %s",
                (motivo, telefono),
            )

    # Hook timeline (sólo en la primera vez: `nuevo=True`). En
    # reintentos post-cooldown no re-emitimos el evento para no
    # ensuciar el historial.
    if nuevo:
        try:
            registrar_evento_por_telefono(
                telefono, "requiere_humano_marcado",
                {"motivo": (motivo or "")[:200]},
                autor="sistema",
            )
        except NameError:
            pass

    return {"nuevo": nuevo, "debe_alertar": debe_alertar}


def esta_requiere_humano(telefono: str) -> bool:
    """True si el contacto ya está marcado como `requiere_humano`.

    No lanza: si la DB falla devuelve False (fail-open como `esta_bloqueado`).
    """
    try:
        with _conexion() as conn:
            fila = conn.execute(
                "SELECT requiere_humano FROM contactos WHERE telefono = %s",
                (telefono,),
            ).fetchone()
        return bool(fila and fila[0])
    except Exception as exc:
        log.warning("[esta_requiere_humano] no se pudo consultar (%s): %s", telefono, exc)
        return False


# === Remarketing paz y salvos (Hito 10) =====================================

def leads_paz_salvo_por_contactar(dias: int) -> list[dict]:
    """Leads en 'pausado_paz_salvo' cuya fecha_ingreso fue hace exactamente N días
    y que aún no recibieron el recordatorio correspondiente."""
    tipo = f"paz_salvo_dia_{dias}"
    with _conexion() as conn:
        filas = conn.execute(
            "SELECT id, telefono, nombre FROM pipeline "
            "WHERE estado = 'pausado_paz_salvo' "
            "AND NOT COALESCE((SELECT no_contactar FROM contactos "
            "                  WHERE contactos.telefono = pipeline.telefono LIMIT 1), FALSE) "
            "AND (fecha_ingreso AT TIME ZONE 'America/Bogota')::date = "
            "    (CURRENT_TIMESTAMP AT TIME ZONE 'America/Bogota')::date - %s "
            "AND telefono NOT IN (SELECT telefono FROM remarketing WHERE tipo = %s)",
            (dias, tipo),
        ).fetchall()
    return [dict(zip(("id", "telefono", "nombre"), f)) for f in filas]


# === Panel: acciones humanas + audit (PR acciones_panel) ===================

def aplicar_accion_panel(telefono, updates, accion_key, nota, actor):
    """Aplica una acción del panel: UPDATE en `contactos` + INSERT audit.

    Se corre bajo una sola conn directa a Postgres (bypass del pool, misma
    razón que el resto del panel). `psycopg` ejecuta ambas sentencias en la
    misma transacción implícita del context manager: si la segunda falla,
    la primera también se revierte.

    `updates` es un dict columna → valor; el literal "NOW()" se emite como
    función SQL en vez de parámetro, para no castear timestamps en Python.
    """
    with _conexion_directa(timeout=10) as conn:
        if updates:
            set_fragments = []
            values = []
            for k, v in updates.items():
                if v == "NOW()":
                    set_fragments.append(f"{k} = NOW()")
                else:
                    set_fragments.append(f"{k} = %s")
                    values.append(v)
            values.append(telefono)
            sql = (
                f"UPDATE contactos SET {', '.join(set_fragments)} "
                f"WHERE telefono = %s"
            )
            conn.execute(sql, values)
        conn.execute(
            "INSERT INTO panel_acciones (telefono, accion, nota, actor) "
            "VALUES (%s, %s, %s, %s)",
            (telefono, accion_key, nota or None, actor or None),
        )


def historial_acciones_panel(telefono, limite=20):
    """Últimas N acciones humanas sobre un teléfono (más recientes primero).

    Devuelve una lista de dicts con `id, telefono, accion, nota, actor, fecha`.
    Usa el pool normal: la vista de detalle del panel ya abre su propia conn
    directa — reutilizamos esa conn pasándola por `_rows` desde panel.py.
    Esta función existe para callers externos (tests, scripts); en caliente
    el panel la saltea.
    """
    with _conexion_directa(timeout=10) as conn:
        cur = conn.execute(
            "SELECT id, telefono, accion, nota, actor, fecha "
            "FROM panel_acciones WHERE telefono = %s "
            "ORDER BY fecha DESC LIMIT %s",
            (telefono, limite),
        )
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


# === Pausar bot per lead (take-over humano, iter 1 oct-2026) ================
#
# Sentinel para "pausa indefinida": fecha muy en el futuro. Permite usar
# siempre la misma columna TIMESTAMPTZ y el mismo guard (`> NOW()`) tanto
# para pausas por N horas como para pausas indefinidas, sin agregar una
# columna booleana extra.
_PAUSA_INDEFINIDA_SENTINEL = "2999-01-01 00:00:00+00"


def pausar_bot(telefono: str, horas: int | None = None,
               autor: str = "asesor") -> None:
    """Pausa el bot para `telefono` durante `horas` (o indefinido si None).

    Si el contacto no existe, lo inserta (misma lógica que `set_no_contactar`:
    algún día un asesor querrá pausar a alguien que no está en `contactos` —
    p. ej. porque escribió por su cuenta).

    Nota: `autor` se acepta y propaga a `eventos_contacto` cuando ese hook se
    conecta (feature timeline). Se registra sólo si contacto existe y la
    función `registrar_evento` está disponible — por ahora se deja como
    extensión futura (lazy import en el commit del timeline).
    """
    with _conexion_directa(timeout=10) as conn:
        if horas is None:
            conn.execute(
                "INSERT INTO contactos (telefono, bot_pausado_hasta) "
                "VALUES (%s, %s::timestamptz) "
                "ON CONFLICT (telefono) DO UPDATE SET "
                "  bot_pausado_hasta = EXCLUDED.bot_pausado_hasta",
                (telefono, _PAUSA_INDEFINIDA_SENTINEL),
            )
        else:
            conn.execute(
                "INSERT INTO contactos (telefono, bot_pausado_hasta) "
                "VALUES (%s, NOW() + make_interval(hours => %s)) "
                "ON CONFLICT (telefono) DO UPDATE SET "
                "  bot_pausado_hasta = NOW() + make_interval(hours => %s)",
                (telefono, int(horas), int(horas)),
            )
    # Hook de timeline: el commit `feat(panel): timeline unificado` conecta
    # este helper para que las pausas aparezcan en el historial del lead.
    try:
        detalle = {"horas": horas} if horas is not None else {"indefinido": True}
        registrar_evento_por_telefono(
            telefono, "bot_pausado", detalle, autor=autor)
    except NameError:
        pass


def reactivar_bot(telefono: str, autor: str = "asesor") -> None:
    """Reactiva el bot para `telefono`. Si no estaba pausado, es un no-op."""
    with _conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE contactos SET bot_pausado_hasta = NULL "
            "WHERE telefono = %s",
            (telefono,),
        )
    try:
        registrar_evento_por_telefono(telefono, "bot_reactivado", {}, autor=autor)
    except NameError:
        pass


def bot_esta_pausado(telefono: str) -> bool:
    """True si el bot está pausado AHORA para `telefono`.

    No lanza: si la DB falla devuelve False (fail-open, igual que
    `esta_bloqueado` — una pausa fallida no debe romper el flujo del bot).
    """
    try:
        with _conexion() as conn:
            fila = conn.execute(
                "SELECT bot_pausado_hasta > NOW() FROM contactos "
                "WHERE telefono = %s",
                (telefono,),
            ).fetchone()
        return bool(fila and fila[0])
    except Exception as exc:
        log.warning("[bot_esta_pausado] no se pudo consultar (%s): %s",
                    telefono, exc)
        return False


def bot_pausa_info(telefono: str) -> dict:
    """Devuelve info de la pausa de un lead: {pausado: bool, hasta:
    datetime|None, indefinida: bool}. Útil para la UI del detalle.
    """
    try:
        with _conexion_directa(timeout=5) as conn:
            fila = conn.execute(
                "SELECT bot_pausado_hasta, bot_pausado_hasta > NOW() "
                "FROM contactos WHERE telefono = %s",
                (telefono,),
            ).fetchone()
    except Exception as exc:
        log.warning("[bot_pausa_info] fallo (%s): %s", telefono, exc)
        return {"pausado": False, "hasta": None, "indefinida": False}
    if not fila:
        return {"pausado": False, "hasta": None, "indefinida": False}
    hasta, pausado = fila[0], bool(fila[1])
    indefinida = False
    if hasta is not None:
        try:
            # Si está después del año 2900 es nuestro sentinel.
            indefinida = hasta.year >= 2900
        except Exception:
            indefinida = False
    return {"pausado": pausado, "hasta": hasta, "indefinida": indefinida}


# === Notas internas sobre el lead (iter 1 oct-2026) =========================

def agregar_nota(contacto_id: int, texto: str,
                 autor: str = "asesor") -> int:
    """Inserta una nota interna sobre el contacto. Devuelve el id de la nota.

    `autor` se guarda tal cual venga (sin fallback vacío) y también en el
    hook de timeline, que se conecta en el commit de "timeline unificado".
    """
    autor_final = autor or "asesor"
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "INSERT INTO notas_contacto (contacto_id, texto, autor) "
            "VALUES (%s, %s, %s) RETURNING id",
            (contacto_id, texto, autor_final),
        ).fetchone()
        nota_id = fila[0] if fila else None
    # Hook de timeline (opcional; se activa cuando `registrar_evento`
    # existe en este módulo).
    try:
        detalle = {"texto_corto": (texto or "")[:80]}
        registrar_evento(contacto_id, "nota_agregada", detalle, autor=autor_final)
    except NameError:
        pass
    return nota_id


def listar_notas(contacto_id: int) -> list[dict]:
    """Lista las notas internas de un contacto, más recientes primero."""
    with _conexion_directa(timeout=10) as conn:
        cur = conn.execute(
            "SELECT id, contacto_id, texto, autor, created_at "
            "FROM notas_contacto WHERE contacto_id = %s "
            "ORDER BY created_at DESC",
            (contacto_id,),
        )
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def borrar_nota(nota_id: int) -> None:
    """Borra una nota por id. No lanza si no existe."""
    with _conexion_directa(timeout=10) as conn:
        conn.execute("DELETE FROM notas_contacto WHERE id = %s", (nota_id,))


# === Marcar leído / no leído (iter 1 oct-2026) ==============================
#
# `contactos.visto_at` guarda la última vez que un asesor abrió el detalle
# del lead. Un lead está "no leído" cuando su visto_at es NULL (nunca lo
# miramos) o es anterior a la última actividad del lead. La "última
# actividad" la miramos contra el GREATEST de:
#   - sesiones.ultima_actividad (sesión del bot)
#   - MAX(fecha) sobre mensajes del teléfono con direccion='in'
# Esto evita que una ida del asesor "lea" un lead que luego recibió más
# mensajes del cliente — hay que volverlo a abrir para que vuelva a leído.

def marcar_visto(contacto_id: int) -> None:
    """Marca el contacto como visto AHORA (leído). Idempotente."""
    try:
        with _conexion_directa(timeout=5) as conn:
            conn.execute(
                "UPDATE contactos SET visto_at = NOW() WHERE id = %s",
                (contacto_id,),
            )
    except Exception as exc:
        log.warning("[marcar_visto] fallo (%s): %s", contacto_id, exc)


def marcar_no_visto(contacto_id: int) -> None:
    """Marca el contacto como no visto (visto_at = NULL)."""
    with _conexion_directa(timeout=5) as conn:
        conn.execute(
            "UPDATE contactos SET visto_at = NULL WHERE id = %s",
            (contacto_id,),
        )


def esta_no_leido(contacto_id: int) -> bool:
    """True si el contacto está "no leído": visto_at es NULL o es anterior
    a la última actividad (sesión o último IN).
    """
    try:
        with _conexion_directa(timeout=5) as conn:
            fila = conn.execute(
                """
                SELECT
                  c.visto_at,
                  GREATEST(
                    COALESCE(s.ultima_actividad, 'epoch'::timestamptz),
                    COALESCE((SELECT MAX(fecha) FROM mensajes
                              WHERE telefono = c.telefono AND direccion = 'in'),
                             'epoch'::timestamptz)
                  ) AS ultima
                FROM contactos c
                LEFT JOIN sesiones s ON s.telefono = c.telefono
                WHERE c.id = %s
                """,
                (contacto_id,),
            ).fetchone()
    except Exception as exc:
        log.warning("[esta_no_leido] fallo (%s): %s", contacto_id, exc)
        return False
    if not fila:
        return False
    visto, ultima = fila[0], fila[1]
    if not ultima:
        return False
    return (visto is None) or (visto < ultima)


# === Timeline unificado del lead (iter 1 oct-2026) ==========================
#
# `eventos_contacto` guarda cualquier evento de workflow (cambio de bucket,
# nota agregada, bot pausado/reactivado, no_contactar marcado, Sureti
# enviado, formulario, llamada, template de remarketing,
# requiere_humano_marcado). El timeline del panel los mezcla con los
# mensajes (tabla `mensajes`) para armar una línea cronológica única.
#
# `registrar_evento` nunca lanza: un evento perdido no debe romper la
# acción principal del caller.

def registrar_evento(contacto_id: int, tipo: str,
                     detalle: dict | None = None,
                     autor: str = "sistema") -> None:
    """Registra un evento en `eventos_contacto`."""
    if not contacto_id or not tipo:
        return
    try:
        with _conexion_directa(timeout=5) as conn:
            conn.execute(
                "INSERT INTO eventos_contacto "
                "(contacto_id, tipo, detalle, autor) "
                "VALUES (%s, %s, %s::jsonb, %s)",
                (contacto_id, tipo[:50],
                 json.dumps(detalle or {}, default=str), autor or "sistema"),
            )
    except Exception as exc:
        log.warning("[registrar_evento] no se pudo registrar %s/%s: %s",
                    tipo, contacto_id, exc)


def registrar_evento_por_telefono(telefono: str, tipo: str,
                                   detalle: dict | None = None,
                                   autor: str = "sistema") -> None:
    """Variante que resuelve `contacto_id` desde el telefono. Útil para
    callers que no cargan el contacto (bot, webhook_worker). Si el contacto
    no existe, el evento se descarta silenciosamente — no inventamos
    contactos desde el bot."""
    try:
        with _conexion_directa(timeout=5) as conn:
            fila = conn.execute(
                "SELECT id FROM contactos WHERE telefono = %s", (telefono,)
            ).fetchone()
            if not fila:
                return
            conn.execute(
                "INSERT INTO eventos_contacto "
                "(contacto_id, tipo, detalle, autor) "
                "VALUES (%s, %s, %s::jsonb, %s)",
                (fila[0], tipo[:50],
                 json.dumps(detalle or {}, default=str), autor or "sistema"),
            )
    except Exception as exc:
        log.warning("[registrar_evento_por_telefono] fallo %s/%s: %s",
                    tipo, telefono, exc)


def listar_eventos(contacto_id: int, limit: int = 100) -> list[dict]:
    """Lista los eventos del contacto, más recientes primero."""
    with _conexion_directa(timeout=10) as conn:
        cur = conn.execute(
            "SELECT id, contacto_id, tipo, detalle, autor, created_at "
            "FROM eventos_contacto WHERE contacto_id = %s "
            "ORDER BY created_at DESC LIMIT %s",
            (contacto_id, int(limit)),
        )
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def listar_timeline(contacto_id: int, limit: int = 100) -> list[dict]:
    """Mezcla mensajes (de `mensajes`) + eventos (de `eventos_contacto`)
    para armar la línea de tiempo unificada del lead, más reciente primero.

    Cada item lleva: `kind` ('mensaje' | 'evento'), `cuando`, y campos
    específicos según el kind. El template se encarga de renderizar.
    """
    with _conexion_directa(timeout=10) as conn:
        tel_row = conn.execute(
            "SELECT telefono FROM contactos WHERE id = %s", (contacto_id,)
        ).fetchone()
        telefono = tel_row[0] if tel_row else None

        items = []
        if telefono:
            cur = conn.execute(
                "SELECT id, fecha, direccion, tipo, resumen "
                "FROM mensajes WHERE telefono = %s "
                "ORDER BY fecha DESC LIMIT %s",
                (telefono, int(limit)),
            )
            cols = [c.name for c in cur.description]
            for r in cur.fetchall():
                m = dict(zip(cols, r))
                items.append({
                    "kind": "mensaje",
                    "cuando": m.get("fecha"),
                    "direccion": m.get("direccion"),
                    "tipo": m.get("tipo"),
                    "resumen": m.get("resumen"),
                    "id": m.get("id"),
                })

        cur = conn.execute(
            "SELECT id, tipo, detalle, autor, created_at "
            "FROM eventos_contacto WHERE contacto_id = %s "
            "ORDER BY created_at DESC LIMIT %s",
            (contacto_id, int(limit)),
        )
        cols = [c.name for c in cur.description]
        for r in cur.fetchall():
            e = dict(zip(cols, r))
            items.append({
                "kind": "evento",
                "cuando": e.get("created_at"),
                "tipo": e.get("tipo"),
                "detalle": e.get("detalle") or {},
                "autor": e.get("autor"),
                "id": e.get("id"),
            })

    # Ordenar por fecha desc, defendiéndose de None (datetime.min aware).
    from datetime import datetime as _dt, timezone as _tz
    _min = _dt.min.replace(tzinfo=_tz.utc)
    items.sort(key=lambda x: x["cuando"] or _min, reverse=True)
    return items[:limit]


# === SLA timers / alertas de inactividad (iter 1 oct-2026) ==================
#
# Reglas SLA aplicadas en vivo en la query del listado (`panel_lista`):
#   nuevo              > 48h → danger ; > 12h → warning
#   contactado         > 72h → warning (lead no respondió)
#   enviar_formulario  > 24h → warning
#   enviar_a_sureti    > 48h → warning
#   recontactar        > 7d  → warning
#   no_contactar       → ok (terminal, nunca alerta)
#
# El bucket se calcula desde Python (`panel.bucket_de`) usando flags que
# necesitan JOIN con `mensajes`, así que acá devolvemos un helper que
# recibe bucket + cuando (datetime) y devuelve 'ok' / 'warning' / 'danger'.

def sla_level(bucket: str, cuando) -> str:
    """Devuelve 'ok' | 'warning' | 'danger' según antigüedad y bucket.

    `cuando` es la última actividad relevante del lead (típicamente
    `COALESCE(sesiones.ultima_actividad, contactos.fecha_contacto,
    contactos.fecha_scraping)`).
    """
    from datetime import datetime, timezone as _tz
    if not bucket or bucket == "no_contactar":
        return "ok"
    if not cuando:
        return "ok"
    ahora = datetime.now(_tz.utc)
    try:
        delta = ahora - cuando
    except TypeError:
        delta = ahora - cuando.replace(tzinfo=_tz.utc)
    horas = delta.total_seconds() / 3600.0
    if bucket == "nuevo":
        if horas > 48:
            return "danger"
        if horas > 12:
            return "warning"
    elif bucket == "contactado":
        if horas > 72:
            return "warning"
    elif bucket == "enviar_formulario":
        if horas > 24:
            return "warning"
    elif bucket == "enviar_a_sureti":
        if horas > 48:
            return "warning"
    elif bucket == "recontactar":
        if horas > 24 * 7:
            return "warning"
    return "ok"


def sla_tooltip(bucket: str, cuando) -> str:
    """Texto corto para el tooltip del indicador SLA. Describe cuánto
    tiempo lleva el lead en su bucket (ej. "Nuevo hace 60h sin
    movimiento").
    """
    from datetime import datetime, timezone as _tz
    if not cuando:
        return "Sin actividad registrada"
    try:
        delta = datetime.now(_tz.utc) - cuando
    except TypeError:
        delta = datetime.now(_tz.utc) - cuando.replace(tzinfo=_tz.utc)
    seg = int(delta.total_seconds())
    if seg < 0:
        hace = "hace unos segundos"
    elif seg < 3600:
        hace = f"hace {seg // 60} min"
    elif seg < 86400:
        hace = f"hace {seg // 3600}h"
    else:
        hace = f"hace {seg // 86400}d"
    etiqueta = {
        "nuevo": "Nuevo",
        "contactado": "Contactado",
        "respondio": "Respondió",
        "enviar_formulario": "Enviar formulario",
        "enviar_a_sureti": "Enviar a Sureti",
        "recontactar": "Recontactar",
        "no_contactar": "No contactar",
    }.get(bucket or "", "Lead")
    return f"{etiqueta} {hace} sin movimiento"


# === KPIs del dashboard home (iter 2 oct-2026) ================================
#
# Grupo cerrado de 6 cifras + sus deltas, pensadas para la strip de tiles del
# home. Un sólo roundtrip a Postgres (CTE + 6 scalars) → sin N+1.
#
# Deltas: cada métrica semanal se compara contra la semana ISO anterior; las
# mensuales contra el mes natural anterior. Si no se puede calcular el delta
# (p. ej. no hay base), se devuelve ``None`` y la UI muestra "—".

def _pct_change(actual, previo):
    """Delta en porcentaje (int redondeado) o None si no computable."""
    try:
        actual = float(actual or 0)
        previo = float(previo or 0)
    except (TypeError, ValueError):
        return None
    if previo <= 0:
        # Sin base previa: no hay con qué comparar. Si el actual > 0 lo
        # mostramos como "nuevo" en el UI; acá devolvemos None para que
        # el template decida (ej. mostrar '—' o 'nuevo').
        return None
    return int(round((actual - previo) * 100.0 / previo))


def kpis_dashboard() -> dict:
    """Devuelve las 6 KPIs del dashboard home + deltas.

    Claves:
      leads_activos               (int) — contactos no opt-out
      nuevos_semana               (int) — fecha_scraping ISO-semana actual
      respondidos_semana          (int) — distinct telefono con IN ISO-semana actual
      sureti_mes                  (int) — eventos sureti_enviado del mes actual
      pct_conversion              (float|None) — sureti_mes / nuevos_mes (0..1)
      requieren_atencion          (int) — contactos con sla != 'ok' (calc en python)

      *_delta                     (int|None) — % de cambio vs. periodo anterior.

    Nunca lanza; en caso de error devuelve el dict con las 6 cifras en 0 y
    todos los deltas en None, de modo que el template puede renderear sin
    tener que condicionar la ausencia de la clave.
    """
    # Fallback defaults — se usan si cualquiera de las queries revienta.
    out: dict = {
        "leads_activos": 0, "leads_activos_delta": None,
        "nuevos_semana": 0, "nuevos_delta": None,
        "respondidos_semana": 0, "respondidos_delta": None,
        "sureti_mes": 0, "sureti_delta": None,
        "pct_conversion": None, "pct_conversion_delta": None,
        "requieren_atencion": 0, "requieren_atencion_delta": None,
    }
    try:
        with _conexion_directa(timeout=10) as conn:
            # Semana ISO empieza lunes. date_trunc('week', NOW()) devuelve
            # el lunes de la semana actual a las 00:00 (zona del server).
            # Para "esta semana" filtramos fecha >= lunes_actual, para
            # "semana pasada" entre lunes_pasado y lunes_actual.
            def _scalar(sql, params=()):
                row = conn.execute(sql, params).fetchone()
                return (row[0] if row else 0) or 0

            # 1) Leads activos.
            out["leads_activos"] = _scalar(
                "SELECT COUNT(*) FROM contactos WHERE no_contactar = FALSE"
            )
            # Delta: comparar con snapshot "hace una semana" aproximado via
            # fecha_scraping (los activos de hace >=7d no_contactar=false).
            # Es una aproximación — mejor que nada para el UI.
            activos_prev = _scalar(
                "SELECT COUNT(*) FROM contactos "
                "WHERE no_contactar = FALSE "
                "  AND fecha_scraping < date_trunc('week', NOW())"
            )
            out["leads_activos_delta"] = _pct_change(
                out["leads_activos"], activos_prev
            )

            # 2) Nuevos esta semana (vs la semana pasada).
            out["nuevos_semana"] = _scalar(
                "SELECT COUNT(*) FROM contactos "
                "WHERE fecha_scraping >= date_trunc('week', NOW())"
            )
            nuevos_prev = _scalar(
                "SELECT COUNT(*) FROM contactos "
                "WHERE fecha_scraping >= date_trunc('week', NOW() "
                "       - INTERVAL '7 days') "
                "  AND fecha_scraping <  date_trunc('week', NOW())"
            )
            out["nuevos_delta"] = _pct_change(out["nuevos_semana"], nuevos_prev)

            # 3) Respondidos esta semana (distinct contacto por tel con IN).
            out["respondidos_semana"] = _scalar(
                "SELECT COUNT(DISTINCT telefono) FROM mensajes "
                "WHERE direccion = 'in' "
                "  AND fecha >= date_trunc('week', NOW())"
            )
            resp_prev = _scalar(
                "SELECT COUNT(DISTINCT telefono) FROM mensajes "
                "WHERE direccion = 'in' "
                "  AND fecha >= date_trunc('week', NOW() - INTERVAL '7 days') "
                "  AND fecha <  date_trunc('week', NOW())"
            )
            out["respondidos_delta"] = _pct_change(
                out["respondidos_semana"], resp_prev
            )

            # 4) Sureti este mes (via eventos_contacto tipo sureti_enviado).
            out["sureti_mes"] = _scalar(
                "SELECT COUNT(*) FROM eventos_contacto "
                "WHERE tipo = 'sureti_enviado' "
                "  AND created_at >= date_trunc('month', NOW())"
            )
            sureti_prev = _scalar(
                "SELECT COUNT(*) FROM eventos_contacto "
                "WHERE tipo = 'sureti_enviado' "
                "  AND created_at >= date_trunc('month', NOW() "
                "       - INTERVAL '1 month') "
                "  AND created_at <  date_trunc('month', NOW())"
            )
            out["sureti_delta"] = _pct_change(out["sureti_mes"], sureti_prev)

            # 5) % Conversión = sureti_mes / nuevos_mes.
            nuevos_mes = _scalar(
                "SELECT COUNT(*) FROM contactos "
                "WHERE fecha_scraping >= date_trunc('month', NOW())"
            )
            if nuevos_mes > 0:
                out["pct_conversion"] = round(
                    out["sureti_mes"] / float(nuevos_mes), 3
                )
            # Delta vs mes anterior
            nuevos_mes_prev = _scalar(
                "SELECT COUNT(*) FROM contactos "
                "WHERE fecha_scraping >= date_trunc('month', NOW() "
                "       - INTERVAL '1 month') "
                "  AND fecha_scraping <  date_trunc('month', NOW())"
            )
            if nuevos_mes_prev > 0 and out["pct_conversion"] is not None:
                pct_prev = sureti_prev / float(nuevos_mes_prev)
                # Delta aquí es diferencia en PUNTOS porcentuales × 100,
                # para que el UI pueda mostrar p. ej. "+3 pp". Lo
                # exponemos como int.
                out["pct_conversion_delta"] = int(
                    round((out["pct_conversion"] - pct_prev) * 100.0)
                )

            # 6) Requieren atención: SLA != 'ok'. Lo calculamos en Python
            #    porque sla_level() depende de reglas por bucket que viven
            #    acá; replicarlas en SQL duplicaría la lógica.
            filas_sla = conn.execute(
                """
                SELECT c.no_contactar, c.contactado, c.fecha_contacto,
                       c.fecha_scraping,
                       c.resultado_contacto, c.resultado_contacto_por,
                       s.ultima_actividad,
                       EXISTS (
                         SELECT 1 FROM mensajes m
                         WHERE m.telefono = c.telefono AND m.direccion = 'in'
                       ) AS tiene_in
                FROM contactos c
                LEFT JOIN sesiones s ON s.telefono = c.telefono
                WHERE c.no_contactar = FALSE
                LIMIT 5000
                """
            ).fetchall()
            n_atencion = 0
            for (no_cont, contactado, fecha_c, fecha_s, rc, rc_por,
                 ultima_sesion, tiene_in) in filas_sla:
                # Deriva bucket igual que panel.bucket_de pero inline/
                # mini. Las acciones humanas (rc_por not null) priman.
                rc = rc or ""
                if rc_por and rc in ("broker", "no_interesa"):
                    bucket = "no_contactar"
                elif rc_por and rc == "recontactar":
                    bucket = "recontactar"
                elif rc_por and rc in ("sureti", "enviar_a_sureti",
                                       "entregado"):
                    bucket = "enviar_a_sureti"
                elif rc_por and rc in ("enviar_formulario", "flow"):
                    bucket = "enviar_formulario"
                elif rc_por and rc == "contactado":
                    bucket = "contactado"
                elif tiene_in:
                    bucket = "respondio"
                elif contactado:
                    bucket = "contactado"
                else:
                    bucket = "nuevo"
                ultima = ultima_sesion or fecha_c or fecha_s
                if sla_level(bucket, ultima) != "ok":
                    n_atencion += 1
            out["requieren_atencion"] = n_atencion
            # Delta: no mantenemos histórico de SLA, así que queda None.
            out["requieren_atencion_delta"] = None
    except Exception as exc:  # noqa: BLE001
        log.warning("[kpis_dashboard] fallo: %s", exc)
    return out


# === Quick replies (iter 3 — oct-2026) ======================================
# Biblioteca de respuestas pre-escritas que el asesor inserta al responder
# manualmente a un lead. El texto puede contener variables entre llaves
# dobles ({{nombre}}, {{ciudad}}, {{portal}}, {{avaluo}}, {{estrato}},
# {{bucket}}) que `interpolar_variables` reemplaza desde los datos del
# contacto. Si una variable no tiene valor se usa un fallback suave (ej.
# "amigo" para nombre, "tu ciudad" para ciudad) o se omite elegantemente.

def listar_quick_replies() -> list[dict]:
    """Lista todas las quick replies, ordenadas por shortcut asc."""
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT id, shortcut, titulo, texto, autor, "
                "       created_at, updated_at "
                "FROM quick_replies ORDER BY shortcut ASC"
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_quick_replies] fallo: %s", exc)
        return []


def obtener_quick_reply(id: int) -> dict | None:
    """Devuelve una quick reply por id, o None si no existe."""
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT id, shortcut, titulo, texto, autor, "
                "       created_at, updated_at "
                "FROM quick_replies WHERE id = %s",
                (id,),
            )
            cols = [c.name for c in cur.description]
            fila = cur.fetchone()
            return dict(zip(cols, fila)) if fila else None
    except Exception as exc:
        log.warning("[obtener_quick_reply] fallo (%s): %s", id, exc)
        return None


def agregar_quick_reply(shortcut: str, titulo: str, texto: str,
                        autor: str = "asesor") -> int:
    """Crea una quick reply nueva. Devuelve el id."""
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "INSERT INTO quick_replies (shortcut, titulo, texto, autor) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (
                (shortcut or "").strip()[:50],
                (titulo or "").strip()[:200],
                texto or "",
                autor or "asesor",
            ),
        ).fetchone()
        return fila[0] if fila else None


def actualizar_quick_reply(id: int, shortcut: str, titulo: str,
                           texto: str) -> None:
    """Actualiza una quick reply existente. No lanza si no existe."""
    with _conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE quick_replies "
            "SET shortcut = %s, titulo = %s, texto = %s, updated_at = NOW() "
            "WHERE id = %s",
            (
                (shortcut or "").strip()[:50],
                (titulo or "").strip()[:200],
                texto or "",
                id,
            ),
        )


def borrar_quick_reply(id: int) -> None:
    """Borra una quick reply por id. No lanza si no existe."""
    with _conexion_directa(timeout=10) as conn:
        conn.execute("DELETE FROM quick_replies WHERE id = %s", (id,))


# Fallbacks suaves por variable: cuando el contacto NO tiene valor, la
# interpolación usa el fallback (sin dejar `{{xxx}}` suelto). Se pueden
# dejar vacíos para "omitir sin reemplazo" — en ese caso usamos el string
# vacío y el texto queda sin la mención.
_QR_FALLBACKS = {
    "nombre": "amigo",
    "ciudad": "tu ciudad",
    "portal": "",
    "avaluo": "",
    "estrato": "",
    "bucket": "",
}

# Labels humanos para los buckets (usados sólo acá para interpolar
# {{bucket}}). Se mantienen en sincronía con `BUCKETS_LABELS` de panel.py.
_QR_BUCKETS_LABEL = {
    "nuevo": "nuevo",
    "contactado": "contactado",
    "respondio": "respondió",
    "enviar_formulario": "enviar formulario",
    "enviar_a_sureti": "enviar a sureti",
    "recontactar": "recontactar",
    "no_contactar": "no contactar",
}


def _formatear_avaluo(precio) -> str:
    """Devuelve el precio en millones de forma legible, ej. '450 millones'.
    Si no se puede, devuelve "" (y el fallback de la variable aplica)."""
    try:
        n = int(precio)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n >= 1_000_000:
        m = n // 1_000_000
        return f"{m} millones"
    return str(n)


def interpolar_variables(texto: str, contacto: dict | None) -> str:
    """Reemplaza variables {{xxx}} con datos del contacto.

    Soporta: {{nombre}}, {{ciudad}}, {{portal}}, {{avaluo}}, {{estrato}},
    {{bucket}}. Si una variable no tiene valor, usa un fallback suave
    (ver `_QR_FALLBACKS`); si el fallback es vacío, elimina la variable
    y los espacios colgantes alrededor para que el texto no quede
    descosido.
    """
    import re as _re
    if not texto:
        return ""
    c = contacto or {}

    # Pre-calcular cada variable.
    valores = {}
    valores["nombre"] = (c.get("nombre") or "").strip() or _QR_FALLBACKS["nombre"]
    valores["ciudad"] = (c.get("ciudad") or "").strip() or _QR_FALLBACKS["ciudad"]
    valores["portal"] = (c.get("portal") or "").strip() or _QR_FALLBACKS["portal"]
    valores["avaluo"] = (
        _formatear_avaluo(c.get("precio_publicado"))
        or _QR_FALLBACKS["avaluo"]
    )
    estrato_raw = c.get("estrato")
    if estrato_raw is not None and estrato_raw != "":
        valores["estrato"] = str(estrato_raw).strip()
    else:
        valores["estrato"] = _QR_FALLBACKS["estrato"]
    bucket_raw = (c.get("bucket") or "").strip()
    valores["bucket"] = (
        _QR_BUCKETS_LABEL.get(bucket_raw, bucket_raw)
        if bucket_raw
        else _QR_FALLBACKS["bucket"]
    )

    def _reemplazar(match):
        var = match.group(1).strip().lower()
        return valores.get(var, match.group(0))

    out = _re.sub(r"\{\{\s*(\w+)\s*\}\}", _reemplazar, texto)

    # Si quedan variables con fallback vacío (="") dejaron un hueco con
    # espacios dobles o espacios al final de línea. Normalizamos.
    out = _re.sub(r"[ \t]{2,}", " ", out)
    out = _re.sub(r"[ \t]+(?=\n)", "", out)
    out = _re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()

# === Iter 5 (oct-2026) ======================================================
# Feature 1: Next step / próxima acción por lead
# Feature 2: Reminders / recordatorios
# Feature 3: Mensajes programados
# Feature 4: Broadcasts filtrados
# Feature 5: Vistas guardadas
# Feature 6: Analytics por template
# Reusa estilo: _conexion_directa (bypass pool), fail-silent en reads.

from datetime import date as _date, datetime as _dt


def set_next_step(contacto_id: int, texto: str,
                  fecha=None, autor: str = "asesor") -> None:
    """Setea next_step_texto y next_step_fecha. Si texto vacío → clear.

    `fecha` puede ser date, datetime o string ISO. Si None, se guarda NULL.
    """
    if contacto_id is None:
        return
    if not (texto or "").strip():
        return clear_next_step(contacto_id, autor=autor)
    texto_final = texto.strip()[:4000]
    fecha_final = None
    if isinstance(fecha, (_dt, _date)):
        fecha_final = fecha
    elif isinstance(fecha, str) and fecha.strip():
        fecha_final = fecha.strip()[:10]
    with _conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE contactos SET next_step_texto = %s, next_step_fecha = %s, "
            "next_step_at = NOW() WHERE id = %s",
            (texto_final, fecha_final, contacto_id),
        )
    try:
        registrar_evento(
            contacto_id, "next_step_actualizado",
            {"texto": texto_final[:200],
             "fecha": str(fecha_final) if fecha_final else None},
            autor=autor,
        )
    except Exception:
        pass


def clear_next_step(contacto_id: int, autor: str = "asesor") -> None:
    if contacto_id is None:
        return
    with _conexion_directa(timeout=10) as conn:
        conn.execute(
            "UPDATE contactos SET next_step_texto = NULL, next_step_fecha = NULL, "
            "next_step_at = NOW() WHERE id = %s",
            (contacto_id,),
        )
    try:
        registrar_evento(
            contacto_id, "next_step_actualizado",
            {"cleared": True}, autor=autor,
        )
    except Exception:
        pass


def next_step_estado(fecha) -> str | None:
    """'ok' | 'vence_hoy' | 'vencido' | None (sin fecha o sin texto)."""
    if not fecha:
        return None
    try:
        hoy = _dt.now().date()
        if isinstance(fecha, _dt):
            f = fecha.date()
        elif isinstance(fecha, _date):
            f = fecha
        else:
            f = _dt.fromisoformat(str(fecha)).date()
    except Exception:
        return None
    if f < hoy:
        return "vencido"
    if f == hoy:
        return "vence_hoy"
    return "ok"


# --- Reminders --------------------------------------------------------------

def crear_reminder(contacto_id: int, texto: str, disparar_at,
                   autor: str = "asesor") -> int | None:
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "INSERT INTO reminders (contacto_id, texto, disparar_at, autor) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (contacto_id, (texto or "")[:4000], disparar_at,
             autor or "asesor"),
        ).fetchone()
        rid = fila[0] if fila else None
    try:
        registrar_evento(
            contacto_id, "reminder_creado",
            {"reminder_id": rid, "texto": (texto or "")[:120],
             "disparar_at": str(disparar_at)},
            autor=autor,
        )
    except Exception:
        pass
    return rid


def cancelar_reminder(reminder_id: int, autor: str = "asesor") -> None:
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "UPDATE reminders SET estado = 'cancelado' "
            "WHERE id = %s AND estado = 'pendiente' RETURNING contacto_id",
            (reminder_id,),
        ).fetchone()
    if fila:
        try:
            registrar_evento(fila[0], "reminder_cancelado",
                             {"reminder_id": reminder_id}, autor=autor)
        except Exception:
            pass


def listar_reminders_pendientes_contacto(contacto_id: int) -> list[dict]:
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT id, contacto_id, texto, disparar_at, estado, autor, "
                "       created_at "
                "FROM reminders WHERE contacto_id = %s AND estado = 'pendiente' "
                "ORDER BY disparar_at ASC",
                (contacto_id,),
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_reminders] fallo (%s): %s", contacto_id, exc)
        return []


def listar_reminders_para_disparar() -> list[dict]:
    """Reminders con estado=pendiente y disparar_at <= NOW()."""
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT r.id, r.contacto_id, r.texto, r.disparar_at, r.autor, "
                "       c.telefono "
                "FROM reminders r "
                "JOIN contactos c ON c.id = r.contacto_id "
                "WHERE r.estado = 'pendiente' AND r.disparar_at <= NOW() "
                "ORDER BY r.disparar_at ASC LIMIT 500"
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_reminders_para_disparar] fallo: %s", exc)
        return []


def listar_reminders_proximos(horas: int = 24, limit: int = 20) -> list[dict]:
    """Reminders pendientes en las próximas N horas, con nombre/teléfono."""
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT r.id, r.contacto_id, r.texto, r.disparar_at, "
                "       c.telefono, c.nombre "
                "FROM reminders r JOIN contactos c ON c.id = r.contacto_id "
                "WHERE r.estado = 'pendiente' "
                "  AND r.disparar_at <= NOW() + make_interval(hours => %s) "
                "ORDER BY r.disparar_at ASC LIMIT %s",
                (int(horas), int(limit)),
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_reminders_proximos] fallo: %s", exc)
        return []


def marcar_reminder_disparado(reminder_id: int) -> dict | None:
    """Marca reminder como disparado y devuelve el reminder (dict)."""
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "UPDATE reminders SET estado = 'disparado', disparado_at = NOW() "
                "WHERE id = %s AND estado = 'pendiente' "
                "RETURNING id, contacto_id, texto, autor",
                (reminder_id,),
            )
            fila = cur.fetchone()
            cols = [c.name for c in cur.description] if cur.description else []
            return dict(zip(cols, fila)) if fila else None
    except Exception as exc:
        log.warning("[marcar_reminder_disparado] fallo (%s): %s",
                    reminder_id, exc)
        return None


def contactos_con_reminders_hoy() -> set:
    """Set de contacto_ids con al menos un reminder pendiente dentro
    del día de hoy. Usado para el badge ⏰ en la lista."""
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT DISTINCT contacto_id FROM reminders "
                "WHERE estado = 'pendiente' "
                "  AND disparar_at::date = CURRENT_DATE"
            )
            return {r[0] for r in cur.fetchall()}
    except Exception:
        return set()


# --- Mensajes programados ---------------------------------------------------

def programar_mensaje(contacto_id: int, template_name: str,
                      template_params: dict | None, enviar_at,
                      autor: str = "asesor") -> int | None:
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "INSERT INTO mensajes_programados "
            "(contacto_id, template_name, template_params, enviar_at, autor) "
            "VALUES (%s, %s, %s::jsonb, %s, %s) RETURNING id",
            (contacto_id, (template_name or "")[:100],
             json.dumps(template_params or {}, default=str),
             enviar_at, autor or "asesor"),
        ).fetchone()
        mid = fila[0] if fila else None
    try:
        registrar_evento(
            contacto_id, "mensaje_programado_creado",
            {"mensaje_programado_id": mid, "template_name": template_name,
             "enviar_at": str(enviar_at)},
            autor=autor,
        )
    except Exception:
        pass
    return mid


def cancelar_mensaje_programado(mp_id: int, autor: str = "asesor") -> None:
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "UPDATE mensajes_programados SET estado = 'cancelado' "
            "WHERE id = %s AND estado = 'pendiente' RETURNING contacto_id",
            (mp_id,),
        ).fetchone()
    if fila:
        try:
            registrar_evento(fila[0], "mensaje_programado_cancelado",
                             {"mensaje_programado_id": mp_id}, autor=autor)
        except Exception:
            pass


def listar_mensajes_programados_contacto(contacto_id: int) -> list[dict]:
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT id, contacto_id, template_name, template_params, "
                "       enviar_at, estado, enviado_at, error, autor, created_at "
                "FROM mensajes_programados WHERE contacto_id = %s "
                "ORDER BY enviar_at DESC",
                (contacto_id,),
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_mp_contacto] fallo (%s): %s", contacto_id, exc)
        return []


def listar_mensajes_programados_para_enviar() -> list[dict]:
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT mp.id, mp.contacto_id, mp.template_name, "
                "       mp.template_params, mp.enviar_at, c.telefono, c.nombre, "
                "       c.no_contactar "
                "FROM mensajes_programados mp "
                "JOIN contactos c ON c.id = mp.contacto_id "
                "WHERE mp.estado = 'pendiente' AND mp.enviar_at <= NOW() "
                "ORDER BY mp.enviar_at ASC LIMIT 200"
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_mp_para_enviar] fallo: %s", exc)
        return []


def listar_mensajes_programados_pendientes_global(limit: int = 200) -> list[dict]:
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT mp.id, mp.contacto_id, mp.template_name, "
                "       mp.template_params, mp.enviar_at, mp.estado, mp.autor, "
                "       mp.created_at, c.telefono, c.nombre "
                "FROM mensajes_programados mp "
                "JOIN contactos c ON c.id = mp.contacto_id "
                "WHERE mp.estado = 'pendiente' "
                "ORDER BY mp.enviar_at ASC LIMIT %s",
                (int(limit),),
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_mp_pendientes] fallo: %s", exc)
        return []


def marcar_mensaje_programado_enviado(mp_id: int) -> dict | None:
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "UPDATE mensajes_programados SET estado = 'enviado', "
                "enviado_at = NOW() WHERE id = %s AND estado = 'pendiente' "
                "RETURNING id, contacto_id, template_name",
                (mp_id,),
            )
            fila = cur.fetchone()
            cols = [c.name for c in cur.description] if cur.description else []
            return dict(zip(cols, fila)) if fila else None
    except Exception as exc:
        log.warning("[marcar_mp_enviado] fallo (%s): %s", mp_id, exc)
        return None


def marcar_mensaje_programado_fallido(mp_id: int, error: str) -> None:
    try:
        with _conexion_directa(timeout=5) as conn:
            conn.execute(
                "UPDATE mensajes_programados SET estado = 'fallido', "
                "enviado_at = NOW(), error = %s WHERE id = %s",
                ((error or "")[:4000], mp_id),
            )
    except Exception as exc:
        log.warning("[marcar_mp_fallido] fallo (%s): %s", mp_id, exc)


# --- Broadcasts -------------------------------------------------------------

def crear_broadcast(nombre: str, filtros: dict, template_name: str,
                    template_params: dict | None, total_destinatarios: int,
                    autor: str = "asesor") -> int | None:
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "INSERT INTO broadcasts "
            "(nombre, filtros, template_name, template_params, "
            " total_destinatarios, estado, autor) "
            "VALUES (%s, %s::jsonb, %s, %s::jsonb, %s, 'pendiente', %s) "
            "RETURNING id",
            ((nombre or "")[:200],
             json.dumps(filtros or {}, default=str),
             (template_name or "")[:100],
             json.dumps(template_params or {}, default=str),
             int(total_destinatarios or 0), autor or "asesor"),
        ).fetchone()
    return fila[0] if fila else None


def marcar_broadcast_estado(bid: int, estado: str,
                            total_enviados: int | None = None,
                            total_fallidos: int | None = None,
                            errores: list | None = None,
                            completed: bool = False) -> None:
    try:
        with _conexion_directa(timeout=10) as conn:
            conn.execute(
                "UPDATE broadcasts SET estado = %s, "
                "  total_enviados = COALESCE(%s, total_enviados), "
                "  total_fallidos = COALESCE(%s, total_fallidos), "
                "  errores = COALESCE(%s::jsonb, errores), "
                "  completed_at = CASE WHEN %s THEN NOW() ELSE completed_at END "
                "WHERE id = %s",
                (estado, total_enviados, total_fallidos,
                 json.dumps(errores) if errores is not None else None,
                 completed, bid),
            )
    except Exception as exc:
        log.warning("[marcar_broadcast] fallo (%s): %s", bid, exc)


def listar_broadcasts(limit: int = 100) -> list[dict]:
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT id, nombre, filtros, template_name, template_params, "
                "       total_destinatarios, total_enviados, total_fallidos, "
                "       estado, autor, created_at, completed_at "
                "FROM broadcasts ORDER BY created_at DESC LIMIT %s",
                (int(limit),),
            )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_broadcasts] fallo: %s", exc)
        return []


def obtener_broadcast(bid: int) -> dict | None:
    try:
        with _conexion_directa(timeout=5) as conn:
            cur = conn.execute(
                "SELECT id, nombre, filtros, template_name, template_params, "
                "       total_destinatarios, total_enviados, total_fallidos, "
                "       estado, errores, autor, created_at, completed_at "
                "FROM broadcasts WHERE id = %s",
                (bid,),
            )
            fila = cur.fetchone()
            cols = [c.name for c in cur.description] if cur.description else []
            return dict(zip(cols, fila)) if fila else None
    except Exception:
        return None


def ya_recibio_template_en_24h(contacto_id: int, template_name: str) -> bool:
    """Chequea si al contacto ya se le mandó este template en las últimas 24h,
    sea por broadcast, scheduled msg o remarketing manual. Usa eventos de
    timeline (`template_remarketing_enviado`, `broadcast_enviado`,
    `mensaje_programado_enviado`)."""
    try:
        with _conexion_directa(timeout=5) as conn:
            fila = conn.execute(
                "SELECT 1 FROM eventos_contacto "
                "WHERE contacto_id = %s "
                "  AND tipo IN ('template_remarketing_enviado', "
                "               'broadcast_enviado', "
                "               'mensaje_programado_enviado') "
                "  AND detalle->>'template_name' = %s "
                "  AND created_at >= NOW() - INTERVAL '24 hours' "
                "LIMIT 1",
                (contacto_id, template_name),
            ).fetchone()
        return bool(fila)
    except Exception:
        return False


# --- Vistas guardadas -------------------------------------------------------

def guardar_vista(nombre: str, ruta: str, query_params: dict,
                  autor: str = "asesor") -> int | None:
    with _conexion_directa(timeout=10) as conn:
        fila = conn.execute(
            "INSERT INTO vistas_guardadas (nombre, ruta, query_params, autor) "
            "VALUES (%s, %s, %s::jsonb, %s) RETURNING id",
            ((nombre or "")[:100], (ruta or "")[:50],
             json.dumps(query_params or {}, default=str),
             autor or "asesor"),
        ).fetchone()
    return fila[0] if fila else None


def listar_vistas(ruta: str | None = None) -> list[dict]:
    try:
        with _conexion_directa(timeout=5) as conn:
            if ruta:
                cur = conn.execute(
                    "SELECT id, nombre, ruta, query_params, autor, created_at "
                    "FROM vistas_guardadas WHERE ruta = %s "
                    "ORDER BY nombre ASC",
                    (ruta,),
                )
            else:
                cur = conn.execute(
                    "SELECT id, nombre, ruta, query_params, autor, created_at "
                    "FROM vistas_guardadas ORDER BY ruta, nombre"
                )
            cols = [c.name for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        log.warning("[listar_vistas] fallo: %s", exc)
        return []


def borrar_vista(vista_id: int) -> None:
    with _conexion_directa(timeout=10) as conn:
        conn.execute("DELETE FROM vistas_guardadas WHERE id = %s", (vista_id,))


# --- Analytics por template -------------------------------------------------

def analytics_templates(desde=None, hasta=None) -> list[dict]:
    """Métricas por template de WhatsApp enviado.

    Para cada evento `template_remarketing_enviado` (o
    `mensaje_programado_enviado` / `broadcast_enviado`), cuenta mensajes IN
    del mismo teléfono dentro de las 48h siguientes al envío → "respondió".
    Agrupa por template_name.

    `desde` / `hasta`: date|datetime|None (filtran por `created_at` del evento).
    """
    try:
        where_extra = []
        params: list = []
        if desde:
            where_extra.append("e.created_at >= %s")
            params.append(desde)
        if hasta:
            where_extra.append("e.created_at < %s")
            params.append(hasta)
        where_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""

        sql = f"""
            WITH envios AS (
              SELECT e.detalle->>'template_name' AS template_name,
                     c.telefono AS telefono,
                     e.created_at AS sent_at
              FROM eventos_contacto e
              JOIN contactos c ON c.id = e.contacto_id
              WHERE e.tipo IN ('template_remarketing_enviado',
                               'mensaje_programado_enviado',
                               'broadcast_enviado')
                AND (e.detalle->>'template_name') IS NOT NULL
                {where_sql}
            ),
            respondidos AS (
              SELECT en.template_name, en.telefono, en.sent_at,
                     EXISTS (
                       SELECT 1 FROM mensajes m
                       WHERE m.telefono = en.telefono
                         AND m.direccion = 'in'
                         AND m.fecha > en.sent_at
                         AND m.fecha <= en.sent_at + INTERVAL '48 hours'
                     ) AS respondio
              FROM envios en
            )
            SELECT template_name,
                   COUNT(*) AS total_enviados,
                   SUM(CASE WHEN respondio THEN 1 ELSE 0 END) AS respondieron_48h,
                   MAX(sent_at) AS ultimo_envio_at
            FROM respondidos
            GROUP BY template_name
            ORDER BY total_enviados DESC
        """
        with _conexion_directa(timeout=15) as conn:
            cur = conn.execute(sql, params)
            cols = [c.name for c in cur.description]
            out = []
            for r in cur.fetchall():
                d = dict(zip(cols, r))
                tot = int(d.get("total_enviados") or 0)
                resp = int(d.get("respondieron_48h") or 0)
                d["tasa_respuesta_pct"] = (
                    round(resp * 100.0 / tot, 1) if tot > 0 else 0.0
                )
                out.append(d)
            return out
    except Exception as exc:
        log.warning("[analytics_templates] fallo: %s", exc)
        return []
