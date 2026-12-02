"""Alias legacy → `app.propietarios.scheduler` (plan de separación, fase 0, 0.6).

Este nombre apunta al MISMO módulo (sys.modules), así que monkeypatch y
estado compartido siguen funcionando. Código nuevo: importar desde
`app.propietarios`.
"""
import sys

from app.propietarios import scheduler as _m

sys.modules[__name__] = _m
