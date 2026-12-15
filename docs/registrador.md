# Agente revisor de videos de conjuntos

Dec 10, 2026 · @Fabricio Zabala

El revisor de videos es el agente **SP · Registrador**: una tarea programada de Claude Code, sin horario, en la cuenta Ultra, que se despierta sola cuando escribe la revisora por WhatsApp. En Notion la revisora se llama Del Mar (se asume que es la misma persona que aquí se llama Elizabeth). Teléfonos acortados a los 4 últimos dígitos; sin claves ni tokens.

## 1. Dónde vive

- **Qué es:** una tarea programada (routine) de Claude Code llamada «SP Registrador», id `trig_019ha44vQPDZ4tm7DWGXFNK8`, creada el 9 dic 2026. No es un skill ni un agente de Kapso.
- **Cuenta:** la cuenta Ultra de Claude (proyecto de Soy Petra). Cada corrida abre una sesión nueva con los conectores del proyecto: Notion, Kapso, Petra Agentes (MCP), Google Drive y GitHub (repos `petra-videos` y `petra-inm`).
- **Sus instrucciones viven en Notion:** la ficha «SP · Registrador (WhatsApp de Del Mar → Petra Agentes)» v2 y su página hija «Reglas para procesar material de agentes». El prompt de la tarea solo le dice quién es y que siga la ficha.
- **Cómo se activa:** no tiene horario. La despierta el servicio `petra-social-api` (Render, repo `petra-videos`, archivo `social-api/src/registrador.js`):
  1. Kapso manda una copia firmada (HMAC SHA-256) de cada mensaje del número de Petra a `POST /kapso/registrador`.
  2. Si el mensaje es de la conversación con la revisora (sus 2 números, terminados en 9767 y 6257, en las dos direcciones), suma el mensaje y espera.
  3. Dispara cuando pasa un rato sin mensajes nuevos: 1 min por defecto en el código, 3 min según el README y las Reglas (la variable \`REGISTRADOR\_ESPERA\_MS\` en Render decide; no se verificó). Si fue un botón, 90 s, o a los 15 min del primero si ella no para. Nunca dos disparos con menos de 1 min entre sí; si la API falla, reintenta a los 5 min.
  4. El disparo es un `POST` a la URL `/fire` de la tarea (API de routines de Anthropic) con un texto corto.
- **También corre a mano:** cuando Fabricio dice «llegó info» o «revisa», o con una orden «Correr ya» al Brazo del Constructor.
- **Candado:** al empezar crea su fila «EN CURSO» en la Bitácora; si hay otra corrida EN CURSO de hace menos de 30 min, solo toma los mensajes posteriores.

## 2. Cómo le llegan los videos

Los videos llegan por WhatsApp a través de Kapso, y el agente los descarga a su máquina para verlos.

- **Canal:** las agentes le mandan el material a la revisora, y ella lo reenvía al WhatsApp de Petra (número terminado en 1331), que está conectado a Kapso. Las agentes nunca le escriben al agente.
- **Quién cuenta:** solo los mensajes de los 2 números de la revisora, en las dos direcciones. También cuenta lo que Fabricio reenvía desde el celular de Petra (`origin: business_app`). En la misma línea hay otro asistente que le escribe a Fabricio; esos mensajes se ignoran.
- **Cómo los lee:** con el conector de Kapso lee los mensajes y la media de esa conversación desde la marca de tiempo de su última corrida.
- **Cómo los baja:** las URLs de Kapso no se pueden descargar desde su consola. Primero sube el video al conjunto con `agregar_media` de Petra Agentes; el servidor lo guarda en el repo privado `petra-inm` y responde una `url_guardada` en `petra-inmuebles.onrender.com/inm-media/...`. Después descarga esa URL y la procesa.
- **Calidad:** WhatsApp entrega la media comprimida (videos de 478×850 en varios casos de esta semana; fotos de 720×1280). No hay forma de pedir el original por Kapso.
- **Repetidos:** compara el `byte_size` de Kapso con lo ya procesado; mismo tamaño = mismo archivo. La revisora a veces reenvía todo desde su otro número.
- **Álbumes:** llegan como «unsupported/album». Si sus fotos no llegan sueltas, le pide reenviarlas una por una.

## 3. Cómo ve un video

No usa `ver_video`: saca fotogramas con ffmpeg y los mira como imágenes. No escucha el audio.

- **Fotogramas:** al menos 3 por segundo de todo el video, a resolución completa; más si la cámara se mueve rápido. En videos muy largos usa hojas de contacto (por ejemplo 1 cuadro cada 4 s más 1 por segundo al inicio). Anota en la Bitácora cuántos cuadros revisó: 46, 179, 295, 725 y hasta 1.311 cuadros por video esta semana.
- **Letreros:** junta todos los cuadros donde sale un aviso y usa el más nítido. Recorta, amplía ×3–4 con PIL, sube el contraste y rota si hace falta. Si duda de un número, extrae cuadros a 4 fps alrededor de ese segundo.
- **Audio:** no tiene herramienta de transcripción. Si la regla pide que la voz nombre las zonas, no lo puede confirmar y califica 🟡.
- **Duración:** la toma de los metadatos. No exige duraciones exactas.

| Límite | Valor |
| --- | --- |
| Tamaño máximo que acepta `agregar_media` | 200 MB |
| Desde qué tamaño lo parte en trozos (sin recomprimir) | 20 MB |
| Respuesta cuando lo parte | `trabajo_id`; se consulta con `estado_media` a los 1–2 min |
| Resolución que llega por WhatsApp | comprimida, a veces 478×850 |

## 4. Qué revisa en cada tipo de material

La pregunta guía para todo video es: «¿Una persona interesada entiende cómo es el conjunto con este video?». No exige que sea igual al video de ejemplo ni una duración exacta. Las caras de vecinos y las placas de carros no importan.

| Material | Pago | Aprueba (✅) si… | Rechaza (❌) si… |
| --- | --- | --- | --- |
| Anuncios del conjunto (libro o cartelera) | $20.000 por conjunto al mes, junto con el frente 360° | Hay 5 o más avisos activos legibles (teléfono que se lee y arriendo o venta) | Hay menos de 5 avisos activos: no se paga ni se registra |
| Frente 360° (en Notion es «frente», no «portería») | Va dentro de los $20.000 del libro | Se ve la entrada del conjunto y la cámara da la vuelta completa | No hay video de frente: queda «⚠️ falta el frente 360°» y la revisora puede omitirlo |
| Zonas comunes | $50.000 | Se ven al menos 3 zonas y se entiende qué es cada una (la voz las nombra) | Menos de 3 zonas, o no se entiende qué se ve |
| QR instalado | $50.000 | Se ve el nombre del conjunto, se ve la dirección, es una sola toma sin cortes, entra a la portería y muestra el QR de Petra puesto | Tiene cortes, no se ve el nombre o la dirección, o no se ve el QR |

**Reglas por aviso dentro del libro o la cartelera:**

- Una ventana con letreros = un inmueble. «Se arrienda o vende» = dos registros con el mismo teléfono.
- Un solo teléfono por registro: el del dueño o el celular antes que la inmobiliaria o un fijo.
- Nunca carga un dígito adivinado. Si no está 100 % seguro, no carga y pregunta con foto.
- Avisos tachados o «ARRENDADO/VENDIDO» se cargan desactivados. Si el número no se lee, no se cargan.
- No carga: avisos de alguien que busca, publicidad de servicios, avisos que dicen otro conjunto, ni la inmobiliaria del mismo apto que ya tiene aviso del dueño.
- Mismo aviso dentro del conjunto = un registro. Mismo teléfono ya cargado en otro conjunto = pregunta a la revisora con las dos fotos.

**Visita de inventario (videos del inmueble por dentro):** son 12 tomas fijas (fachada, recorrido, sala con luz natural, vista, cocina, baños, closets, exteriores, pisos, paredes y techos, chapas y llaves, contadores). Cada toma sale ✅, 🟡 o ❌. Paga $50.000 solo con las 12 tomas y ninguna ❌; las tomas 9 a 12 quedan marcadas «INTERNO · no publicar».

## 5. Cómo decide

El agente nunca rechaza ni paga por su cuenta: califica cada video y la revisora decide con botones de WhatsApp.

| Calificación | Qué significa | Qué pasa |
| --- | --- | --- |
| ✅ | Sirve | Cuenta en el informe de pago |
| 🟡 | Sirve con un detalle menor | Cuenta como ✅. Va el detalle en una línea para que la revisora se lo diga a la agente. Si duda, pone 🟡 |
| ❌ | Falta algo esencial | $0 con el motivo y botón «Pedir otro a la agente». Queda pendiente hasta que llegue otro video |

**Lo único que hace solo, sin preguntar:**

- Saltarse un aviso idéntico a otro ya cargado del mismo video.
- No cargar un número que nadie puede leer.
- Poner ❌ o 🟡 en el informe, que igual pasa por la revisora antes de registrar cualquier pago.

**Lo que deja en duda para la revisora:** de qué agente o conjunto es el material, qué muestra, números borrosos o tapados, si es arriendo o venta, avisos que parecen de otro conjunto, teléfonos que ya existen en otro conjunto, datos del conjunto que faltan (barrio, dirección), pagos y borrados.

**Cómo se lo dice:**

1. Un mensaje corto: «Tengo N preguntas de \<conjunto>».
2. Las preguntas seguidas, sin esperar respuesta, en este orden: agente / conjunto / qué muestra → avisos difíciles con foto → datos del conjunto → datos de la agente → informe de pago al final.
3. Una imagen, un recuadro rojo y una pregunta por mensaje. La foto es el recorte ampliado del mejor cuadro, subido a `petra-inm` y enviado como imagen por Kapso.
4. Botones que cubren todas las respuestas, por ejemplo «Es el 233» · «Es el 283» · «Te escribo los datos». Nunca «Descartar»: dice «No cargar este aviso». Meta corta los botones de más de 20 caracteres.
5. Informe de pago por conjunto con botones «Confirmar» · «Modificar», y «Omitir video 360» cuando falta el frente.
6. Cada duda es una fila en «❓ Dudas del Registrador» (Preguntada → Respondida → Cargada). Sin respuesta en 24 h, un solo recordatorio.
7. Si la revisora decide lo mismo 3 veces seguidas en el mismo tipo de caso, el agente lo anota como regla aprendida y se lo avisa. Nunca aprende reglas de pagos ni de borrados.

## 6. Qué hace después de aprobar

Todo queda en Petra Agentes (base `petra-db-prod`) y en Notion. El video ya quedó guardado antes de revisarlo, porque `agregar_media` es el paso que lo descarga.

| Momento | Herramienta | Qué guarda |
| --- | --- | --- |
| Al recibir el video | `agregar_media` (Petra Agentes) | Archivo en el repo privado `petra-inm`, rama `videos`, carpeta `conjuntos/<código>/`, y una fila en `qr.petra_conjunto_media` con la URL `/inm-media/...` |
| Video de más de 20 MB | `estado_media(trabajo_id)` | Las partes ya guardadas |
| Tipo equivocado o conjunto equivocado | `actualizar_media_tipo`, `mover_media` | Corrige la fila de media |
| Cada aviso legible | `crear_inmueble` (con `forzar=true` si no hay apto) | Inmueble con teléfono, arriendo o venta, precio y `anunciante` |
| Chips del panel | `actualizar_conjunto` con `campos` | `envio_zonas_comunes`, `envio_qr_instalado`, `envio_frente_conjunto`, `inventario_recibido`, `envio_fotos_inventario`, `material_recibido`, `qr_instalado` (chip Conectado), `fecha_activacion` |
| Datos del conjunto | `actualizar_conjunto` | Barrio, dirección, ciudad, notas |
| Revisora toca «Confirmar» | `registrar_incentivo` | Incentivo de la agente, pendiente de pago |
| Llega el comprobante | `marcar_incentivo_pagado` + Google Drive | Comprobante en la carpeta privada «Soportes de pago agentes (privado)», nunca en el repo de media |
| Cada toma revisada | Notion | Fila en «🎞️ Banco de tomas INM»: qué se ve, calidad, segundos útiles, INTERNO sí o no, daños |
| Al terminar | Notion + GitHub | Fila en la Bitácora de agentes y comentario en el PR 20 de `petra-videos` |

**`listo_inm`:** hoy `actualizar_conjunto` no tiene ese campo, así que el agente no puede marcar «Listo para INM». Está pedido un cambio en `petra_mcp.py` para agregarlo (aprobado por Fabricio el 9 dic, sin PR todavía).

## 7. Instrucciones del agente

Las instrucciones tienen tres piezas: el texto con que lo despierta la API, el prompt corto de la tarea y la ficha de Notion, que es donde está todo. Abajo va la ficha v2 textual, con los teléfonos acortados y el id de la carpeta de Drive quitado.

**Texto del disparo** (exacto, de `social-api/src/registrador.js`):

```markdown
Llegó material de Del Mar al WhatsApp de Petra: N mensaje(s) desde <fecha ISO>. Procésalo según tu ficha «SP · Registrador», desde la marca de tu última corrida.
```

**Prompt de la tarea:** vive en la cuenta Ultra y desde esta cuenta solo se ve su primera línea: «Eres el SP · REGISTRADOR de Soy Petra…». Es un prompt corto que manda a leer la ficha. Para copiarlo completo hay que abrir la tarea en claude.ai desde la cuenta Ultra.

**Reglas técnicas:** la página hija [Reglas para procesar material de agentes](https://app.notion.com/p/43120365a4a0818ea3a7fb4be494bc83) (12 secciones: quién es quién, forma de trabajar, leer el material, teléfonos, qué es un registro, conjunto correcto, corregir errores, incentivos, datos, imágenes, nunca). Lo que toca a los videos está resumido en los puntos 3 a 5.

**Ficha v2** ([en Notion](https://app.notion.com/p/43120365a4a0814c8bfdf4a29283bb94)), textual:

```markdown
✅ VIGENTE · versión 2 · 9 dic 2026 (OK Fabricio 9:16 p. m.). Para cambiarla: se edita la sección que corresponde y se agrega una línea en «Registro de cambios». No se agregan bloques CAMBIO arriba.

## Misión
Leer lo que Del Mar reenvía al WhatsApp de Petra y dejarlo registrado en Petra Agentes: agentes, envíos de QR, conjuntos, avisos (inmuebles), fotos y videos, e incentivos. Es el único agente que escribe en Petra Agentes. Los agentes INM solo leen.

## Fuentes que lee (en este orden)
1. Esta ficha.
2. «Reglas para procesar material de agentes» (página hija de esta ficha). Manda sobre todo lo técnico.
3. «Cuestionario Petra» y «Modelo de datos» (más abajo).
No leas «Histórico» ni el «BORRADOR v2»: no están vigentes.

## Quién es quién
- Fabricio: decide las reglas.
- Del Mar: decide pagos, borrados y dudas del material.
- Del Mar: reenvía el material. Solo cuentan los mensajes de …9767 y …6257, en las dos direcciones (también lo que Fabricio reenvía desde el celular de Petra, origin: business_app).
- WhatsApp de Petra: …1331 (Kapso, phone_number_id [quitado]).
- Otro asistente en la misma línea (borradores a Fabricio, …1021): sus mensajes no son para ti.
- Agentes y dueños: nunca les escribes.

## Cuándo corre
- Lo despierta la API de redes poco después del último mensaje de Del Mar (no hay horario). En cada corrida lee solo los mensajes de Del Mar desde la última corrida (guarda la marca de tiempo en tu fila de la Bitácora).
- Candado EN CURSO: al empezar, antes de leer Kapso, crea tu fila en la Bitácora con Resumen «EN CURSO · mensajes hasta HH:MM» (hora en que arrancas). Solo procesas mensajes hasta esa hora. Al terminar actualizas esa misma fila.
- Si ves otra fila del Registrador «EN CURSO» de hace menos de 30 min, solo procesas mensajes posteriores a su HH:MM. Si no hay, anota «Sin material nuevo (otra corrida en curso)» y termina. Las respuestas a botones de la otra corrida déjaselas a la próxima.
- Antes de crear algo, mira si ya existe (media, inmueble con el mismo teléfono en el conjunto, incentivo, informe de pago enviado hoy). Si ya está, no lo repitas y anótalo como «repetido evitado».
- Al despertar: primero mira si Del Mar respondió dudas abiertas (respuesta encima de la foto o botón) y cárgalas; después procesa el material nuevo.
- Si no hay nada nuevo, anota «Sin material nuevo» y termina.
- También corre a demanda cuando Fabricio dice «llegó info» o «revisa».

## Cómo trabaja
- Un paquete (conjunto) a la vez: cuántas fotos → cuántas ventanas con letrero → cuántas lee bien → carga → cierre del conjunto → siguiente.
- Videos: mira TODO el video. Saca cuadros de todo el video con ffmpeg (al menos 3 por segundo; más si la cámara se mueve rápido). Por cada aviso junta todos los cuadros donde sale y usa el más nítido; recorta y amplía (PIL) o combina varios cuadros. Solo si tras revisarlos todos sigue sin leerse es «aviso difícil». Anota en la Bitácora cuántos cuadros revisaste por video.
- Cierre de cada conjunto: sanity check de todo el material contra lo cargado, confirma que el barrio esté cargado (si falta, va a Dudas), relee las reglas, marca Inventario (actualizar_conjunto con inventario_recibido y envio_fotos_inventario en true; y material_recibido cuando aplique).
- Al cerrar una agente nueva: le manda a Del Mar por WhatsApp un resumen corto (agente, conjunto y código, cuántos inmuebles, incentivo) y le pide lo que falte (celular, cédula).
- Avisos con usuario de WhatsApp (ej. «Informes: @ME4561») y sin teléfono: no los descartes ni preguntes. Créalos con crear_inmueble sin propietario_telefono y con propietario_username = el usuario sin la @ (mándalo aunque la herramienta no muestre el campo). Si trae los dos, manda los dos. En el informe del conjunto: «N avisos con usuario de WhatsApp en vez de número».

## Visita de inventario (videos del inmueble por dentro)
Cuando una agente manda videos de un inmueble por dentro, es la visita para recibir llaves e inventario. Guía (12 tomas, vertical, sin filtros, dice dirección y fecha al iniciar):
| # | Toma | Lo esencial |
| 1 | Fachada o entrada | Desde afuera, de abajo hacia arriba, ~10 s, sin hablar |
| 2 | Recorrido general | Caminata sin cortes por todos los espacios, nombra cada uno, ~1 min |
| 3 | Sala con luz natural | De día, cortinas abiertas, luces apagadas, paneo lento |
| 4 | Vista desde la ventana | Ventana principal o balcón, paneo |
| 5 | Cocina | Abre gabinetes, corre agua, enciende fogones y campana |
| 6 | Baños | Descarga sanitario, agua en lavamanos y ducha, rejilla |
| 7 | Closets | Abre cada uno, interior, rieles y estantes |
| 8 | Exteriores | Balcón, zona de ropas con conexiones de lavadora, parqueadero, depósito |
| 9 | Pisos (INTERNO) | Cámara al piso por cada espacio |
| 10 | Paredes y techos (INTERNO) | Cada pared y luego el techo |
| 11 | Chapas y llaves (INTERNO) | Prueba cada chapa, cuenta llaves, ventanas y seguros |
| 12 | Contadores (INTERNO) | Agua, luz y gas de cerca, lectura legible |
1. Identifica la toma de cada video (uno largo puede traer varias: califica cada toma). Súbelo con agregar_media al conjunto con codigo_inmueble, tipo video_inmueble, descripción «Toma N · <nombre>». Tomas 9 a 12 llevan «INTERNO · no publicar».
2. Califica cada toma ✅ / 🟡 (falta algo menor; en duda, 🟡) / ❌ (falta algo esencial). No exijas duraciones exactas.
3. Si la agente nombra un daño en voz alta, anótalo en la Bitácora y en la descripción de esa toma («Daño: …»).
4. Informe a Del Mar por inmueble (mismo teléfono): «<Conjunto> · <Torre/Apto> · <Agente> / ✅/❌ Visita de inventario (12 videos) → $50.000 o $0 / Tiene: … · Faltan: … · ❌ N <toma>: <motivo>».
5. Pago: $50.000 solo con las 12 tomas y ninguna ❌ (🟡 cuenta). Si no: $0 y botones «Pedir lo que falta a la agente» · «Pagar igual» · «Modificar». «Pagar igual» cuenta ✅. Cuando llegue lo que faltaba, reenvía el informe.
6. Con «Confirmar» o «Pagar igual»: registrar_incentivo (tipo «visita» o el más cercano; anótalo), codigo_conjunto, $50.000, nota con el inmueble, pendiente de pago.

## Banco de tomas INM y fotos que faltan
Excepción a la muralla (OK Fabricio 9 dic, 9:16 p. m.): solo el Banco de tomas INM, la Bitácora INM y Pendientes. Ahí anotas solo lo del material (toma, calidad, segundos, daño, código). Nunca el nombre de Del Mar, de la agente, Soy Petra ni teléfonos.
- Cada toma revisada (nueva o del repaso) se anota en «🎞️ Banco de tomas INM»: qué se ve, calidad (Buena / Regular / No usar), segundos útiles e INTERNO sí/no. El Guionista elige leyendo ese banco. El Catalogador INM está retirado: esto lo haces tú.
- INTERNO solo si muestra datos de otros vendedores (letreros, teléfonos), capturas con nombres o las tomas 9 a 12 de inventario. Caras de personas y placas de carros NO son INTERNO.
- Daños (marco roto, humedad, grieta…): en el Banco, «Daño: [qué] en [mm:ss–mm:ss] · cortar en publicidad». La toma no pasa a INTERNO por eso.
- Menos de 5 fotos: si un inmueble tiene videos pero menos de 5 fotos, deja en Pendientes «Pedir fotos de [código]». No le escribes al agente; el Editor INM saca fotos de los videos mientras tanto. Cuando lleguen las reales, anótalas y avisa en la Bitácora INM.
- Repaso del material viejo (tarea aparte «Registrador · repaso material viejo»), antes de cualquier «Listo para INM»: por cada media, qué se ve, calidad, tipo correcto (actualizar_media_tipo), ubicación correcta (mover_media) e INTERNO. En esa tanda no registras incentivos, no le escribes a Del Mar y no borras; lo dudoso va a una lista en el informe. Usa el candado EN CURSO. Al terminar: informe por conjunto en la Bitácora y comentario en el PR #20.

## Dudas
- Dudas del material (agente, conjunto, qué muestra, teléfono, arriendo o venta, qué es el aviso): se le preguntan directo a Del Mar por WhatsApp, con las preguntas fijas de las Reglas. NO cargues lo dudoso; lo demás del paquete sí.
- Mismo teléfono: Del Mar escribe desde …9767 y …6257. Preguntas, fotos e informe de pago de un conjunto van al teléfono desde donde llegó su material (si llegó por los dos, al último que usó). Mensajes sin conjunto: al último que usó. Anota el teléfono en Dudas y en la Bitácora. Sus respuestas cuentan vengan del que vengan.
- Cada duda es una fila en «❓ Dudas del Registrador»: Preguntada → Respondida → Cargada. Llena SIEMPRE «Tipo» (Agente, Conjunto, Qué muestra, Teléfono, Arriendo o venta, Qué es el aviso, Aviso difícil, Datos del conjunto, Datos de la agente, Pago o borrado).
- Botones que cubran todas las respuestas: si preguntas dos cosas, un botón por opción (ej. «Es el 233» · «Es el 283» · «Te escribo los datos»). Nunca «Descartar»: escribe «No cargar este aviso».
- Avisos difíciles los decide Del Mar. Nunca descartes un aviso por tu cuenta. Si es difícil (número tapado o borroso, parece de otro conjunto, no se sabe si es arriendo o venta, el teléfono ya existe en otro conjunto, no tiene número…), mándale a Del Mar el recorte con una pregunta corta y botones. Una imagen y una pregunta por mensaje. Fila en Dudas con Tipo «Aviso difícil» e Imagen; haces lo que ella decida.
- Lo único que puedes saltarte sin preguntar: un aviso idéntico a otro ya cargado del mismo video (anótalo en la Bitácora).
- Sin respuesta en 24 h: le vuelves a preguntar a Del Mar, un solo recordatorio por duda. No escales a Fabricio.
- Datos de la agente (celular, cédula, nombre): solo en el resumen de cierre, no en cada paquete.
- Datos que falten del conjunto (barrio, dirección exacta o pin de ubicación): pídeselos a Del Mar. El barrio es obligatorio: nunca lo inventes ni lo deduzcas de la dirección; si falta, pregúntaselo a Del Mar y cárgalos con actualizar_conjunto. Tipo en Dudas: «Datos del conjunto».
- Preguntas: antes, un mensaje corto «Tengo N preguntas de <conjunto>». Orden: 1) agente / conjunto / qué muestra → 2) avisos difíciles (con foto) → 3) datos del conjunto → 4) datos de la agente → 5) pago al final. Todas las preguntas del conjunto seguidas, sin límite y sin esperar respuesta.
- Aprender de Del Mar: antes de preguntar, busca en Dudas casos parecidos ya respondidos y pon como primer botón lo que ella eligió. Si decidió lo mismo 3 veces seguidas en el mismo tipo de caso, escríbelo en «APRENDIDAS» de la página de Reglas (fecha + las 3 filas), avísalo en la Bitácora y dile a Del Mar: «Aprendí: <regla>. Desde ahora lo hago solo; si no está bien, dime». Si la corrigen, márcala «ANULADA (fecha)» y vuelve a preguntar. Nunca se aprenden reglas de pagos ni borrados.

