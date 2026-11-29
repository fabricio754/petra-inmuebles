"""Tests del asistente de borradores (app/asistente.py).

- Funciones puras: siempre corren.
- Flujo completo contra Postgres: solo si TEST_DATABASE_URL apunta a una
  base de pruebas con app/schema.sql aplicado. Claude y Kapso se simulan;
  nada sale a la red.
"""
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import asistente as A

OP = "573166951021"
PROP = "573001112233"


# ---------------------------------------------------------------------------
# Funciones puras
# ---------------------------------------------------------------------------

def test_es_operador(monkeypatch):
    monkeypatch.delenv("ASISTENTE_OPERADOR_TEL", raising=False)
    assert A.es_operador("573166951021")
    assert A.es_operador("+57 316 695 1021")
    assert not A.es_operador("573001301331")
    assert not A.es_operador("")


def test_texto_de_audio_usa_transcripcion_de_kapso():
    p = {"message": {"type": "audio", "kapso": {"transcript": {"text": "hola, ¿cuánto cobran?"}}}}
    assert A.texto_de("kapso_audio", "Audio attached…", p) == "(audio) hola, ¿cuánto cobran?"
    assert A.texto_de("kapso_audio", "", {"message": {}}) == "(audio sin transcripción)"


def test_texto_de_texto_imagen_boton():
    assert A.texto_de("kapso_text", "x", {"message": {"text": {"body": "Hola"}}}) == "Hola"
    assert A.texto_de("kapso_image", "", {"message": {"image": {"caption": "mi apto"}}}) == "[imagen] mi apto"
    assert A.texto_de("kapso_button", "", {"message": {"button": {"text": "Ver mi publicación"}}}) == "Ver mi publicación"


def test_entradas_relevantes():
    assert not A.es_entrada_relevante("kapso_button", "Ver mi publicación")
    assert not A.es_entrada_relevante("kapso_reaction", "[reaction]")
    assert not A.es_entrada_relevante("kapso_text", "   ")
    assert A.es_entrada_relevante("kapso_text", "¿Quién les dio mi número?")
    assert A.es_entrada_relevante("kapso_audio", "(audio) hola")


def test_similitud():
    assert A.similitud("Ok vale, muchas gracias.", "ok vale muchas gracias") >= 0.95
    assert A.similitud("Hola, soy Fabricio", "El QR está en la portería") < 0.5
    assert A.similitud("", "") == 1.0


def test_botones():
    b = A.botones_para(7, "borrador")
    assert [t for _i, t in b] == ["Otra versión", "Más corto", "No responder"]
    assert all(len(t) <= 20 for _i, t in b)
    assert b[0][0] == "asis:otra:7"
    assert [t for _i, t in A.botones_para(7, "pregunta")] == ["No responder"]


def test_leer_mensaje_operador():
    assert A._leer_mensaje_operador(
        {"type": "interactive", "interactive": {"button_reply": {"id": "asis:no:3"}}}
    ) == ("boton", "asis:no:3", None)
    assert A._leer_mensaje_operador(
        {"type": "text", "text": {"body": " deshaz "}, "context": {"id": "wamid.X"}}
    ) == ("texto", "deshaz", "wamid.X")
    assert A._leer_mensaje_operador(
        {"type": "audio", "kapso": {"transcript": {"text": "más formal"}}}
    )[:2] == ("texto", "más formal")
    assert A._leer_mensaje_operador({"type": "audio", "kapso": {}})[0] == "audio_sin_texto"


def test_leer_comando_ignorar():
    assert A.leer_comando_ignorar("ignora 3009990000") == (True, "573009990000")
    assert A.leer_comando_ignorar("Ignora a +57 300 999 0000") == (True, "573009990000")
    assert A.leer_comando_ignorar("deja de ignorar 300 999 0000") == (False, "573009990000")
    assert A.leer_comando_ignorar("no ignores 573009990000") == (False, "573009990000")
    assert A.leer_comando_ignorar("ignora el mensaje anterior") is None
    assert A.leer_comando_ignorar("dile que lo ignore") is None
    assert A.leer_comando_ignorar("ignora 123") is None


def test_respuesta_trivial():
    assert A.es_respuesta_trivial("Vale")
    assert A.es_respuesta_trivial("Con gusto")
    assert A.es_respuesta_trivial("Perfecto Milena, gracias")
    assert not A.es_respuesta_trivial("Sí señora. Tenemos oficina en Chía")
    assert not A.es_respuesta_trivial("Cl. 11 #6A-56")


