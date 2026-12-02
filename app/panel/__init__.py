"""
app/panel — placeholder.

Destino final: todo lo del panel admin (/panel/petra/*) migrado acá.
Hoy vive en app/petra_panel.py (~11.5k líneas, un solo Blueprint).

Plan de extracción incremental (un PR por pedazo):
- flags/ — feature flags DB-driven (_flag, _flags_cache_bust, /flags).
- deploys/ — pantalla de deploys y aprobación con PIN.
- broadcasts/ — envíos masivos y templates.
- staging_whitelist/ — a eliminar (staging murió).
- agentes/ — gestión de agentes/anunciantes.
- conjuntos/ — gestión de conjuntos residenciales.

Cada extracción debe:
1. Re-exportar lo movido desde petra_panel.py para no romper imports.
2. Mantener todas las rutas con el mismo url_prefix (/panel/petra).
3. Pasar pytest + evals + probar la ruta migrada en el panel real.

Hoy este módulo no se carga en app.server.

Primer pedazo extraído:
- app/panel/flags.py — feature flags DB-driven (antes en petra_panel.py).
"""

from app.panel.flags import flag, cache_bust  # noqa: F401
