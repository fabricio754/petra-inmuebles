"""schema.sql corre en cada deploy de prod: no puede recrear datos de ejemplo.
El seed de los conjuntos 1001/2530 recreaba "Prados 1" aunque se borrara
desde el panel. Ahora vive en app/evals_e2e/seed_ci.sql (solo CI)."""
import re
from pathlib import Path
from petra_comun import db as _db_comun

RAIZ = Path(__file__).resolve().parents[1]
SCHEMA = Path(_db_comun.SCHEMA_PATH).read_text(encoding="utf-8")


def _inserts(tabla):
    """Sentencias INSERT INTO <tabla> ... hasta el ';' que las cierra."""
    return re.findall(rf"INSERT\s+INTO\s+(?:qr\.)?{tabla}\b.*?;", SCHEMA,
                      flags=re.IGNORECASE | re.DOTALL)


def test_schema_no_inserta_inmuebles_seed():
    assert not [s for s in _inserts("inmuebles_visitante") if "'seed'" in s]


def test_schema_no_recrea_conjuntos_1001_2530():
    for s in _inserts("conjuntos_visitante"):
        assert "'1001'" not in s and "'2530'" not in s


def test_seed_quedo_solo_para_ci():
    ci = (RAIZ / "app" / "evals_e2e" / "seed_ci.sql").read_text(encoding="utf-8")
    assert "'2530'" in ci and "'seed'" in ci
    flujo = (RAIZ / ".github" / "workflows" / "evals-e2e.yml").read_text(encoding="utf-8")
    assert "app/evals_e2e/seed_ci.sql" in flujo
    # Nada del código de la app la carga (no debe correr en prod).
    for py in (RAIZ / "app").rglob("*.py"):
        assert "seed_ci.sql" not in py.read_text(encoding="utf-8", errors="ignore"), py
