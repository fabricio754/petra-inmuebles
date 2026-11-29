# Asistente de borradores (número de Petra en Kapso)

Código: `app/asistente.py`. Pruebas: `tests/test_asistente.py`. Ensayo: `scripts/ensayo_asistente.py`.

## Lo acordado con Fabricio

- Cuando un propietario escribe al número de Petra (Kapso), el
  asistente espera 90 s, redacta un borrador con **Claude Opus 5.5** y se lo manda
  al **WhatsApp personal de Fabricio** (`ASISTENTE_OPERADOR_TEL`) con 3 botones: **Otra versión ·
  Más corto · No responder**. Fabricio lo copia y lo envía **él mismo** desde
  WhatsApp Business.
- **El asistente nunca le escribe a un propietario.** (Que envíe por Fabricio queda
  para más adelante, solo cuando él lo pida; antes de eso hay que verificar la firma
  del webhook de Kapso.)
- **El número del bot del QR (Meta directo) no se toca.**
- Correcciones: Fabricio responde al borrador por texto o audio (Kapso transcribe
  los audios). Comandos: `deshaz` (revierte lo último que aprendió la guía) y
  `costo` (gasto del mes), `ignora <número>` / `deja de ignorar <número>` (para casos
  atípicos: sin borradores, sin usar la conversación como ejemplo, sin aprender).
- Aprende solo: lo que Fabricio envía a mano (`origin=business_app`) es ejemplo para
  el siguiente borrador; si difiere del borrador y Claude lo juzga regla general,
  edita la guía viñeta por viñeta (`asistente_guia`, versionada) y le avisa qué cambió.
- Ventana de 24 h: si se cerró, los borradores esperan y se manda la plantilla
  `asistente_borradores_pendientes` (enviada a aprobación de Meta el 28/11/2026).
- Se apaga con el flag `asistente_borradores` en `/panel/petra/flags`.
- Solo atiende mensajes que lleguen después de encenderse (`meta.asistente_desde`).
- Fabricio quiere explicaciones breves, en español simple, y que se le consulte antes
  de cada paso. Nada entra a `main` sin su OK.

## Estado (28/11/2026)

- Código en la rama `claude/keen-ptolemy-2u4ror`, **todavía no en `main`**.
- Pendiente: correr el ensayo con Claude real y contarle la conclusión a Fabricio;
  luego, con su OK, pasar a `main` (Render despliega solo).

## Cómo correr el ensayo

Necesita la variable `PETRA_ENSAYO_ANTHROPIC_KEY` (clave dedicada con límite de
gasto; ya está guardada en el entorno de Claude Code, la toma una sesión nueva) y
acceso de red a `api.anthropic.com` (ya habilitado).

1. Postgres local de prueba:
   ```bash
   D=/var/tmp/pgtest; mkdir -p $D && chown postgres $D
   su postgres -c "/usr/lib/postgresql/16/bin/initdb -D $D/data -A trust -U postgres && /usr/lib/postgresql/16/bin/pg_ctl -D $D/data -o '-p 55432 -k /tmp' -l $D/log start"
   psql -h /tmp -p 55432 -U postgres -c "create database t"
   ```
2. Exportar (solo lectura, con el MCP de Render, base `massi-db`) las conversaciones
   de Kapso donde Fabricio respondió a mano → `mensajes.json`:
   ```sql
   SELECT json_agg(r ORDER BY r.id) FROM (
    SELECT m.id, m.telefono, m.direccion, m.tipo, m.resumen, m.fecha, m.wa_msg_id,
     jsonb_build_object('message', jsonb_strip_nulls(jsonb_build_object(
       'type', m.payload->'message'->'type', 'text', m.payload->'message'->'text',
       'button', m.payload->'message'->'button', 'interactive', m.payload->'message'->'interactive',
       'revoke', m.payload->'message'->'revoke',
       'image', CASE WHEN m.payload->'message' ? 'image' THEN jsonb_build_object('caption', m.payload->'message'->'image'->'caption') END,
       'kapso', jsonb_strip_nulls(jsonb_build_object('origin', m.payload->'message'->'kapso'->'origin', 'transcript', m.payload->'message'->'kapso'->'transcript'))
     ))) AS payload
    FROM mensajes m WHERE left(m.tipo,6)='kapso_' AND m.telefono IN (
      SELECT DISTINCT telefono FROM mensajes WHERE left(tipo,6)='kapso_' AND direccion='OUT'
        AND payload->'message'->'kapso'->>'origin'='business_app')) r
   ```
   y `datos.json` con `{"conjuntos": [...], "inmuebles": [...], "contactos": [...]}` de
   esos teléfonos (tablas `conjuntos_visitante`, `inmuebles_visitante`, `petra_contactos`).
   Guardar ambos en el scratchpad (tienen datos personales: no se suben al repo).
3. Correr:
   ```bash
   python scripts/ensayo_asistente.py --mensajes mensajes.json --datos datos.json \
     --db "postgresql://postgres@/t?host=/tmp&port=55432" --salida ensayo.md --aprender
   ```
   (~14 casos, ~US$1.) Ojo al leer el resultado: la guía inicial se escribió a partir
   de estas mismas conversaciones, así que el ensayo sobreestima la calidad.