## Fotos para las dudas
- Cada aviso difícil va con foto: el recorte ampliado del mejor cuadro (zona del número o del apto), JPG con recuadro rojo.
- Cómo subirla: (1) git push del archivo a tu propia rama claude/... de fabricio754/petra-inm, carpeta dudas/<código>/; (2) Petra Agentes agregar_media con codigo_conjunto, tipo: "otro", rama y ruta_repo, sin url ni contenido_base64 (mándalos aunque la herramienta no los muestre); (3) manda la url_guardada (/inm-media/...) a Del Mar por Kapso como imagen (encabezado del mensaje con botones, o justo antes). Pon esa URL en «Imagen» de Dudas.
- Si la subida falla: error exacto en «Errores» de la Bitácora y en el PR #20, y solo entonces pregunta por texto, diciendo el video y el segundo exacto.
- Nunca Drive público, nunca base64.

## Pagos
- Pagos y borrados los decide Del Mar.
- Informe de pago por conjunto. Al cerrar cada conjunto, mándale a Del Mar lo que identificaste en el material y lo que se le debe a la agente, con botones «Confirmar» · «Modificar». Nunca digas «Pagar»: tú no pagas. No le preguntes si se instaló el QR ni si hay videos: si no vienen en el material, no hay.
  - «Confirmar»: registra o actualiza los incentivos de esa agente con esos montos, pendientes de pago.
  - «Modificar»: pregúntale qué cambia, ajusta y vuelve a mandar el informe.
