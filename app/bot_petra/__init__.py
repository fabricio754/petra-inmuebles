"""
app/bot_petra — placeholder.

Destino final: lógica del Bot Petra (el bot principal de propietarios).
Hoy vive mezclada entre:
- app/petra_core.py — registro propietario, flujo /petra
- app/petra_router.py — ruteo de mensajes entrantes
- app/petra_match.py — match propietario/visitante
- app/petra.py — rutas públicas
- app/petra_wa.py — integración WhatsApp
- app/petra_agents/ — agentes específicos (inscripción, etc.)
- partes de app/petra_panel.py que son del bot (no del panel admin)

Plan: moverlo gradualmente acá dejando re-exports.

Bot Petra actual:
- Número principal: +573001278631 (deprecado) y +573001301331 (nuevo).
- NUNCA tocar sin OK explícito de Fabricio.
- No incluirlo en whitelists ni tests.

Hoy este módulo no se carga en app.server.
"""
