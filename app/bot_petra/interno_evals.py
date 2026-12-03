"""API interna del bot QR: evals (Fase 2.20).

Los evals ejecutan código del bot (agentes, router), así que corren aquí y el
panel solo pide el resultado. Antes el panel importaba `app.evals.runner` y
`app.evals_e2e.runner` (excepción en `.importlinter`).
"""
import contextlib
import io
import json
import logging
import traceback

from flask import Blueprint, jsonify, request

from app.interno import VERSION, requiere_token

log = logging.getLogger("petra")

petra_evals_bp = Blueprint("petra_evals_interno", __name__,
                           url_prefix=f"/interno/{VERSION}")


def _casos(golden_dir):
    casos = []
    for p in sorted(golden_dir.glob("*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            casos.append({"file": p.name, "name": data.get("name"),
                          "fase": data.get("fase"),
                          "turnos": len(data.get("turnos") or [])})
        except Exception as e:
            casos.append({"file": p.name, "error": str(e)[:120]})
    return casos


@petra_evals_bp.get("/evals/casos")
@requiere_token
def evals_casos():
    from app.evals.runner import GOLDEN_DIR
    return jsonify({"ok": True, "casos": _casos(GOLDEN_DIR)})


@petra_evals_bp.post("/evals/correr")
@requiere_token
def evals_correr():
    """Corre el golden set (LLM real). Devuelve resultados + log."""
    from app.evals.runner import GOLDEN_DIR, _correr_caso
    buffer = io.StringIO()
    resultados = []
    with contextlib.redirect_stdout(buffer):
        for p in sorted(GOLDEN_DIR.glob("*.json")):
            try:
                ok, nombre, errs = _correr_caso(p)
                resultados.append({"file": p.name, "name": nombre,
                                   "ok": ok, "errors": errs})
            except Exception as e:
                resultados.append({"file": p.name, "name": p.stem, "ok": False,
                                   "errors": [f"excepcion: {type(e).__name__}: {str(e)[:200]}"]})
    return jsonify({"ok": True, "casos": _casos(GOLDEN_DIR),
                    "resultados": resultados,
                    "pasaron": sum(1 for r in resultados if r["ok"]),
                    "total": len(resultados), "log": buffer.getvalue()})


@petra_evals_bp.post("/evals-e2e/correr")
@requiere_token
def evals_e2e_correr():
    """Goldens end-to-end contra la DB (teléfonos +99999* que se limpian).
    Body: {"name": opcional, "baseline": bool}."""
    from app.evals_e2e import runner
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()
    goldens = runner._listar()
    if name:
        goldens = [p for p in goldens if p.name == name or p.stem == name]
    if not goldens:
        return jsonify({"ok": False, "error": "sin_goldens"}), 404
    resultados, failed = [], 0
    for p in goldens:
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok, res = runner.run_golden(p, verbose=True)
            res["log"] = buf.getvalue()
            resultados.append(res)
            failed += 0 if ok else 1
        except Exception as e:
            resultados.append({"name": p.stem, "ok": False, "errores_total": 1,
                               "exception": f"{type(e).__name__}: {e}",
                               "traceback": traceback.format_exc()})
            failed += 1
    if d.get("baseline"):
        try:
            with open(runner.BASELINE_FILE, "w") as f:
                json.dump(resultados, f, indent=2, ensure_ascii=False, default=str)
        except Exception:
            log.exception("[evals-e2e] no pude guardar baseline")
    cuerpo = {"total": len(goldens), "ok": len(goldens) - failed,
              "failed": failed, "resultados": resultados}
    # default=str: los resultados pueden traer fechas.
    return (json.dumps(cuerpo, ensure_ascii=False, default=str), 200,
            {"Content-Type": "application/json"})