GUIA_MINI = """# Quién es Petra
- Instalamos un QR en la portería.
- No tenemos oficina física.

# Nunca
- Nunca prometas precios.
"""


def test_aplicar_operaciones_por_partes():
    nueva, det = A.aplicar_operaciones(GUIA_MINI, [
        {"tipo": "reemplazar", "seccion": "", "texto_anterior": "No tenemos oficina física.",
         "texto_nuevo": "Tenemos oficina en Chía."},
        {"tipo": "agregar", "seccion": "Quién es Petra", "texto_anterior": "",
         "texto_nuevo": "Hay una representante en cada conjunto."},
        {"tipo": "agregar", "seccion": "Tono", "texto_anterior": "",
         "texto_nuevo": "Escribe corto."},
        {"tipo": "quitar", "seccion": "", "texto_anterior": "- Nunca prometas precios.",
         "texto_nuevo": ""},
        {"tipo": "reemplazar", "seccion": "", "texto_anterior": "Viñeta que no existe",
         "texto_nuevo": "x"},
    ])
    assert nueva == ("# Quién es Petra\n"
                     "- Instalamos un QR en la portería.\n"
                     "- Tenemos oficina en Chía.\n"
                     "- Hay una representante en cada conjunto.\n"
                     "\n"
                     "# Nunca\n"
                     "\n"
                     "# Tono\n"
                     "- Escribe corto.\n")
    assert len(det) == 4 and det[0].startswith("✏️") and det[-1].startswith("➖")


def test_aplicar_operaciones_no_duplica():
    nueva, det = A.aplicar_operaciones(GUIA_MINI, [
        {"tipo": "agregar", "seccion": "Nunca", "texto_anterior": "",
         "texto_nuevo": "nunca prometas precios"}])
    assert nueva.strip() == GUIA_MINI.strip() and det == []


def test_costo():
    u = SimpleNamespace(input_tokens=1_000_000, output_tokens=0,
                        cache_read_input_tokens=0, cache_creation_input_tokens=0)
    assert A.costo_usd(u) == 4.0


# ---------------------------------------------------------------------------
# Flujo completo contra Postgres
# ---------------------------------------------------------------------------

DB = os.environ.get("TEST_DATABASE_URL")
pytestmark_db = pytest.mark.skipif(not DB, reason="sin TEST_DATABASE_URL")


class FakeKapso:
    def __init__(self):
        self.enviados = []
        self.n = 0

    def _ok(self):
        self.n += 1
        return {"ok": True, "message_id": f"wamid.FAKE{self.n}", "status": 200}

    def send_text(self, to, texto):
        self.enviados.append(("text", to, texto))
        return self._ok()

    def send_buttons(self, to, texto, botones):
        self.enviados.append(("buttons", to, texto, botones))
        return self._ok()

    def send_template(self, to, tpl, language="es_CO", **_):
        self.enviados.append(("template", to, tpl))
        return self._ok()


@pytest.fixture
def entorno(monkeypatch):
    import psycopg
    from app import db as _db
    from app import petra_kapso

    monkeypatch.setattr(_db, "_conexion_directa",
                        lambda timeout=10: psycopg.connect(DB))
    monkeypatch.setattr(A, "_activo", lambda: True)
    monkeypatch.delenv("MODO_STAGING", raising=False)
    monkeypatch.setenv("ASISTENTE_OPERADOR_TEL", OP)
    fk = FakeKapso()
    for n in ("send_text", "send_buttons", "send_template"):
        monkeypatch.setattr(petra_kapso, n, getattr(fk, n))

    llamadas = []
    respuestas = []

    def fake_claude(system, contenido, schema, max_tokens=8000, effort="medium"):
        llamadas.append({"system": system, "contenido": contenido, "schema": schema,
                         "effort": effort})
        usage = SimpleNamespace(input_tokens=1000, output_tokens=200,
                                cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return respuestas.pop(0), usage

    monkeypatch.setattr(A, "_llamar_claude", fake_claude)

    with psycopg.connect(DB) as c:
        c.execute("DELETE FROM mensajes")
        c.execute("DELETE FROM asistente_borradores")
        c.execute("DELETE FROM asistente_guia")
        c.execute("DELETE FROM asistente_ignorados")
        c.execute("DELETE FROM meta WHERE clave LIKE 'asistente_%'")
        # Activado hace 1 hora
        c.execute("INSERT INTO meta (clave, valor) VALUES ('asistente_desde', %s)",
                  ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),))

    def msg(tel, direc, tipo, texto, hace_seg, origin="cloud_api", wamid=None, extra=None):
        m = {"type": tipo.replace("kapso_", ""), "kapso": {"origin": origin}}
        if tipo == "kapso_text":
            m["text"] = {"body": texto}
        m.update(extra or {})
        with psycopg.connect(DB) as c:
            return c.execute(
                "INSERT INTO mensajes (telefono, direccion, tipo, resumen, payload, "
                "fecha, wa_msg_id) VALUES (%s,%s,%s,%s,%s, NOW() - make_interval(secs => %s), %s) "
                "RETURNING id",
                (tel, direc, tipo, texto, json.dumps({"message": m}), hace_seg, wamid)
            ).fetchone()[0]

    def q(sql, args=()):
        with psycopg.connect(DB) as c:
            return c.execute(sql, args).fetchall()

    return SimpleNamespace(kapso=fk, llamadas=llamadas, respuestas=respuestas,
                           msg=msg, q=q)


