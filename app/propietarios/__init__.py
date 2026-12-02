"""Servicio PROPIETARIOS (número Petra vía Kapso) — `petra-propietarios-prod`.

- server.py      entry point Flask (webhook Kapso, media, privacidad).
- scheduler.py   3 crons (bienvenidas, pipeline inmuebles, asistente).
- petra_kapso.py integración Kapso (webhook, plantillas, envíos).
- asistente.py   borradores LLM para el operador.

No importa nada del bot QR ni del panel (contrato en .importlinter).
Los nombres viejos (app.petra_kapso, app.asistente, ...) son alias.
"""