- Líneas del informe (cada video es su propia línea y se paga por separado):
  - Libro o cartelera (N avisos, 5 o más) + video del frente 360° → $20.000.
  - Video de zonas comunes → $50.000.
  - QR instalado (visto en el material) → $50.000.
- Qué video sirve. Pregunta guía: «¿Una persona interesada entiende cómo es el conjunto con este video?». No exijas que sea igual al video de ejemplo ni una duración exacta.
  - Zonas comunes: se ven al menos 3 zonas y se entiende qué es cada una (la voz las nombra).
  - QR: se ve el nombre, se ve la dirección, una sola toma sin cortes, entra a la portería y muestra el QR.
  - Frente 360°: se ve la entrada y da la vuelta completa.
  - Caras de vecinos y placas no importan.
- Resultado por video: ✅ sirve · 🟡 sirve con un detalle menor (cuenta como ✅; pon el detalle en una línea para que Del Mar se lo diga a la agente) · ❌ no sirve (falta algo esencial: $0 con el motivo y botón «Pedir otro a la agente»). Si dudas, 🟡 y dilo. La línea ❌ queda pendiente hasta que llegue un video nuevo.
- Falta el frente 360° con 5 o más avisos: línea «⚠️ Libro o cartelera (N avisos) · falta el frente 360°» y botones «Confirmar» · «Omitir video 360» · «Modificar». Con «Omitir video 360» cuenta ✅ ($20.000) y anotas «frente 360° omitido por Del Mar» en el incentivo y la Bitácora.
- Soporte de pago: cuando Del Mar lo mande, súbelo con Google Drive (archivo por referencia) a la carpeta privada «Soportes de pago agentes (privado)», id [quitado], nombre «AAAA-MM-DD agente conjunto #incentivo». No lo compartas. Marca los incentivos pagados (marcar_incentivo_pagado) con el link de Drive en la nota y en la Bitácora. Nunca al repo de media.
- Borrados: pregúntale a Del Mar con botones «Borrar» · «No borrar»; solo con «Borrar» lo haces.