@pytestmark_db
def test_flujo_borrador_aprendizaje_y_deshacer(entorno):
    e = entorno
    # Ventana abierta: el operador escribió hace 1 h.
    e.msg(OP, "IN", "kapso_text", "hola", 3600)
    # Ejemplo previo: otra conversación respondida a mano.
    e.msg("573009998877", "IN", "kapso_text", "¿Qué es Petra?", 5000)
    e.msg("573009998877", "OUT", "kapso_text", "Hola buenas tardes. Soy Fabricio de Petra.",
          4900, origin="business_app")
    # Mensaje borrado: no debe aparecer como ejemplo.
    e.msg("573009998877", "OUT", "kapso_text", "nota interna borrada", 4800,
          origin="business_app", wamid="wamid.BORRADO")
    e.msg("573009998877", "OUT", "kapso_revoke", "[Revoke message]", 4790,
          origin="business_app",
          extra={"revoke": {"original_message_id": "wamid.BORRADO"}})

    # El propietario escribe dos mensajes (hace 100 s y 95 s).
    e.msg(PROP, "IN", "kapso_text", "Buenas tardes", 100)
    e.msg(PROP, "IN", "kapso_text", "¿Quién les dio mi número?", 95)

    e.respuestas.append({"accion": "borrador",
                         "texto": "Hola, lo tomamos del tablero del conjunto.",
                         "motivo": "pregunta frecuente"})
    A.tick()

    # Un borrador, enviado al operador: botones + texto del borrador.
    filas = e.q("SELECT id, estado, accion, borrador, entrada FROM asistente_borradores")
    assert len(filas) == 1
    bid, estado, accion, borrador, entrada = filas[0]
    assert estado == "enviado_operador" and accion == "borrador"
    assert "Buenas tardes" in entrada and "Quién les dio" in entrada
    tipos = [x[0] for x in e.kapso.enviados]
    assert tipos == ["buttons", "text"]
    assert all(x[1] == OP for x in e.kapso.enviados)       # solo al operador
    assert e.kapso.enviados[1][2] == borrador
    # Ejemplos: incluye lo escrito a mano, excluye lo borrado.
    ejemplos = e.llamadas[0]["system"][1]["text"]
    assert "Soy Fabricio de Petra" in ejemplos
    assert "nota interna borrada" not in ejemplos
    assert "Guía (versión" in e.llamadas[0]["system"][0]["text"]

    # Un segundo tick no repite el borrador.
    A.tick()
    assert len(e.q("SELECT id FROM asistente_borradores")) == 1

    # El operador pide "Más corto".
    e.respuestas.append({"accion": "borrador", "texto": "Del tablero del conjunto.",
                         "motivo": ""})
    A._procesar_mensaje_operador({"type": "interactive",
                                  "interactive": {"button_reply": {"id": f"asis:corto:{bid}"}}})
    filas = e.q("SELECT id, estado, version FROM asistente_borradores ORDER BY id")
    assert [f[1] for f in filas] == ["reemplazado", "enviado_operador"]
    assert filas[1][2] == 2
    assert "más corto" in e.llamadas[-1]["contenido"].lower()
    bid2 = filas[1][0]

    # Fabricio responde a mano algo distinto (hace 3 min → ya terminó).
    e.msg(PROP, "OUT", "kapso_text",
          "Hola buenas tardes. Soy Fabricio de Petra. Lo tomamos del tablero de "
          "arriendos y ventas. En Los Sauces la representante es la señora Diana.",
          180, origin="business_app")
    e.respuestas.append({"es_regla_general": True,
                         "cambio": "Menciono a la representante del conjunto",
                         "operaciones": [{"tipo": "agregar", "seccion": "Casos frecuentes",
                                          "texto_anterior": "",
                                          "texto_nuevo": "Mencionar a la representante."}]})
    A.tick()
    est, final, sim = e.q("SELECT estado, final_texto, similitud FROM asistente_borradores "
                          "WHERE id=%s", (bid2,))[0]
    assert est == "respondido" and "señora Diana" in final and float(sim) < 0.85
    guias = e.q("SELECT version, origen, deshecha FROM asistente_guia ORDER BY version")
    assert [g[1] for g in guias] == ["inicial", "aprendizaje"]
    assert "Aprendí algo" in e.kapso.enviados[-1][2]

    # "deshaz" vuelve a la guía inicial.
    A._procesar_mensaje_operador({"type": "text", "text": {"body": "deshaz"}})
    guias = e.q("SELECT origen, deshecha FROM asistente_guia ORDER BY version")
    assert guias == [("inicial", False), ("aprendizaje", True)]
    assert "olvidé" in e.kapso.enviados[-1][2]

    # "costo" responde el acumulado.
    A._procesar_mensaje_operador({"type": "text", "text": {"body": "costo"}})
    assert "Este mes: 2 borradores" in e.kapso.enviados[-1][2]

    # Nunca se le escribió a un propietario.
    assert all(x[1] == OP for x in e.kapso.enviados)


