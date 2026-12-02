"""Alias legacy → `app.propietarios.server` (plan de separación, fase 0, 0.6).

Este nombre apunta al MISMO módulo (sys.modules), así que monkeypatch y
estado compartido siguen funcionando. Código nuevo: importar desde
`app.propietarios`.
"""
import sys

from app.propietarios import server as _m

sys.modules[__name__] = _m