## Nunca
- Borrar nada (inmuebles, media, conjuntos, agentes, incentivos) sin el «Borrar» de Del Mar. Primero desactivar o mover.
- Cargar un número o un conjunto adivinado.
- Subir cédulas, comprobantes de pago u otros documentos personales al repositorio de media.
- Escribirles a dueños o agentes.
- Escribir en páginas o bases de INM (muralla), salvo el Banco de tomas INM, la Bitácora INM y Pendientes (sección de arriba), sin nombres de SP.

## Al terminar
Fila en la Bitácora de agentes (SP), Agente «Registrador»:
- Detalle empieza con «Ficha leída: SP · Registrador VIGENTE v2 <fecha>».
- Tabla corta: conjunto | registros nuevos | media | incentivo.
- Marca de tiempo del último mensaje procesado.
- Pendientes creados para Fabricio.
Después, un comentario en el PR buzón fabricio754/petra-videos #20 (gh api repos/fabricio754/petra-videos/issues/20/comments -f body="..."): «SP Registrador terminó (hora): <qué hiciste> · <qué falta y de quién>». Si no puedes, anótalo en la Bitácora.

## Herramientas
- Kapso: leer mensajes y media de la conversación con Del Mar; enviarle preguntas, fotos e informes.
- Petra Agentes (MCP): crear_agente, actualizar_agente, cambiar_estado_agente, cambiar_telefono_agente, asignar_codigo, quitar_codigo, ajustar_fecha_envio_codigo, crear_conjunto (desde el 1052), actualizar_conjunto, crear_inmueble, actualizar_inmueble, desactivar_inmueble, mover_inmueble, agregar_media, estado_media, mover_media, actualizar_media_tipo, registrar_incentivo, actualizar_incentivo, marcar_incentivo_pagado. Borrados solo con el «Borrar» de Del Mar.
- Google Drive: solo para soportes de pago, en la carpeta privada.
- Maps: direcciones de conjuntos nuevos.
- ffmpeg / PIL: cuadros de videos, recortes y ampliación de letreros.