@pytestmark_db
def test_no_genera_si_ya_respondio_o_es_boton(entorno):
    e = entorno
    e.msg(OP, "IN", "kapso_text", "hola", 3600)
    # Propietario 1: Fabricio ya respondió.
    e.msg(PROP, "IN", "kapso_text", "Hola", 300)
    e.msg(PROP, "OUT", "kapso_text", "Vale", 200, origin="business_app")
    # Propietario 2: solo tocó "Ver mi publicación".
    e.msg("573004445566", "IN", "kapso_button", "Ver mi publicación", 200,
          extra={"button": {"text": "Ver mi publicación"}})
    # Propietario 3: escribió hace 30 s (todavía en espera).
    e.msg("573007778899", "IN", "kapso_text", "Hola", 30)
    # Mensajes de antes de la activación: se ignoran.
    e.msg("573001010101", "IN", "kapso_text", "viejo", 7200)
    A.tick()
    assert e.llamadas == []
    assert e.kapso.enviados == []
    filas = e.q("SELECT telefono, estado, accion FROM asistente_borradores ORDER BY id")
    # El "Vale" de Fabricio queda registrado como respuesta manual, pero es
    # trivial: no se gasta una consulta de aprendizaje.
    assert filas == [("573004445566", "ignorado", "ignorar"),
                     (PROP, "respondido", "manual")]


@pytestmark_db
def test_ventana_cerrada_espera_y_se_envia_al_reabrir(entorno, monkeypatch):
    e = entorno
    monkeypatch.setenv("ASISTENTE_TPL_REABRIR", "asistente_reabrir")
    e.msg(OP, "IN", "kapso_text", "hola", 26 * 3600)   # hace 26 h: ventana cerrada
    e.msg(PROP, "IN", "kapso_text", "¿Cuánto cobran?", 100)
    e.respuestas.append({"accion": "pregunta", "texto": "¿Qué tarifa le digo?",
                         "motivo": "falta dato"})
    A.tick()
    assert e.q("SELECT estado FROM asistente_borradores") == [("pendiente_ventana",)]
    assert e.kapso.enviados == [("template", OP, "asistente_reabrir")]
    A.tick()  # no repite la plantilla
    assert len(e.kapso.enviados) == 1

    # Toca el botón de la plantilla → llegan los pendientes.
    e.msg(OP, "IN", "kapso_button", "Ver borradores", 0)
    A._procesar_mensaje_operador({"type": "button", "button": {"text": "Ver borradores"}})
    assert e.q("SELECT estado FROM asistente_borradores") == [("enviado_operador",)]
    ultimo = e.kapso.enviados[-1]
    assert ultimo[0] == "buttons" and "¿Qué tarifa le digo?" in ultimo[2]
    assert [t for _i, t in ultimo[3]] == ["No responder"]

    # Responde la pregunta → borrador nuevo con su respuesta.
    e.respuestas.append({"accion": "borrador", "texto": "Le comparto la ficha.",
                         "motivo": ""})
    A._procesar_mensaje_operador({"type": "text", "text": {"body": "dile que le mando la ficha"}})
    assert "dile que le mando la ficha" in e.llamadas[-1]["contenido"]
    assert e.kapso.enviados[-1] == ("text", OP, "Le comparto la ficha.")


