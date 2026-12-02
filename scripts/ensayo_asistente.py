"""Ensayo del asistente de borradores sobre conversaciones pasadas.

Reproduce las conversaciones de Kapso en orden cronológico dentro de una
base Postgres DE PRUEBA. Cada vez que Fabricio respondió a mano a un
propietario, le pide al asistente el borrador que habría propuesto en ese
momento (solo con la historia anterior) y lo compara con lo que Fabricio
envió de verdad. Con --aprender, también corre el aprendizaje de la guía
como lo haría en producción (solo en la base de prueba).

No envía ningún WhatsApp. Usa Claude de verdad.

Uso:
  python scripts/ensayo_asistente.py \
      --mensajes mensajes.json --datos datos.json \
      --db postgresql://postgres@/t?host=/tmp&port=55432 \
      --salida ensayo.md [--aprender] [--max 30]

Clave: variable PETRA_ENSAYO_ANTHROPIC_KEY (una clave dedicada con límite
de gasto; no la de producción).

mensajes.json: filas de `mensajes` (id, telefono, direccion, tipo, resumen,
payload, fecha, wa_msg_id) de las conversaciones de Kapso.
datos.json: {"conjuntos": [...], "inmuebles": [...], "contactos": [...]}.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg  # noqa: E402

from app import asistente as A  # noqa: E402
from app import db as _db  # noqa: E402


def _cliente_ensayo():
    from anthropic import Anthropic
    key = (os.environ.get("PETRA_ENSAYO_ANTHROPIC_KEY") or "").strip()
    if not key:
        sys.exit("Falta PETRA_ENSAYO_ANTHROPIC_KEY")
    # base_url explícita: el entorno puede traer otra en ANTHROPIC_BASE_URL.
    return Anthropic(api_key=key, base_url="https://api.anthropic.com")


def _preparar_db(url, datos):
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with psycopg.connect(url) as c:
        c.execute("CREATE TABLE IF NOT EXISTS contactos (telefono varchar(150))")
        c.execute(open(os.path.join(raiz, "app", "schema.sql"), encoding="utf-8").read())
        from app import migraciones
        migraciones.aplicar(c)
    with psycopg.connect(url) as c:
        for t in ("mensajes", "propietarios.asistente_borradores",
                  "propietarios.asistente_guia",
                  "inmuebles_visitante", "petra_contactos"):
            c.execute(f"DELETE FROM {t}")
        for cj in datos.get("conjuntos") or []:
            # schema.sql siembra conjuntos de ejemplo: liberar el código.
            c.execute("DELETE FROM conjuntos_visitante WHERE codigo=%s AND id<>%s",
                      (cj["codigo"], cj["id"]))
            c.execute("INSERT INTO conjuntos_visitante (id, codigo, nombre, ciudad) "
                      "VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET "
                      "nombre=EXCLUDED.nombre, ciudad=EXCLUDED.ciudad",
                      (cj["id"], cj["codigo"], cj["nombre"], cj.get("ciudad")))
        for i in datos.get("inmuebles") or []:
            c.execute("INSERT INTO inmuebles_visitante (conjunto_id, tipo, nro, operacion, "
                      "precio, m2, activo, propietario_telefono) "
                      "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                      (i["conjunto_id"], i["tipo"], i["nro"], i["operacion"],
                       i["precio"] or 0, i.get("m2"), i["activo"], i["propietario_telefono"]))
        for p in datos.get("contactos") or []:
            c.execute("INSERT INTO petra_contactos (telefono, nombre) VALUES (%s,%s) "
                      "ON CONFLICT DO NOTHING", (p["telefono"], p["nombre"]))


def _insertar(conn, r):
    conn.execute(
        "INSERT INTO mensajes (id, telefono, direccion, tipo, resumen, payload, fecha, wa_msg_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (r["id"], r["telefono"], r["direccion"], r["tipo"], r["resumen"],
         json.dumps(r["payload"]), r["fecha"], r.get("wa_msg_id")))


def _es_de_fabricio(r):
    return (r["direccion"] == "OUT"
            and ((r["payload"] or {}).get("message", {}).get("kapso", {}) or {}).get("origin")
            == "business_app"
            and r["tipo"] in ("kapso_text", "kapso_image", "kapso_audio"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mensajes", required=True)
    ap.add_argument("--datos", required=True)
    ap.add_argument("--db", required=True)
    ap.add_argument("--salida", required=True)
    ap.add_argument("--aprender", action="store_true")
    ap.add_argument("--max", type=int, default=30)
    args = ap.parse_args()

    filas = sorted(json.load(open(args.mensajes, encoding="utf-8")),
                   key=lambda r: (r["fecha"], r["id"]))
    datos = json.load(open(args.datos, encoding="utf-8"))
    cli = _cliente_ensayo()
    A._cliente = lambda: cli
    _db._conexion_directa = lambda timeout=10: psycopg.connect(args.db)
    _preparar_db(args.db, datos)

    revocados = {((r["payload"] or {}).get("message", {}).get("revoke") or {})
                 .get("original_message_id") for r in filas}
    casos, costo_total = [], 0.0
    pendientes = {}     # telefono -> [textos IN desde la última respuesta]
    respondiendo = {}   # telefono -> caso abierto (se juntan respuestas seguidas)

    with psycopg.connect(args.db) as conn:
        A.guia_vigente(conn)
        conn.commit()
        for r in filas:
            tel = r["telefono"]
            if r["tipo"] == "kapso_revoke" or r.get("wa_msg_id") in revocados:
                _insertar(conn, r)
                conn.commit()
                continue
            txt = A.texto_de(r["tipo"], r["resumen"], r["payload"])
            if r["direccion"] == "IN":
                respondiendo.pop(tel, None)
                if A.es_entrada_relevante(r["tipo"], txt):
                    pendientes.setdefault(tel, []).append(txt)
            elif _es_de_fabricio(r):
                if tel in respondiendo:
                    respondiendo[tel]["real"].append(txt)
                elif pendientes.get(tel) and len(casos) < args.max:
                    entrada = "\n".join(pendientes.pop(tel))
                    try:
                        res, usage, gv = A.redactar(conn, tel, entrada)
                        costo = A.costo_usd(usage)
                    except Exception as e:  # noqa: BLE001
                        res, costo, gv = {"accion": "error", "texto": str(e)[:300],
                                          "motivo": ""}, 0.0, None
                    conn.rollback()
                    costo_total += costo
                    caso = {"telefono": tel[-4:], "entrada": entrada, "guia": gv,
                            "accion": res["accion"], "borrador": res["texto"],
                            "motivo": res.get("motivo", ""), "real": [txt],
                            "costo": costo}
                    casos.append(caso)
                    respondiendo[tel] = caso
                    print(f"[{len(casos)}] …{tel[-4:]} {res['accion']} ${costo:.3f}", flush=True)
                else:
                    pendientes.pop(tel, None)
            _insertar(conn, r)
            conn.commit()

        # Aprendizaje (al final de cada caso, en orden), solo en la base de prueba.
        if args.aprender:
            for caso in casos:
                real = "\n\n".join(caso["real"])
                caso["similitud"] = A.similitud(caso["borrador"], real) if caso["accion"] == "borrador" else 0.0
                if caso["accion"] == "error" or caso["similitud"] >= A.SIMILITUD_SIN_CAMBIOS:
                    continue
                tel_full = next(r["telefono"] for r in filas if r["telefono"].endswith(caso["telefono"]))
                propuesta = (caso["borrador"] if caso["accion"] == "borrador"
                             else f"(No redactó borrador; le preguntó a Fabricio: {caso['borrador']})")
                try:
                    cambio, costo = A.aprender(conn, tel_full, propuesta, real)
                    conn.commit()
                except Exception as e:  # noqa: BLE001
                    cambio, costo = f"(error: {str(e)[:200]})", 0.0
                    conn.rollback()
                caso["aprendio"] = cambio
                costo_total += costo
                print(f"  aprendizaje …{caso['telefono']}: {cambio or '—'}", flush=True)
            guia_final = A.guia_vigente(conn)

    for caso in casos:
        caso.setdefault("similitud", A.similitud(caso["borrador"], "\n\n".join(caso["real"]))
                        if caso["accion"] == "borrador" else 0.0)

    # Informe
    out = [f"# Ensayo del asistente — {len(casos)} casos, ~US${costo_total:.2f}\n"]
    for n, c in enumerate(casos, 1):
        out.append(f"## {n}. …{c['telefono']} · {c['accion']} · similitud {c['similitud']:.2f}")
        out.append("**Propietario:**\n" + c["entrada"])
        out.append(f"**Asistente ({c['accion']}):**\n" + (c["borrador"] or f"(vacío) — {c['motivo']}"))
        out.append("**Fabricio envió:**\n" + "\n\n".join(c["real"]))
        if c.get("aprendio"):
            out.append(f"**Aprendió:** {c['aprendio']}")
        out.append("")
    if args.aprender:
        out.append(f"# Guía al final (versión {guia_final[0]})\n\n{guia_final[1]}")
    open(args.salida, "w", encoding="utf-8").write("\n\n".join(out))
    json.dump(casos, open(args.salida + ".json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"Listo: {args.salida} · {len(casos)} casos · ~US${costo_total:.2f}")


if __name__ == "__main__":
    main()
