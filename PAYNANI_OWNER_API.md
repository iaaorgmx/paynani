# La API del dueño

`POST /api/owner` es la API que usan las apps del dueño, como PaynaniWebMT, para
administrar paynani a distancia: todo lo que hace PaynaniWeb. No es la API de los
agentes: ésa es `/api/agent` ([PAYNANI_API.md](PAYNANI_API.md)), con API Tokens `pn_…`
y permisos. Aquí entra sólo una app emparejada, con un token `pw_…`, y puede todo.

PRD: [iaaorgmx/PaynaniWebMT#2](https://github.com/iaaorgmx/PaynaniWebMT/issues/2).
Emparejamiento: #719. Marco: #720. Acciones de Iris: #721. Acciones de Andy: #722.

## Emparejar

1. El dueño pide un código a su agente (`scripts/paynani web pair`) o lo genera en
   PaynaniWeb, «Apps conectadas». Recibe la dirección del gateway
   (`PAYNANI_SMS_PUBLIC_URL`) y un código de 8 caracteres, que sirve una vez y vence
   en 10 minutos.
2. La app lo canjea:

```bash
curl -sS https://<gateway>/api/owner/pair \
  -H 'Content-Type: application/json' \
  -d '{"code": "K7MP2QXR", "name": "PaynaniWebMT de Julian", "app": {"name": "PaynaniWebMT", "version": "0.1.0"}}'
```

```json
{"result": "success", "client_id": "w_1a2b3c4d", "token": "pw_…", "request_id": "…"}
```

El token sólo se ve en esta respuesta: paynani guarda su SHA-256. Un código vencido,
usado o equivocado da `410 code_expired`. Diez equivocados en 10 minutos dan
`429 too_many_attempts` hasta que el dueño genere otro código. El dueño recibe un
correo por cada app emparejada, desconectada o revocada.

## Llamar

```bash
curl -sS https://<gateway>/api/owner \
  -H 'Authorization: Bearer pw_…' \
  -H 'Content-Type: application/json' \
  -d '{"action": "GetInstance"}'
```

- El token va **sólo** en el encabezado `Authorization`. En la URL da `401`; en el
  cuerpo, `400`.
- El cuerpo es JSON, o `multipart/form-data` cuando la acción sube archivos.
- Cada respuesta trae `request_id`, también en el encabezado `X-Request-Id`.
- Éxito: `200` con `{"result": "success", …, "request_id"}`. Error:
  `{"result": "error", "code", "message", "request_id"}`, con los códigos de la tabla.
- Un token `pn_` de agente no sirve aquí, y un `pw_` no sirve en `/api/agent`.

### Topes

- 120 llamadas por minuto por app (el doble que un token de agente, por el polling).
  Pasado el tope, `429 rate_limited` con `retry_after` en segundos.
- 10 fallos de autenticación desde una dirección la bloquean 15 minutos
  (`429 too_many_attempts`), igual que en `/api/agent`. Detrás del túnel la dirección
  es la de `X-Forwarded-For`.
- Cuerpo JSON: hasta 208 KB. Subidas: 20 MB por archivo y 25 MB por mensaje
  (`413 body_too_large`).

### Errores

| `code` | HTTP | Cuándo |
|---|---|---|
| `invalid_token` | 401 | Sin token, token en la URL, malformado o desconocido |
| `token_revoked` | 401 | La app se desconectó o el dueño la revocó |
| `too_many_attempts` | 429 | Demasiados fallos desde esa dirección; `retry_after` |
| `rate_limited` | 429 | Más de 120 llamadas en un minuto; `retry_after` |
| `invalid_content_type` | 415 | Ni JSON ni `multipart/form-data` |
| `invalid_body` | 400 | JSON roto, no es un objeto, o trae `api_token` |
| `body_too_large` | 413 | Pasa los topes de arriba |
| `invalid_action` | 400 | `action` no existe |
| `invalid_parameter`, `missing_parameter` | 400 | Un parámetro con mal tipo o que falta; `field` dice cuál |
| `internal_error` | 500 | Falló algo en paynani; el `request_id` está en su bitácora |

Las acciones de canales agregan los suyos, en su sección.

### Lo que queda registrado

`state/api_security.jsonl` (modo 600) guarda cada llamada con su `request_id`, el
prefijo del token (`pw_` y 8 caracteres) y la dirección: `call`, `owner_sensitive`
para las acciones delicadas, y los fallos. Nunca el token ni el texto de un mensaje.

### Acciones delicadas

Agregar, quitar o configurar cuentas, crear o revocar API Tokens, vincular o
desvincular WhatsApp, el token de Telegram y el correo fuera del roster. En PaynaniWeb
piden la contraseña; aquí paynani no la pide, porque la pide la app con la suya. Quedan
como `owner_sensitive` en la bitácora, y los correos que le llegan al dueño por ellas
dicen «desde PaynaniWebMT (<nombre de la app>)».

## Instancia

### `GetInstance`

Sin parámetros. Lo que la app necesita para dibujar el marco:

```json
{
  "paynani": {"version": "0.23.0", "commit": "abc1234"},
  "agent": {"name": "Metis", "email": "agente@example.com", "runtime": "claude-code",
            "runtime_label": "Claude Code", "status": "ok"},
  "owner": {"name": "Julian", "email": "dueño@example.com"},
  "channels": {"mail": true, "sms": true, "whatsapp": true, "telegram": false, "webchat": true},
  "languages": ["en-US", "es-ES", "es-MX", "fr-FR", "pt-BR"],
  "client": {"client_id": "w_1a2b3c4d", "name": "…", "app_name": "PaynaniWebMT", "app_version": "0.1.0",
             "paired_at": "…", "last_used_at": "…", "revoked_at": null},
  "now": "2026-11-05T08:00:00+00:00"
}
```

Un canal en `false` no está instalado o no está configurado: la app lo muestra como
PaynaniWeb, sin suponer que todos los canales permiten lo mismo.

### `GetChanges`

Qué cambió desde la última vez, para que la app sólo vuelva a pedir eso.

| Parámetro | |
|---|---|
| `cursor` | El que devolvió la llamada anterior. Vacío la primera vez |

```json
{"cursor": "c1.eyJ…", "changed": ["dashboard", "mail:agente@example.com", "sms"], "reset": false}
```

- Las áreas son `mail:<cuenta>`, `mail:*` (todas las cuentas: rotó la bitácora de
  eventos o salió un correo), `sms`, `whatsapp`, `telegram`, `webchat`, `roster`,
  `agent` y `dashboard`. Si cambió cualquier otra, también cambia `dashboard`.
- Sin cambios, `changed` viene vacío; es una llamada barata, de pocos milisegundos.
- Sin cursor, o con uno que no se entiende, vienen todas las áreas y `reset: true`.
- Guarda siempre el cursor nuevo. Un cambio sale una sola vez, y nada se pierde
  entre dos llamadas: lo que pase mientras responde sale en la siguiente.
- El cursor es opaco: no lo armes ni lo leas.

La app pregunta cada 3 segundos con Webchat o una conversación abierta, y cada 30 en
lo demás.

### `Disconnect`

Sin parámetros. La app se revoca a sí misma («Desconectar» en PaynaniWebMT). Responde
`{"client_id", "revoked_at"}`, y le llega un correo al dueño. Después, el token da
`401 token_revoked`.

### `ListClients`

Sin parámetros (#769). Las apps emparejadas, como «Apps conectadas» en PaynaniWeb,
sin el hash del token:

```json
{"clients": [{"client_id": "w_1d8e33f4", "name": "…", "prefix": "pw_AbCdEfGh", "app_name": "PaynaniWebMT",
              "app_version": "0.1.0", "paired_at": "…", "paired_ip": "…", "last_used_at": "…", "revoked_at": null}]}
```

La que llama también sale en la lista: su `client_id` está en `client` de `GetInstance`.

### `DeleteClient` (delicada)

`client_id`. Borra de la lista para siempre una app **ya revocada** (#769). La bitácora
de la API conserva lo que hizo, por el prefijo de su token. Para revocar una app desde
otra está PaynaniWeb, o `scripts/paynani web clients revoke`.

```json
{"deleted": "w_1d8e33f4"}
```

| Error | Cuándo |
|---|---|
| `409 client_active` | La app sigue activa: primero se revoca |
| `404 not_found` | No existe (o ya se borró) |
| `400 invalid_parameter` | `client_id` no tiene la forma `w_` y 8 hexadecimales |

```bash
curl -s https://<paynani>/api/owner -H "Authorization: Bearer $OWNER" \
  -H 'Content-Type: application/json' -d '{"action": "DeleteClient", "client_id": "w_1d8e33f4"}'
```

## Mensajes de texto, WhatsApp, Telegram y Webchat (A4)

Estas acciones hacen lo mismo que las páginas de PaynaniWeb, con las mismas funciones:
`sms/owner.py`, `web/channel_send.py`, `web/channel_react.py`, `web/channel_media.py` y
`web/channel_link.py`. WhatsApp y Telegram se piden al servicio con `by: web`, como la
web, y no con `by: api`. Así el dueño ve sus conversaciones completas, igual que en
PaynaniWeb. El estado en curso (una vinculación de WhatsApp o el `check` de un token de
Telegram) es de cada app emparejada: otra app no lo ve.

Errores comunes de estas acciones, además de los de [Errores](#errores):
- `503 <canal>_unavailable`: el canal no está configurado o su servicio no contesta.
- `404 not_found`: no hay conversación, mensaje o archivo con esa referencia.
- `400 invalid_parameter` con `field`: un parámetro no tiene la forma esperada.

### Mensajes de texto

| Acción | Parámetros | Responde |
|---|---|---|
| `ListSmsConversations` | `offset` | Lo de `ListSmsConversations` de `/api/agent`, `in_roster` en cada conversación y `phone` (abajo) |
| `GetSmsThread` | `number`, `offset` | Lo de `GetSmsThread` de `/api/agent`, `in_roster` y `phone` |
| `SendOwnerSms` | `number`, `text`, `pause` (bool), `outside_roster_ok` (bool) | `{order_id, number, status: "queued", agent_pause_min, in_roster}` |
| `GetSmsStatuses` | `number` | `{count, offline, items: [{id, status, error}]}`, sólo los mensajes de la web (`w_…`) |
| `ListOptOuts` | | `{opt_outs: [{number, at, by, …}]}`, la más reciente primero |
| `SaveOptOut` / `DeleteOptOut` | `number` | `{number, opted_out, changed}` |

**El objeto `phone`:** `{state, offline_ttl_min, agent_pause_min, per_hour}`.
- `state` puede ser:
  - `ok`;
  - `no_phone`: no hay teléfono emparejado;
  - `old_app`: la app no acepta órdenes del dueño;
  - `no_sms_phone`: el teléfono es sólo Webchat.
- `offline_ttl_min` > 0 dice en cuántos minutos vence una orden si el teléfono sigue sin conexión.

**Números:** se normalizan con la región de la SIM del teléfono, como en la web.

**Errores de `SendOwnerSms`:**
- `409 phone_not_ready` (con `state`);
- `400 invalid_number`, `empty_text`, `text_too_long` o `no_sms_phone`;
- `429 rate_limited` (con `retry_at`), con el tope por hora de la web.

**Fuera del roster (FR-3, FR-A10):** a un número fuera del roster, paynani responde
`403 password_required` (con el `number` ya normalizado) y no manda nada. La app pide
entonces su contraseña y vuelve a llamar con `outside_roster_ok: true`. Así la regla
vive en paynani y no depende de que cada app se acuerde.

```bash
curl -s https://<túnel>/api/owner -H "Authorization: Bearer $PW" -H 'Content-Type: application/json' \
  -d '{"action":"SendOwnerSms","number":"55 1111 2222","text":"Ya salió tu pedido","pause":true}'
```

### WhatsApp

| Acción | Parámetros | Responde |
|---|---|---|
| `GetWhatsAppStatus` | | `{configured: false}`, o `{configured: true, state, me, since, linking, …, link, link_ended}` |
| `ListWhatsAppConversations` | `limit` (1–100), `before` | `{threads, next_before}` |
| `GetWhatsAppThread` | `number`, `limit`, `before` | El hilo del servicio: `{number, name, in_roster, can_reply, messages, next_before}` |
| `SendWhatsApp` | `number`, `text`, `reply_to`, archivos (multipart) | `{sent: true, …}` |
| `ReactWhatsApp` | `ref`, `emoji` («» quita la tuya) | `{reactions}` |
| `GetWhatsAppMedia` | `ref`, `kind` (`image` o `file`), `index` (fotos mandadas desde la web) | Los bytes ([Archivos](#archivos)) |
| `LinkWhatsApp` | `mode` (`qr` o `code`), `number` (E.164, con `code`) | `{link_id, code?, qr_svg?, expires_in_s, …}` |
| `GetWhatsAppLinkCode` | | `{link: {state, mode, qr_svg?, expires_in_s, …} \| null, ended}` |
| `CancelWhatsAppLink` | | `{canceled: true}` |
| `UnlinkWhatsApp` | `confirm: true` | `{unlinked: true, remote}` |

- **La cita:** `reply_to` sólo va si es un mensaje de WhatsApp (`wa:…` o `wo_…`) y el
  servicio cita (`replies` en el estado). Si no, el mensaje sale sin cita.
- **Archivos:** hasta 10 por mensaje, con los topes de la web. Se suben al núcleo antes
  de mandar.
- **Errores de `SendWhatsApp`:**
  - el código del servicio: `not_allowed`, `not_started`, `409 not_connected`,
    `429 rate_limited` o `504 timeout`;
  - el de los archivos: `too_many`, `too_big`, `bad_type`…;
  - `504 send_unknown` si un corte por tiempo con archivos no dice si salieron. Revisa
    el hilo antes de repetir.

  `sent` trae los nombres de los archivos que sí salieron.
- **Errores de `ReactWhatsApp`:**
  - `404 not_found` si el mensaje o el canal no reaccionan;
  - `404 message_too_old` si el mensaje no tiene id en WhatsApp (#707).
- **El código de vinculación** sólo viaja en la respuesta de `LinkWhatsApp`. El QR se
  pide con `GetWhatsAppLinkCode` mientras dure. Llega ya dibujado como `qr_svg`, con
  `sms/qr.py` y sin `<title>`, para que la app lo valide contra esa forma fija. El texto
  del QR nunca sale de paynani. **Errores:**
  - `409 already_linked`;
  - `400 invalid_number` o `invalid` (`field: mode`).
- **Acciones delicadas:** `LinkWhatsApp`, `CancelWhatsAppLink` y `UnlinkWhatsApp`.

```bash
curl -s https://<túnel>/api/owner -H "Authorization: Bearer $PW" \
  -F action=SendWhatsApp -F number=+15550100001 -F text='La factura' -F files=@factura.pdf
curl -s https://<túnel>/api/owner -H "Authorization: Bearer $PW" -H 'Content-Type: application/json' \
  -d '{"action":"GetWhatsAppMedia","ref":"wa:…","kind":"image"}' -o foto.jpg
```

### Telegram

| Acción | Parámetros | Responde |
|---|---|---|
| `GetTelegramStatus` | | `{configured: false, owner_telegram}`, o `{configured: true, state, bot_username, since, counters, …, check}` |
| `ListTelegramConversations` | `limit`, `before` | `{threads, next_before}` |
| `GetTelegramThread` | `thread` (`t_…`), `limit`, `before` | El hilo del servicio |
| `SendTelegram` | `thread`, `text`, `reply_to`, archivos (multipart) | `{sent: true, …}` |
| `ReactTelegram` | `ref`, `emoji` | `{reactions}` |
| `GetTelegramMedia` | `ref`, `kind`, `index` | Los bytes |
| `SetupTelegram` | `token`, `bot_username`, `owner_telegram`, `confirm_dedicated` | `{bot_username, owner_saved, started}` |
| `CheckTelegramToken` | `token` | `{bot_username, same_token, webhook}` |
| `ApplyTelegramToken` | `confirm_dedicated`, `confirm_webhook` | `{result: "applied" \| "unchanged", bot_username}` |
| `CancelTelegramToken` | | `{canceled: true}` |

- **`SetupTelegram`** es la configuración inicial (como `paynani telegram setup`).
  Guarda el Telegram del dueño en su fila del roster (#682); `owner_saved: false` dice
  que hay que agregarlo desde Roster. **Errores:**
  - `409 already_configured`;
  - `400 owner_invalid`, `owner_row` u `owner_taken` (con `name`);
  - los de `setup.initial` (`502` si Telegram no contesta).
- **Cambiar el token** son dos pasos (FR-10): `CheckTelegramToken` y luego
  `ApplyTelegramToken`. El `check` se queda en paynani, 5 minutos, y es de esta app.
  `GetTelegramStatus` lo devuelve en `check` mientras siga vigente. **Errores:**
  - `400 token_format` o `token_rejected`;
  - `409 check_expired`;
  - `400 missing_field` (`field`);
  - `409 rollback` (`reason`).
- **Acciones delicadas:** `SetupTelegram`, `CheckTelegramToken` y `ApplyTelegramToken`.
  El correo al dueño dice «desde PaynaniWebMT (<nombre>)».

### Webchat

| Acción | Parámetros | Responde |
|---|---|---|
| `GetWebchatThread` | `since` o `before` (`w_…`), `limit` (1–100, 20 por omisión) | `{messages, next_before, typing, draft, replies, reactions}` |
| `SendWebchat` | `text`, `reply_to` (`w_…`), archivos (multipart, hasta 10) | `{message}` |
| `ReactWebchat` | `ref` (`w_…`), `emoji` | `{reactions}` |
| `GetWebchatFile` | `ref` (`f_…`) | Los bytes |
| `GetAgentTyping` | | `{typing, draft}` |

- **Lo nuevo:** con `since`, sólo los mensajes posteriores (para el polling, junto con
  `GetChanges`). Con `before`, la página anterior.
- **`replies` y `reactions`** dicen si este paynani ya cita y reacciona en Webchat.
- **Cada mensaje** trae `id`, `dir`, `by`, `at`, `text`, `files` (`{n, name, kind, size, ref}`),
  `reply_to` y `reactions`.
- **Errores de `SendWebchat`:** los del almacén (`empty`, `too_big`, `bad_type`, …).

```bash
curl -s https://<túnel>/api/owner -H "Authorization: Bearer $PW" -H 'Content-Type: application/json' \
  -d '{"action":"GetWebchatThread","since":"w_0123456789abcdef0123456789abcdef"}'
```

## Correo (A3, #721)

Lo mismo que «Email Accounts» y «Nuevo correo» de PaynaniWeb. `ListAccounts`, `ListMail`,
`GetMailThread`, `AddAccount` y `RemoveAccount` son las acciones de `/api/agent`
([PAYNANI_API.md](PAYNANI_API.md)), con los mismos parámetros, respuestas y errores, sin
permisos: el dueño puede todo. La cuenta del agente es `account: "main"`.

```bash
curl -sS https://<gateway>/api/owner -H 'Authorization: Bearer pw_…' -H 'Content-Type: application/json' \
  -d '{"action": "ListMail", "account": "main", "offset": 0}'
```

- `AddAccount` y `RemoveAccount` son delicadas: el aviso al dueño dice
  «desde PaynaniWebMT (<nombre>)» en lugar del API Token.
- `ListAccounts` trae además, en cada cuenta, lo que muestran las pantallas de correo:
  `from_name`, el nombre con que escribe (vacío si no tiene), y `signed`, `true` si tiene
  firma.
- En `GetMailThread`, un mensaje que no se pudo leer trae, junto a `error` (el código),
  `error_detail`: un dato sin secretos, como `imap.example.com: timed out`, o vacío.
- Los errores `400` y `503` de `SendOwnerMail` y `SaveMainAccountConfig` que vienen de una
  regla de PaynaniWeb traen `detail` aparte del `message`, para que la app arme el texto en
  su idioma. Puede venir vacío.

### `SendOwnerMail` (delicada)

El correo que escribe el dueño, como «Nuevo correo» (#590, #591). paynani lo manda desde la
cuenta y lo guarda en Enviados.

| Parámetro | |
|---|---|
| `account` | `main` o el id de una cuenta adicional |
| `to`, `cc`, `bcc` | Direcciones separadas por comas |
| `subject`, `text` | El asunto y el cuerpo (texto) |
| `confirm_outside` | `true` para mandar aunque haya destinatarios fuera del roster de esa cuenta |

```json
{"account": "main", "sent": true, "message_id": "<…>", "outside_roster": [], "sent_copy": "saved", "notice": "skipped"}
```

- Si alguien no está en el roster de la cuenta y no viene `confirm_outside: true`, responde
  `409 outside_roster` con `outside` (la lista) y no manda nada. La app pide su contraseña
  y vuelve a llamar con `confirm_outside: true`. Cuando sale a alguien fuera del roster, al
  dueño le llega el aviso de siempre.
- Una dirección o un campo inválido da `400` con el código de PaynaniWeb: `invalid_address`,
  `no_recipients`, `too_many`, `subject`, `text` o `unknown_account`. Sin el servicio de
  correo, `503 not_available`.
- `502 unknown_outcome`: el envío falló a la mitad y pudo haber salido. Revisa Enviados antes
  de reintentar. `502 send_failed`: el servidor SMTP lo rechazó.

### `GetMainAccountConfig`

La configuración de la cuenta del agente, como «Configuración»: `config` (servidores,
puertos, nombre…, **sin** la contraseña del buzón), `fields` (los que se pueden cambiar) y
`rev`, la huella de lo guardado.

### `SaveMainAccountConfig` (delicada)

| Parámetro | |
|---|---|
| `rev` | El de `GetMainAccountConfig` |
| uno o más de `fields` | El valor nuevo. Los que no vienen quedan como estaban |
| `new_password` | Opcional: la contraseña nueva del buzón |

```json
{"changed": ["AGENT_EMAIL_FROM_NAME"], "ready": "connected", "recovered": false, "probe": […]}
```

- `409 stale`: alguien cambió la configuración después de leerla. Vuelve a leer.
- paynani prueba IMAP y SMTP, guarda `.env` y Himalaya juntos y reinicia el listener. Si algo
  falla, deshace el cambio y responde `probe_failed`, `write_failed`, `restart_failed` o
  `not_ready`, con `rollback` (`ok` o `failed`), `probe` y `field_errors`.
- `ready`: `connected` (volvió), `waiting` (todavía no confirma) o vacío (no hizo falta
  reiniciar). Al dueño le llega un correo con lo que cambió.

## Roster y reglas (A3, #721)

`ListRoster`, `SaveRosterContact`, `DeleteRosterContact`, `GetRules`, `SaveRules`,
`GetDefaultRules`, `SaveDefaultRules` y `GetCatchAll` son las de `/api/agent`, sin permisos.
`SaveCatchAll` también, pero sin el permiso por canal: el dueño guarda el Catch-All de
`sms`, `whatsapp` o `telegram`.

```bash
curl -sS https://<gateway>/api/owner -H 'Authorization: Bearer pw_…' -H 'Content-Type: application/json' \
  -d '{"action": "SaveCatchAll", "channel": "whatsapp", "enabled": true, "text": "Avísame de los códigos.", "etag": "…"}'
```

### `SaveRosterContact` y los tipos Company y Service (PRD #781)

`type` acepta `Human`, `AI Agent`, `Company` y `Service` desde paynani 0.27.0. Una app
que los ofrece manda también `types`, la lista de tipos de su select:

```json
{"action": "SaveRosterContact", "row": 4, "name": "Netflix", "email": "info@netflix.example",
 "type": "Human", "types": ["Human", "AI Agent", "Company", "Service"], "etag": "…"}
```

Sin `types`, un contacto `Company` o `Service` que llega como `Human` (o sin tipo)
conserva su tipo: así una versión anterior de la app no lo cambia sin querer al guardar
otro campo (`SMS_GATEWAY.md` §11, `roster.save`). Para saber si el paynani conectado
acepta los tipos nuevos, la app mira su versión (≥ 0.27.0).

### `SaveRosterContact` y la columna Telegram

Además de lo de `/api/agent`, acepta `telegram`, el campo «Telegram» del formulario de
PaynaniWeb:

- Con un `@usuario` o un id numérico, lo guarda (y agrega la columna si el roster no la
  tiene).
- Vacío, lo borra.
- Sin `telegram` en el pedido, la fila conserva el suyo.
- Un valor que no es `@usuario` ni id responde `400 invalid` con `field: "telegram"`.

Una app del dueño ve y escribe el id numérico de Telegram, como PaynaniWeb: es la misma
pantalla con el mismo dueño. `ListRoster` devuelve en cada contacto `telegram`, la columna
tal cual (`@usuario`, el id o vacío). PaynaniApp y `/api/agent` siguen sin ver el id: les
llega `has_telegram` y `telegram_username`, y sólo escriben un `@usuario`.

En el registro de cambios del roster y en `updated_by` de las reglas, lo que hace una app
del dueño queda como `owner:<client_id>:<dirección>`, no como un token de agente.

### `PreviewRules`

Cómo quedan unas reglas sin guardarlas (la vista previa de PaynaniWeb).

| Parámetro | |
|---|---|
| `text` | Las reglas, con su encabezado `---` |
| `general` | `true` para las generales (`rules/default.md`) |
| `row`, `roster_etag`, `account` | Para las de un contacto, como en `GetRules` |

`{"effective": "…"}`: el texto que leería el agente, ya con las generales. Un encabezado
inválido da `400` con el código y el campo, como `SaveRules`.

## Dashboard y Agente (A3, #721)

### `GetDashboard`

`account` opcional (para la tarjeta de correo de esa cuenta). Responde `dashboard`, lo que
arma `dashboard.py` para la página de inicio, y `numbers`, lo mismo que `/dashboard.json`.
Usa la misma caché de 60 s que la web, así que pedirlo seguido no cuesta.

### `GetAgent`

Sin parámetros. `{"agent": {…}}`: la página del agente (#644), con su estado, el harness, la
actividad del día y los canales.

## API Tokens (A3, #721)

Los tokens `pn_` de los agentes, como la pantalla «API Tokens». El `id` de un token es el que
usa la web en sus direcciones; el secreto sólo sale al crearlo.

### `ListApiTokens`

`{"tokens": [{"id", "name", "prefix", "permissions", "limits", "agent_replies", "created_at",
"expires_at", "last_used_at", "revoked_at", "status"}]}`. `status` es `active`, `expired` o
`revoked`.

### `GetApiToken`

`id`. El token, más `sms_today` (los SMS que mandó hoy, hora UTC). `404 not_found` si no existe.

### `CreateApiToken` (delicada)

| Parámetro | |
|---|---|
| `name` | Hasta 100 caracteres |
| `permissions` | Lista: `read`, `telegram.read`, `sms.send`, `roster.write`, `accounts.write`, `catchall.sms.write`, `catchall.whatsapp.write`, `catchall.telegram.write` |
| `expiry` | `5m`, `1h`, `1d`, `7d`, `never` o `custom` |
| `custom` | Con `expiry: "custom"`: la fecha ISO 8601, en el futuro |
| `sms_per_hour`, `sms_per_day` | De 1 a 100000. Por omisión, 60 y 500 |
| `agent_replies` | `true` si el agente contesta las respuestas a sus SMS |

```json
{"token": {"id": "…", "name": "Plantako", "status": "active", …}, "secret": "pn_…"}
```

`secret` no se vuelve a ver: paynani guarda su SHA-256. Algo inválido da
`400 invalid_token_values`.

### `RevokeApiToken` (delicada) y `SetApiTokenAgentReplies`

`id`, y para el segundo `agent_replies` (`true` o `false`). Responden el token como queda.
Un token que no existe o ya está revocado da `404 not_found`.

### `DeleteApiToken` (delicada)

`id`. Borra un token **vencido o revocado** de la lista para siempre (#760). La bitácora
de la API conserva lo que hizo, por prefijo.

```json
{"deleted": "<id>"}
```

| Error | Cuándo |
|---|---|
| `409 token_active` | El token sigue activo: primero `RevokeApiToken` |
| `404 not_found` | No existe (o ya se borró) |

```bash
curl -s https://<paynani>/api/owner -H "Authorization: Bearer $OWNER" \
  -H 'Content-Type: application/json' -d '{"action": "DeleteApiToken", "id": "<id>"}'
```

## Archivos

- **Subir:** la acción que acepta archivos se llama con `multipart/form-data`: los
  parámetros como campos y los archivos como partes con `filename`.
- **Bajar:** las acciones de archivos (`GetWebchatFile`, `GetWhatsAppMedia`,
  `GetTelegramMedia`) responden los bytes, no JSON: `application/octet-stream`,
  `Content-Disposition: attachment` con el nombre limpio, `Cache-Control: no-store`,
  `Content-Security-Policy: sandbox` y `X-Request-Id`. Los errores siguen en JSON.

## Para quien agrega acciones (A3, A4)

Las acciones viven en módulos que se registran en `scripts/paynani_lib/web/owner_api.py`
(ver su docstring). Llaman a la misma función que la página de PaynaniWeb; si esa
lógica está mezclada con el HTML, primero se separa en un servicio. Cada acción nueva
agrega su sección aquí, con parámetros, respuesta, errores y un `curl`, y su prueba
`scripts/test_owner_api_*.py`.