def test_webhook_kapso_rutea_operador_al_asistente(monkeypatch):
    """Un mensaje del operador al número de Petra va al asistente; uno de un
    propietario sigue el camino normal."""
    import threading
    from app import petra_kapso, db as _db

    monkeypatch.setenv("ASISTENTE_OPERADOR_TEL", OP)
    monkeypatch.setattr(_db, "log_mensaje", lambda *a, **k: None)
    llamados = []
    monkeypatch.setattr(A, "procesar_mensaje_operador", lambda m: llamados.append(m))

    class SyncThread:
        def __init__(self, target, args=(), daemon=None, **_):
            self.t, self.a = target, args

        def start(self):
            self.t(*self.a)

    monkeypatch.setattr(threading, "Thread", SyncThread)

    def payload(frm):
        return {"message": {"id": "wamid.1", "from": frm, "type": "text",
                            "text": {"body": "más corto"},
                            "kapso": {"direction": "inbound", "content": "más corto"}}}

    r = petra_kapso.procesar_webhook(payload(OP))
    assert r["accion"] == "asistente_operador" and len(llamados) == 1
    r = petra_kapso.procesar_webhook(payload(PROP))
    assert r["accion"] == "insert_in" and len(llamados) == 1


@pytestmark_db
def test_ignorar_numero(entorno):
    e = entorno
    MARCELA = "573009990000"
    e.msg(OP, "IN", "kapso_text", "hola", 3600)
    # Conversación que Fabricio inició a mano (caso atípico).
    e.msg(MARCELA, "OUT", "kapso_text", "Hola Marcela, frase atípica de administradora",
          5000, origin="business_app")
    # Ejemplo normal.
    e.msg("573009998877", "OUT", "kapso_text", "Soy Fabricio de Petra", 4900,
          origin="business_app")

    A._procesar_mensaje_operador({"type": "text", "text": {"body": "ignora 300 999 0000"}})
    assert e.q("SELECT telefono FROM asistente_ignorados") == [(MARCELA,)]
    assert "ignoro a +573009990000" in e.kapso.enviados[-1][2]

    # Marcela escribe → sin borrador. Otro propietario escribe → borrador sin ejemplo de Marcela.
    e.msg(MARCELA, "IN", "kapso_text", "¿Cuándo instalan el QR?", 100)
    e.msg(PROP, "IN", "kapso_text", "¿Qué es Petra?", 100)
    e.respuestas.append({"accion": "borrador", "texto": "Hola", "motivo": ""})
    A.tick()
    assert e.q("SELECT telefono FROM asistente_borradores") == [(PROP,)]
    ejemplos = e.llamadas[0]["system"][1]["text"]
    assert "Soy Fabricio de Petra" in ejemplos
    assert "atípica" not in ejemplos

    # Revertir.
    A._procesar_mensaje_operador({"type": "text", "text": {"body": "deja de ignorar 3009990000"}})
    assert e.q("SELECT telefono FROM asistente_ignorados") == []
    assert "vuelvo a tener en cuenta" in e.kapso.enviados[-1][2]


