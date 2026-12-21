"""Alias: el código vive en la librería petra-comun (migraciones)."""
import sys

from petra_comun import migraciones as _m

sys.modules[__name__] = _m
