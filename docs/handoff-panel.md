# Handoff — Panel admin (`petra-panel-prod`)

Documento de traspaso para un agente que toma **exclusivamente** el servicio
`petra-panel-prod` (panel admin `/panel/petra/*`). Leé primero `CLAUDE.md`
para las reglas de Fabricio y la arquitectura general; este doc completa
con lo específico del panel.

## Qué es este servicio

El panel administrativo web que Fabricio y el equipo usan para operar
Petra: ver inmuebles, agentes, difusiones, pipeline, métricas, togglear
feature flags, lanzar broadcasts, etc. Es **Flask puro con render
server-side** — no es SPA, no es static.

- **Entry point:** `app/panel_server.py:app` (71 líneas — importa `petra_panel_bp` y lo registra con `url_prefix="/panel/petra"`).
- **Start command (Render):** `gunicorn -w 1 --threads 16 --timeout 120 -b 0.0.0.0:$PORT app.panel_server:app`.
- **URL pública:** https://panel.soypetra.com (y https://petra-panel-prod.onrender.com).
- **Rama de deploy:** `main`, auto-deploy on commit.
- **Sin disco persistente.**
- **Sin scheduler** — el panel no corre crons (eso es del bot QR y del bot propietarios).

## Lo que **no** corre acá

- Ningún webhook de WhatsApp (ni Meta ni Kapso).
- Ningún cron del scheduler.
- Nada del bot QR (`app.server`) ni del bot propietarios (`app.propietarios_server`).

El panel solo lee/escribe DB y expone UI.

## Código — el monstruo

**`app/petra_panel.py` tiene 11,200 líneas y 168 rutas.** Todo el panel
vive ahí dentro de un único blueprint `petra_panel_bp`. Es el trabajo de
modularización pendiente más grande del repo.

Rutas por categoría (prefijo `/panel/petra`):

- `/v2/*` — UI principal moderna: inmuebles, agentes, conjuntos, buscadores, difusiones, pipeline, métricas, etc.
- `/flags` — toggles de feature flags (DB-driven, ver `app/panel/flags.py`).
- `/evals`, `/salud`, `/observabilidad`, `/tool-calls` — observabilidad y testing.
- `/_admin/*` — endpoints administrativos puntuales (enviar nudges, resetear agentes, correr evals).
- `/kapso/*`, `/v2/kapso*` — gestión de plantillas y números Kapso.
- `/pasos`, `/flow` — editor de flujos de conversación.
- `/media/<name>` — proxy de media.

## Arquitectura interna del panel

- **Blueprint único:** `petra_panel_bp` en `app/petra_panel.py`. Registrado en `app/panel_server.py` con `url_prefix="/panel/petra"`.
- **Templates:** renderizados con `render_template` (Jinja2). Carpeta `app/templates/` (compartida con bot QR).
- **Auth:** PIN via `PANEL_TOKEN` env var. El panel tiene su propia validación simple (ver el código).
- **DB:** mismo `app/db.py` y pool que los otros servicios → misma `petra-db-prod`.
- **Módulos extraídos** (ya modularizados, usar estos, no los del monolito):
  - `app/panel/flags.py` → feature flags (`flag()`, `cache_bust()`). Reemplaza el viejo `_flag` de `petra_panel.py`.
  - `app/panel/__init__.py` → punto de extensión futura.

### Modularización pendiente

El plan documentado en `CLAUDE.md`:

```
app/panel/
  flags/       ✅ ya existe
  deploys/     ← pendiente
  broadcasts/  ← pendiente
  agentes/     ← pendiente
  conjuntos/   ← pendiente
```

**Reglas al mover código** (de CLAUDE.md):
1. Un PR por pedazo. No big-bang refactors.
2. Re-exportar lo movido desde la ubicación vieja para no romper imports.
3. Mantener url_prefix de las rutas.
4. CI (pytest + evals) verde antes y después.
5. Probar la ruta migrada en el panel real antes de borrar la ubicación vieja.

## Integraciones externas

- **Postgres** `petra-db-prod` — compartida con los otros servicios. Cualquier `UPDATE/DELETE` del panel afecta a lo que ven los bots.
- **Meta WhatsApp Business API** — para gestión de templates desde `/v2/kapso/*` (usa `WA_TOKEN`, `WA_BUSINESS_ACCOUNT_ID`).
- **Kapso Platform API** — para crear/listar templates y leer conversaciones.
- **Anthropic API** — para evals y tool-calls visualizados en el panel.

## Env vars críticas

Del env group `petra-shared-secrets` (linkeado) + las propias:

- `DATABASE_URL`, `PANEL_TOKEN` (auth), `WA_TOKEN`, `WA_BUSINESS_ACCOUNT_ID`, `KAPSO_API_KEY`, `ANTHROPIC_API_KEY`, `SENTRY_DSN`.
- El panel **no** necesita `WA_PHONE_ID` (no envía mensajes del bot QR).
- **No** debería setear `SCHEDULER_ENABLED` (no tiene scheduler).

## Qué editar y qué no

**Editás libre:**
- `app/petra_panel.py` — todo el panel.
- `app/panel_server.py` — entry point (pequeño, estable).
- `app/panel/*` — módulos extraídos.
- `app/templates/*panel*.html` y templates relacionados.
- `app/static/*` — assets del panel.

**No tocar sin coordinar con los otros agentes:**
- `app/server.py` (es del bot QR).
- `app/propietarios_server.py` (es del bot propietarios).
- `app/scheduler.py` (es del bot QR + bot propietarios).
- `app/petra_wa.py`, `app/petra_kapso.py` (clientes compartidos, cambios afectan a los bots).
- `app/db.py`, `app/schema.sql` (compartido; leer la nota del CLAUDE.md sobre schema.sql antes de tocarlo).

**Tip:** si ves código que envía mensajes de WhatsApp directamente desde el panel, es probable que debiera estar en el bot correspondiente, no acá. Coordinar antes de mover.

## Deploy y rollback

- Push a `main` dispara deploy en los 3 servicios Python simultáneamente (todos miran `main`). El panel suele terminar primero porque no instala Playwright.
- CI: `pytest` + `evals`. `evals` es el único bloqueante.
- Rollback: Dashboard Render → `petra-panel-prod` → Deploys → "Rollback to this deploy". ~30s. **Esto rollea solo el panel, no el bot.**

## Dominio

- `panel.soypetra.com` → CNAME a `petra-panel-prod.onrender.com`. DNS en Squarespace Domains.

## Reglas de oro

- Nada entra a `main` sin OK explícito de Fabricio.
- El bot principal (Petra +573001278631 / +573001301331) **no se toca** y no debe aparecer en tests ni whitelists.
- Ramas: `claude/<descriptivo>`. PR contra `main`. CI verde obligatorio.
- Explicaciones breves en español simple a Fabricio.
- Nunca pedir tokens/contraseñas/llaves por chat — usar env group Render o `request_credential`.
- Modularizar `petra_panel.py` es prioridad de fondo, pero **un PR por pedazo**.

## Backlog pendiente del panel

Del task list heredado:

- `[Panel] Carga de templates tarda si Meta responde lento` — cache o async.
- `[Panel] No se visualizan fallos de envío masivo` — UI + logs.
- `Fase A: Broadcasts masivos en panel (Kapso Platform API)`.
- `Fase 1/2/3: editor de plantillas (Header OTP, LTO, Coupon, Flows, MPM)`.
- `Fase E: Automatizar onboarding de números desde nuestro panel`.
- Modularización progresiva de `app/petra_panel.py` → `app/panel/{flags,deploys,broadcasts,agentes,conjuntos}/`.