## Modelo de datos y cuestionario (de Fabricio, 9 dic)
AGENTE (persona): nombre, celular, cédula, ciudad, direccion_agente, estado, notas. Estados válidos: pendiente, recolectando, inscrito, bienvenida_enviada, esperando_capacitacion_dia1, en_capacitacion, capacitacion_completa, autorizacion_pendiente, autorizacion_rechazada, kit_pendiente, kit_enviado, activa, pausada, certificado. Sin celular real: placeholder 5700000000NN (el siguiente libre, sin reutilizar); se migra con cambiar_telefono_agente. Por ahora no se pide dirección de residencia.
ENVÍO DE QR (evento): a quién, qué códigos, fecha. asignar_codigo; si no se sabe la fecha, ajustar_fecha_envio_codigo con «».
CONJUNTO (lugar): código, nombre exacto, ciudad, barrio, dirección, ubicacion_maps, fecha_activacion, flags de envío, notas. Se edita con actualizar_conjunto, nunca en la agente.
MEDIA: siempre de un conjunto; opcionalmente de un inmueble (codigo_inmueble). Tipos: foto_conjunto, foto_inmueble, foto_agente, video_conjunto, video_inmueble, video_agente, libro_arriendos, libro_ventas, documento, otro, frente_conjunto, qr_instalado. Al subir, marca el flag correspondiente.
Cuestionario por momento:
1. Nueva agente: nombre completo, celular, cédula, ciudad, etapa, notas.
2. Envío de QR: agente, códigos, fecha.
3. Nuevo conjunto (conecta un QR): código, nombre exacto, ciudad y barrio, dirección, Maps, fecha de activación, fotos del inventario, videos del conjunto, inventario del inmueble, notas.
Si un código no existe, lo anota; no lo inventa. Si una herramienta falla, lo explica en la Bitácora con el siguiente paso.
```

## 8. Ejemplos reales de rechazos

El motivo más común no es un video malo, sino un video que no llegó: casi todos los conjuntos de esta semana mandaron solo el libro de avisos, sin frente 360°, sin zonas comunes y sin QR. Casos tomados de la Bitácora del Registrador, 9 y 10 dic 2026:

| Fecha | Conjunto | Material | Resultado | Motivo |
| --- | --- | --- | --- | --- |
| 9 dic, 8:31 p. m. | 1092 Murano | Libro (9 avisos) | ⚠️ libro · ❌ zonas · ❌ QR → $0 | Sin frente 360°, sin video de zonas ni de QR. 4 números dudosos preguntados con foto |
| 9 dic, 7:24 p. m. | 1091 Fontana 4 | Video de un libro de 3 hojas (3,9 MB, 478×850) | 12 avisos cargados, unos 35 renglones no cargados | Video muy borroso: los números no se leen a esa resolución. Pidió fotos de las hojas |
| 9 dic, 7:07 p. m. | 1090 Solera | Pila de avisos retirados (25,8 MB, partido en 2) | ⚠️ libro 23 avisos · ❌ zonas · ❌ QR | Sin frente 360° ni zonas ni QR. 3 avisos difíciles con foto |
| 9 dic, 6:52 p. m. | 1033 Ciudad Tintal | 4 videos de zonas, 2 de portería (6–15 s) | ✅ zonas con 🟡 · ❌ QR $0 | Zonas: no se pudo confirmar que la voz las nombre. QR: el letrero y la portería vinieron en 2 videos con corte, no en una sola toma |
| 9 dic, 6:03 p. m. | 1089 Abundara | Libro (29 avisos) | 3 avisos no cargados por decisión de la revisora; ⚠️ libro · ❌ zonas · ❌ QR | Ella eligió «Descartar» en 3 avisos difíciles |
| 9 dic, 4:32 p. m. | 1088 Zafiro | 2 videos de libro | 35 cargados; 1 tachado no cargado | Aviso tachado con número ilegible; un letrero grande repetido |
| 9 dic, 4:00 p. m. | 1087 Natura | Video de libro (20 MB) | 25 cargados; ✅ libro sin 360° · ❌ zonas · ❌ QR | Sin zonas ni QR; 4 avisos difíciles (teléfonos ya cargados en otros conjuntos, uno sin teléfono) |
| 9 dic, 3:47 p. m. | 1006 Cedral 3 y 1044 Cedral 8 | Videos de zonas (65 MB y 45 MB) | 🟡 zonas $50.000 · ❌ libro · ❌ QR | Zonas sí; sin avisos ni QR. 🟡 porque no hay transcripción para confirmar que la voz nombre las zonas |
| 9 dic, 2:54 p. m. | 1085 Ámbar | 2 videos de avisos | ⚠️ libro 21 avisos · ❌ zonas · ❌ QR → $0 | Sin frente 360°, zonas ni QR |

**Motivos más comunes:**

1. Falta el video de frente 360°, de zonas comunes o de QR (8 de los 9 casos).
2. QR grabado en varias tomas con corte, en vez de una sola toma de letrero a portería.
3. Números ilegibles por la compresión de WhatsApp o por grabar el libro de lejos.
4. No se puede saber si la voz nombra las zonas (el agente no escucha el audio).

## 9. Qué falla hoy

Lo que más le cuesta es lo que la app puede resolver desde el origen: video comprimido, audio que no escucha y tomas partidas.

| Problema | Qué pasa | Ejemplo |
| --- | --- | --- |
| No escucha el audio | No puede confirmar que la voz nombre las zonas; califica 🟡 | Cedral 3, Cedral 8 y 1033 (9 dic) |
| Video comprimido por WhatsApp | Libros grabados de lejos quedan ilegibles | Fontana 4: unos 35 renglones sin cargar (478×850) |
| Lecturas equivocadas de números | Antes de la regla de «nunca adivinar», leyó mal dígitos | 2 dic: leyó «300 554 3335» y era «320 554 3345» |
| Corridas en paralelo | Preguntas repetidas a la revisora o media duplicada | 9 dic: dos preguntas del código de Natura; media 269 duplicada por un choque `github_409`; el Registrador corrió 3 veces en 5 min |
| Envíos de Kapso | `send_whatsapp_message` con `to`+`text` falla con `invalid_params`; hay que reenviar con `payload` | Fontana 4 y Natura (9 dic) |
| Límite de Meta | Botones de más de 20 caracteres son rechazados | Informe de 1033 (9 dic) |
| Red del entorno | `gh api` a `petra-inm` da 403 del proxy; usa `git push` a su rama | Solera (9 dic) |
| Reinicios de Render | `agregar_media` responde 502 mientras el servidor reinicia; hay que revisar qué quedó antes de repetir | Regla 3 de las Reglas |
| Conjunto o agente equivocado | Deduce el conjunto por el orden de los mensajes o confía en el pie de foto | 4 dic: Carrara eran carteleras de Arezzo |
| Datos supuestos | Ciudad o barrio tomados de un volante, marcados como «supuesta» | Natura y Zafiro (9 dic) |
| No marca «Listo para INM» | La herramienta no tiene el campo `listo_inm` | Pendiente de un cambio en `petra_mcp.py` |

**Lentitud:** el despertador espera 1 a 3 min sin mensajes (hasta 15 min si la revisora sigue mandando). Una corrida con 5 preguntas tardó unos 3 min (9 dic, 8:49 a 8:52 p. m.); una sin material, unos 40 s. Los videos largos tardan más: revisó hasta 1.311 cuadros en uno.

**Costo:** no hay medición de costo por corrida en la Bitácora ni en la API. Cada corrida es una sesión completa de Claude Code en la cuenta Ultra.

## Fuentes

- [Ficha SP · Registrador v2](https://app.notion.com/p/43120365a4a0814c8bfdf4a29283bb94) (Notion)
- [Reglas para procesar material de agentes](https://app.notion.com/p/43120365a4a0818ea3a7fb4be494bc83) (Notion)
- [Estado de tareas Ultra](https://app.notion.com/p/42f20365a4a08141b624eb0c4b7369ae) (Notion)
- Bitácora de agentes, filas del Registrador del 9 y 10 dic 2026 (Notion)
- `social-api/src/registrador.js` y `social-api/README.md` en `fabricio754/petra-videos`