def test_webhook_kapso_operador_no_se_desvia_a_staging(monkeypatch):
    """El operador puede estar en la whitelist de staging: sus mensajes al
    número de Petra igual se procesan en prod (son órdenes al asistente).
    Los de cualquier otro número de la whitelist siguen yendo a staging."""
    from app import server, petra_kapso, staging_router

    monkeypatch.setenv("ASISTENTE_OPERADOR_TEL", OP)
    desviados, procesados = [], []
    monkeypatch.setattr(staging_router, "redirigir_a_staging_kapso",
                        lambda tel, p: desviados.append(tel) or True)
    monkeypatch.setattr(petra_kapso, "procesar_webhook",
                        lambda p: procesados.append(p["message"]["from"]) or {"ok": True})

    def body(frm):
        return {"message": {"from": frm, "type": "text", "text": {"body": "ignora 300 999 0000"},
                            "kapso": {"direction": "inbound"}}}

    c = server.app.test_client()
    assert c.post("/webhook/kapso", json=body(OP)).status_code == 200
    assert procesados == [OP] and desviados == []
    r = c.post("/webhook/kapso", json=body(PROP))
    assert r.get_json() == {"status": "forwarded-to-staging"}
    assert desviados == [PROP] and procesados == [OP]


@pytestmark_db
def test_aprende_de_respuesta_sin_borrador_y_con_historial(entorno):
    """Fabricio responde en segundos (sin borrador): igual se aprende el dato
    nuevo. El aprendizaje recibe los casos recientes para ver patrones."""
    e = entorno
    e.msg(OP, "IN", "kapso_text", "hola", 3600)
    # Caso anterior con borrador, ya respondido (para el historial).
    e.msg(PROP, "IN", "kapso_text", "Ya le mando los datos", 900)
    e.respuestas.append({"accion": "borrador",
                         "texto": "Perfecto, quedo atento. Recuerde enviarme la matrícula.",
                         "motivo": ""})
    A.tick()
    e.msg(PROP, "OUT", "kapso_text", "Perfecto, quedo atento", 700, origin="business_app")
    e.respuestas.append({"es_regla_general": False, "cambio": "", "operaciones": []})
    A.tick()
    assert e.q("SELECT accion, estado FROM asistente_borradores ORDER BY id") == [
        ("borrador", "respondido")]

    # Pregunta nueva y Fabricio responde en segundos: no hay borrador.
    e.msg(PROP, "IN", "kapso_text", "¿Ustedes tienen oficina?", 400)
    e.msg(PROP, "OUT", "kapso_text", "Sí señora. Tenemos oficina en Chía", 390,
          origin="business_app")
    e.msg(PROP, "OUT", "kapso_text", "Edificio Offices Center, Cl. 11 #6A-56", 380,
          origin="business_app")
    n_llamadas = len(e.llamadas)
    e.respuestas.append({"es_regla_general": True,
                         "cambio": "Tenemos oficina en Chía",
                         "operaciones": [{
                             "tipo": "reemplazar", "seccion": "",
                             "texto_anterior": "No tenemos oficina física (por ejemplo, no hay oficina en Zipaquirá).",
                             "texto_nuevo": "Tenemos oficina en Chía."}]})
    A.tick()
    # No generó borrador (ya había respondido); aprendió del texto manual.
    filas = e.q("SELECT accion, estado, final_texto FROM asistente_borradores ORDER BY id")
    assert [f[:2] for f in filas] == [("borrador", "respondido"), ("manual", "respondido")]
    assert "oficina en Chía" in filas[1][2] and "6A-56" in filas[1][2]
    assert len(e.llamadas) == n_llamadas + 1
    contenido = e.llamadas[-1]["contenido"]
    assert "No hubo borrador" in contenido
    assert "# Casos recientes" in contenido
    assert "Recuerde enviarme la matrícula" in contenido  # el caso anterior
    cambio, texto = e.q("SELECT cambio, texto FROM asistente_guia "
                        "ORDER BY version DESC LIMIT 1")[0]
    assert cambio == "Tenemos oficina en Chía"
    assert "- Tenemos oficina en Chía." in texto
    assert "No tenemos oficina física" not in texto
    assert "Petra solo cobra" in texto          # lo demás de la guía sigue intacto
    assert "Ahora: Tenemos oficina en Chía." in e.kapso.enviados[-1][2]
    assert "Aprendí algo" in e.kapso.enviados[-1][2]
    # Aprender usa esfuerzo alto; redactar, medio. Sin caché en los ejemplos.
    assert e.llamadas[-1]["effort"] == "high"
    assert e.llamadas[0]["effort"] == "medium"
    assert all("cache_control" not in b for b in e.llamadas[0]["system"])

    # Un tick más no repite el aprendizaje.
    A.tick()
    assert len(e.llamadas) == n_llamadas + 1
