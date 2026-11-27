# social-service

[![Cobertura de unit tests](https://github.com/tds-gx-2s2026/social-service/raw/badges/coverage.svg)](https://github.com/tds-gx-2s2026/social-service/actions/workflows/ci.yml)

Microservicio social de UdeSA-X: follows y solicitudes de follow, bloqueos, silenciados, denuncias y listas. Python/FastAPI + SQLAlchemy + PostgreSQL.

Las reglas para trabajar en el repo están en [AGENTS.md](AGENTS.md).

## Levantar el servicio localmente

### Requisitos

- Python 3.11
- Docker Desktop (para PostgreSQL)

### Primera instalación

```bash
git clone https://github.com/tds-gx-2s2026/social-service.git
cd social-service
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

`.env` contiene la configuración de desarrollo local (credenciales de Postgres, URL de
`identity-service`, base de datos de test). Git lo ignora; no subir credenciales reales.

### Levantar PostgreSQL

```bash
docker compose up -d
docker compose ps
```

El healthcheck (`pg_isready`) debe marcar el contenedor `social-postgres` como `healthy` antes
de que el servicio pueda conectarse.

### Migraciones

El esquema se versiona con Alembic. Para aplicar las migraciones pendientes:

```bash
alembic upgrade head
```

Para generar una migración nueva después de modificar `app/models.py`:

```bash
alembic revision --autogenerate -m "descripcion del cambio"
```

### Levantar el servicio

```bash
uvicorn app.main:app --reload
```

### Healthcheck

```bash
curl http://localhost:8000/health
```

Debe responder `{"status": "ok"}`. El healthcheck de PostgreSQL vive en `docker-compose.yml`
(`pg_isready`); el de la aplicación es el endpoint `GET /health` de arriba.

### Configuración

Toda la configuración (credenciales de base de datos, URL de `identity-service`, timeouts) se
recibe por variables de entorno — ver `.env.example` para la lista completa. Nada queda
hardcodeado en el código.

## Observabilidad

Apagada por defecto; sólo `OTEL_ENABLED=true` inicializa OpenTelemetry. Emite
traces HTTP entrantes, httpx saliente y PostgreSQL vía SQLAlchemy, correlacionados
por W3C TraceContext (sin baggage), `http.server.requests` y
`http.server.request.duration` (segundos, por ruta plantilla), y logs JSON a stdout
y OTLP. `/health` queda excluido. No exporta SQL, parámetros, headers, bodies ni
excepciones. stdout y OTLP reciben los mismos logs saneados: plantilla sin interpolar (o un
texto fijo para uvicorn y librerías), `logger` y, si hay excepción, `error_type` y
`error_code` (por ejemplo SQLState o errno), nunca argumentos ni el texto de la excepción.
El outbox no guarda contexto: sus llamadas en segundo plano crean traces propios.
El cierre de los SDKs tiene un tope total de 5 s.

| Variable | Default / uso |
|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Base HTTPS de Grafana, sin credenciales, query ni fragmento; se agrega `/v1/{traces,metrics,logs}` |
| `OTEL_EXPORTER_OTLP_AUTHORIZATION` | `Basic <base64>`; header del exporter, sin usar `OTEL_EXPORTER_OTLP_HEADERS` |
| `OTEL_TRACES_SAMPLER_ARG` | `1`, ratio raíz entre 0 y 1; respeta el muestreo del padre |
| `OTEL_DEPLOYMENT_ENVIRONMENT` | `production` |
| `APP_VERSION` | `unknown`; en EKS toma el SHA de la label del pod |

El deploy usa la variable de GitHub `OTEL_ENABLED` (default `false`) y los Secrets
`GRAFANA_OTLP_ENDPOINT` y `GRAFANA_OTLP_AUTHORIZATION`, inyectados desde el Secret
del servicio. Con telemetría habilitada, configuración inválida impide el arranque
sin imprimir valores. Contrato: [ADR 0009](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/adr/0009-observabilidad-en-grafana-cloud.md).

## Testing

Este proyecto sigue la pirámide de testing vista en la materia: muchos unit tests rápidos y
aislados en la base, menos integration tests que validan contra colaboradores reales arriba.

### Unit tests

Aíslan la lógica de decisión de cada endpoint reemplazando sus colaboradores externos —la sesión
de base de datos y las llamadas a `identity-service`— por **dobles de prueba** (`unittest.mock`).
Corren en milisegundos, sin Postgres ni `identity-service` real levantados.

Cada test sigue el patrón **AAA (Arrange / Act / Assert)**: se arma el escenario con datos y
dobles de prueba, se ejecuta la acción bajo prueba, y se verifica el resultado.

Los dobles usados son en su mayoría **stubs**: devuelven una respuesta fija y controlada
(por ejemplo, "Identity dice que esta cuenta es privada") sin verificar cómo fueron llamados.
Donde el test necesita confirmar que una interacción ocurrió (por ejemplo, que se llamó a
`db.commit()` una sola vez), el doble actúa como **mock**.

```bash
docker build -f Dockerfile.test -t social-service-tests .
docker run --rm \
  -e DATABASE_URL=postgresql://unused:unused@localhost:5432/unused \
  -e INTERNAL_API_KEY=local-test-key \
  social-service-tests pytest tests/unit/
```

Con cobertura (mínimo acordado: 85% sobre unit tests):

```bash
docker run --rm \
  -e DATABASE_URL=postgresql://unused:unused@localhost:5432/unused \
  -e INTERNAL_API_KEY=local-test-key \
  social-service-tests pytest tests/unit/ --cov=app \
    --cov-report=term-missing --cov-fail-under=85
```

### Integration tests

Verifican que el servicio se integra correctamente con sus colaboradores reales: PostgreSQL (vía
Docker Compose) e `identity-service` real corriendo en `localhost:8080`. Prueban constraints de
base de datos, persistencia real, y el contrato HTTP contra Identity tal como se comporta en
producción.

Requieren tener levantados, además de `social-service`:

```bash
# En este repo
docker compose up -d

# En el repo de identity-service
docker compose up -d
```

Correrlos:

```bash
docker run --rm --network host --env-file .env \
  social-service-tests pytest tests/integration/
```

### Toda la suite

```bash
docker run --rm --network host --env-file .env social-service-tests pytest
```

### Lint y formato

El proyecto usa [Ruff](https://docs.astral.sh/ruff/) para lint y formato, en un único config
(`pyproject.toml`).

```bash
docker run --rm social-service-tests ruff check app/ tests/
docker run --rm social-service-tests ruff format --check app/ tests/
```

## Estructura de tests

tests/
unit/ # sin Postgres ni Identity reales, dobles de prueba, rápidos
integration/ # Postgres e Identity reales, verifican persistencia y contratos


Los tests son independientes entre sí: cada uno limpia o no depende de datos dejados por otro.
Los integration tests limpian las tablas relevantes después de cada test (ver
`tests/integration/conftest.py`).
## Pipeline de CI

El workflow (`.github/workflows/ci.yml`) corre en cada Pull Request y en pushes a `main`, con
tres jobs, más un cuarto que sólo corre en `main` (`coverage-badge`, abajo):

### 1. `lint`
Construye `Dockerfile.test` y corre dentro del contenedor:
```bash
docker run --rm social-service-tests ruff check app/ tests/
docker run --rm social-service-tests ruff format --check app/ tests/
```
Falla si hay errores de lint o si algún archivo no está formateado según `pyproject.toml`.

### 2. `unit-tests`
Corre la suite de unit tests con cobertura:
```bash
docker run --rm social-service-tests pytest tests/unit/ --cov=app --cov-fail-under=85
```
Falla si algún test rompe, o si la cobertura total cae por debajo del 85%. No requiere Postgres
ni `identity-service`: usa un `DATABASE_URL` dummy solo para que el módulo pueda importarse.

### 3. `integration-tests`
Corre después de que `lint` y `unit-tests` pasen. Este job es más pesado porque levanta el
entorno completo dentro del propio pipeline:

- Clona este repo y, por separado, `identity-service` (repo privado — requiere el secret
  `IDENTITY_SERVICE_PAT`, un fine-grained token con permiso de lectura sobre `identity-service`).
- Levanta PostgreSQL de `social-service` vía `docker compose`, crea la base de test, y corre las
  migraciones de Alembic.
- Levanta MailHog y `identity-service` real (build + run vía su propio `docker-compose.yml`),
  necesarios porque los integration tests registran y verifican usuarios reales contra Identity.
  Nombra los servicios (`identity-service mailhog`): un `up` sin nombres arranca también los
  runners de tests de Identity, y uno de sus tests borra el schema `public` de esa misma base
  mientras corren los de social.
- Si el job falla, muestra los logs de `identity-service` y de su Postgres.
- Espera a que `identity-service` responda en `/actuator/health` antes de arrancar.
- Corre `pytest tests/integration/` dentro de `social-service-tests`.

Este job no depende de que exista un ambiente de `identity-service` desplegado en otro lado — lo
levanta él mismo, así el pipeline es autocontenido.

### 4. `coverage-badge` (sólo en push a `main`)
Publica el badge del principio de este README en la rama `badges`. Muestra el total de cobertura
de los unit tests en `main` que imprime pytest-cov en `unit-tests` (`Total coverage: …%`), leído
de `coverage.json`. `--cov-fail-under=85` compara ese total redondeado a entero (con `round` de
Python, que en 84.5 exacto redondea a 84), así que con más de 84.5% y menos de 85% el job pasa y
el badge muestra el valor exacto en rojo. Corre sólo si `unit-tests`
pasó, es el único job con permiso de escritura (`GITHUB_TOKEN`, sin secrets nuevos) y los PRs no
actualizan el badge (udesa-x#220). El script que lo publica tiene tests
(`.github/scripts/coverage-badge.test.sh`) que corren al final de `unit-tests` en cada PR.

### Requisitos para que el pipeline funcione

- Secret `IDENTITY_SERVICE_PAT` configurado en **Settings → Secrets and variables → Actions**
  del repo, con un fine-grained PAT con permiso de solo lectura sobre `identity-service`.

## Despliegue en Kubernetes

El servicio corre en el cluster EKS `tds-cluster` (namespace `tds-group-2`). Los
manifiestos viven en `k8s/` y los aplica el pipeline de CD: `configmap.yaml`,
`secret.template.yaml` (renderizado con `envsubst` desde GitHub Secrets),
`deployment.yaml` y `service.yaml`. El namespace y el Ingress viven en
[`udesa-x/k8s/`](https://github.com/tds-gx-2s2026/udesa-x/tree/main/k8s) y los
aplica un docente.

- **Imagen**: `172786533418.dkr.ecr.us-east-2.amazonaws.com/tds-group-2/social-service:latest`,
  construida con el `Dockerfile` productivo (`Dockerfile.test` sigue siendo la de
  CI), con `imagePullPolicy: Always`.
- **Base de datos**: PostgreSQL 18 en Amazon RDS (`tds-group-2-db`, privada,
  en la VPC del cluster), base `social_db` con el rol `social_owner`
  ([udesa-x#254](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/254-migracion-rds.md)).
  La connection string llega por el GitHub Secret `DATABASE_URL` y usa
  `sslmode=verify-full`: además de cifrar, la app comprueba que el servidor es
  la instancia RDS, contra las CA de us-east-2 que la imagen trae en
  `/app/certs/rds-us-east-2-bundle.pem` (`config/rds/` en el repo):

  ```text
  postgresql://social_owner:<contraseña>@tds-group-2-db.cze2woweg3po.us-east-2.rds.amazonaws.com:5432/social_db?sslmode=verify-full&sslrootcert=/app/certs/rds-us-east-2-bundle.pem
  ```

  El bundle sale de `https://truststore.pki.rds.amazonaws.com/us-east-2/us-east-2-bundle.pem`.
  `tests/unit/test_rds_ca_bundle.py` falla si deja de incluir la CA vigente de
  la instancia (`rds-ca-rsa4096-g1`) o si incluye CA de otras regiones.
- **Migraciones**: el initContainer `migrate` usa la misma imagen y corre
  `alembic upgrade head` antes de levantar la app. Si falla, la app no arranca y
  el error se ve con `kubectl logs <pod> -c migrate -n tds-group-2`.
- **Probes**: liveness TCP (una base caída no se arregla reiniciando el pod) y
  readiness sobre `/health` con `timeoutSeconds: 3`, porque hace un `SELECT 1`
  contra Neon.
- **Recursos**: requests `100m / 128Mi`, limits `500m / 512Mi`.

El `.dockerignore` no puede excluir `tests/`: el CI construye la imagen de tests
con `docker build -f Dockerfile.test .` desde el mismo contexto.

## Contrato social de perfil

`GET /profiles/{userId}/social` requiere el Bearer del visitante. Devuelve
`followersCount`, `followingCount`, `viewerFollowStatus` y `canViewPosts`.
El viewer siempre se deriva del token validado. Una cuenta privada sólo habilita
posts para su dueño o un follow `ACCEPTED`; `PENDING` no alcanza. Un bloqueo en
cualquier dirección responde `404` para no revelar la existencia del perfil.

Este endpoint no devuelve identidad ni publicaciones: esas fuentes de verdad
siguen en Identity y Post.

### Fuente de verdad de los contadores

Las filas de `follows` con estado `ACCEPTED` son la única fuente de verdad de
`followersCount` y `followingCount`. Los contadores se derivan al leer y nunca se
persisten en paralelo, por lo que follow, unfollow, aceptación y cualquier limpieza
de relaciones por bloqueo o eliminación de cuenta quedan reflejados en la siguiente
consulta sin una segunda escritura que pueda fallar o producir valores negativos.

La migración `c7d4e2a91f30` elimina la antigua proyección `user_stats` y conserva
intactas las relaciones existentes. Por eso los datos previos se reconcilian
automáticamente al desplegar: no hace falta recrear cuentas ni relaciones.

## Contratos internos para Feed

`GET /internal/feed-authors` recibe el mismo Bearer del usuario final y devuelve
`{"authorIds": [...], "suggestionIds": [...]}` con sus follows `ACCEPTED` y
hasta cinco cuentas populares todavía no seguidas. Excluye relaciones pendientes
y usuarios bloqueados en cualquiera de las dos direcciones. El viewer se deriva
del token validado; el endpoint no acepta un `viewerId` enviado por el cliente.

`GET /internal/lists/{list_id}/feed-authors` (Bearer del usuario final) devuelve
`{"authorIds": [...], "mutedAuthorIds": [...]}`, ambos ordenados, para que
post-service arme el feed de una lista personalizada. Incluye solo miembros de la
lista que el viewer sigue con follow `ACCEPTED` y sin bloqueo en ninguna
direccion; los miembros silenciados salen de `authorIds`. `mutedAuthorIds` trae
todos los silenciados del viewer (no solo miembros), igual que
`/internal/feed-authors`, para que post descarte también los reposts cuyo
original es de un silenciado. Responde `404 "List not found"` si la lista no existe o
no es del viewer.

`DELETE /follows/{userId}` elimina inmediatamente una relación `ACCEPTED` o
`PENDING`, sin confirmación, y devuelve los contadores derivados después de la
transacción: `viewerFollowingCount` y `targetFollowersCount`. La siguiente
consulta a `feed-authors` deja de incluir al usuario eliminado.

## Contadores para el Backoffice

`GET /internal/users/{user_id}/follow-counts` devuelve
`{"followers": 7, "following": 3}` para el detalle de usuario del Backoffice
([udesa-x#53](https://github.com/tds-gx-2s2026/udesa-x/issues/53)). Lo llama
Identity con `X-Internal-Api-Key`. Cuenta sólo follows `ACCEPTED`, igual que el
perfil público, y un id sin relaciones devuelve ceros: si el usuario existe lo
decide Identity.

## Eventos para notificaciones (outbox)

Cuando alguien gana un seguidor, social deja el evento `social.follow.accepted` en la tabla `notification_outbox`, **en la misma transacción** que el follow (H1, [udesa-x#45](https://github.com/tds-gx-2s2026/udesa-x/issues/45); diseño en la [spec #65](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/65-base-de-notificaciones.md)). Pasa en tres lugares:

- `POST /follows/{userId}` a una cuenta pública;
- `POST /follow-requests/{requesterId}/approve` (sólo la aprobación que acepta la fila; reaprobar no lo repite);
- `POST /internal/users/{userId}/accept-pending-follows`, un evento por cada solicitante.

Un proceso dentro del servicio manda los pendientes cada `OUTBOX_DISPATCH_INTERVAL_SECONDS` (5 por defecto) a `POST {NOTIFICATION_SERVICE_URL}/internal/events`, con `X-Internal-Api-Key`:

- antes de mandar, pide a identity el handle del seguidor (`/internal/users/profiles`, de a 50);
- con un `2xx` marca el evento como enviado; si falla, reintenta a los 5 s, 30 s, 2 min y después cada 10 min, sin tope;
- si identity no devuelve al seguidor (cuenta eliminada o suspendida), descarta el evento;
- los enviados se borran a los 7 días.

**Sin `NOTIFICATION_SERVICE_URL` el proceso no arranca** y los eventos se acumulan: social se puede desplegar antes que notification-service.

## Eliminación de cuenta

`POST /internal/users/{user_id}/deleted` es el aviso que manda Identity cuando
un usuario elimina su cuenta. Requiere el header `X-Internal-Api-Key`, igual que
el resto de los contratos servicio a servicio.

Borra **todas** las relaciones de follow del usuario en ambas direcciones (tanto
donde es seguidor como donde es seguido), sin importar si estaban `ACCEPTED` o
`PENDING`, y devuelve `{"deletedFollows": <n>}`. Es idempotente: una segunda
llamada responde `200` y borra `0`.

No toca `blocks`: un bloqueo es una decisión de un tercero que sigue siendo suya.
Tampoco toca `follow_request_log`, que es el ledger de rate limit de solicitudes,
no un almacén de relaciones.

No hay reparación de contadores: como se derivan de los follows `ACCEPTED`
(ver "Fuente de verdad de los contadores"), borrar las relaciones los corrige
por construcción.

## Credencial entre servicios

Social consulta la privacidad mediante `GET /internal/users/{userId}` de
Identity. Para esa llamada debe configurarse `INTERNAL_API_KEY` con el mismo
secreto que usa Identity; Social lo envía sólo en el header
`X-Internal-Api-Key`. Si falta la variable, la operación falla cerrada con 503.

## Bloqueo de usuarios

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| POST | `/blocks/{userId}` | Bearer | Bloquea al usuario y elimina los follows entre ambos, en las dos direcciones y en cualquier estado. Idempotente. `400` si es uno mismo, `404` si el usuario no existe. |
| DELETE | `/blocks/{userId}` | Bearer | Levanta el bloqueo propio. No restaura los follows eliminados. `404` si no existía. |
| GET | `/blocks?cursor=` | Bearer | Lista paginada (20) de bloqueados, hidratada contra Identity. |
| GET | `/internal/users/{viewerId}/blocked-ids` | `X-Internal-Api-Key` | Set bidireccional de ids bloqueados del viewer. Lo consume identity-service para filtrar `GET /users/search`. Tope de 1000 ids, con `truncated: true` al superarlo. |
| GET | `/internal/users/{a}/relationship/{b}` | `X-Internal-Api-Key` | `{ "mutualFollow": bool, "blocked": bool, "aFollowsB": bool, "bFollowsA": bool }` entre dos usuarios. Lo consumen messaging-service para los mensajes directos ([#135](https://github.com/tds-gx-2s2026/udesa-x/issues/135)) y post-service para decidir si notifica una mención ([#108](https://github.com/tds-gx-2s2026/udesa-x/issues/108)): solo si no hay bloqueo y, si el autor `a` es privado, el mencionado `b` lo sigue (`bFollowsA`). `blocked` es verdadero si hay un bloqueo en cualquier sentido; `aFollowsB` y `bFollowsA` dicen si hay un follow aceptado en cada sentido y `mutualFollow` es que estén los dos (una solicitud pendiente no cuenta). Informa los hechos por separado: cada servicio decide y un bloqueo gana. |

Un bloqueo en cualquier dirección hace que el otro usuario responda `404` en
`GET /profiles/{id}/social` y en `POST /follows/{id}`, y lo excluye de
`/internal/feed-authors`. El usuario bloqueado nunca recibe una notificación
(CA.1): social no publica ningún evento de bloqueo.

### Cuerpos de respuesta

`POST /blocks/{userId}` responde `201` con el bloqueo. Ojo: estos campos van en
`snake_case`, a diferencia del listado.

```json
{
  "id": "0f6c...",
  "blocker_id": "1a2b...",
  "blocked_id": "3c4d...",
  "created_at": "2026-09-20T14:03:11.482913+00:00"
}
```

Al repetir el `POST` sobre un bloqueo que ya existe devuelve `201` con **el mismo
`id`** del bloqueo original, y de paso vuelve a borrar los follows entre ambos.

`DELETE /blocks/{userId}` responde `200` con `{"blocked": false}`.

`GET /blocks` responde `200`:

```json
{
  "items": [
    {
      "id": "3c4d...",
      "username": "@ana",
      "displayName": "Ana",
      "avatarUrl": "https://.../a.png",
      "blockedAt": "2026-09-20T14:03:11.482913+00:00"
    }
  ],
  "nextCursor": "MjAyNi0wOS0yMFQxNDowMzoxMS40ODI5MTMrMDA6MDB8M2M0ZA=="
}
```

`GET /internal/users/{viewerId}/blocked-ids` responde
`{"blockedIds": ["3c4d...", ...], "truncated": false}`, con los ids ordenados.

### Paginación de `GET /blocks`

- `nextCursor` es **opaco**: no se parsea ni se construye del lado del cliente,
  sólo se reenvía tal cual en `?cursor=`.
- `nextCursor: null` significa **fin de la lista**. Es la única condición de
  corte válida: un "ver más" tiene que mirar eso y no la cantidad de `items`.
- Una página puede traer **menos de 20 `items` con `nextCursor` no nulo**. Pasa
  cuando Identity omite muchos perfiles seguidos (cuentas eliminadas o
  suspendidas) y se agota el tope de vueltas de relleno. No es el fin de la
  lista: hay que seguir pidiendo hasta que `nextCursor` sea `null`.
- El cursor es keyset sobre `(created_at, id)`: bloquear o desbloquear a alguien
  entre dos páginas no saltea ni repite filas ya servidas.
- Un `cursor` que no decodifica responde `400` con
  `{"detail": "Invalid cursor"}`.

### Errores contra identity-service

`POST /blocks/{userId}` y `GET /blocks` consultan a identity-service y propagan
`503` cuando no pueden resolverlo: `{"detail": "Identity service unavailable"}`
si el transporte falla o identity no responde `200`,
`{"detail": "Identity service returned an invalid response"}` si el cuerpo no es
el esperado, y
`{"detail": "Internal service credentials are not configured"}` si falta
`INTERNAL_API_KEY`. Los tres son reintentables: no dejan estado a medias.
`DELETE /blocks/{userId}` no llama a identity, así que nunca responde `503`.

En `GET /blocks` una entrada malformada suelta dentro de la respuesta de
identity **no** rompe la página: esa fila se descarta (queda logueada como
warning) y la página se completa con la siguiente, igual que un id omitido.

### Ruta exacta del listado

`GET /blocks` está registrado como `""` bajo el prefijo del router, así que la
ruta es **sin barra final**. `GET /blocks/` responde `307` con `Location:
/blocks`. Clientes que no reenvían el header `Authorization` al seguir un
redirect terminarían en `401`: conviene pegarle directo a `/blocks`.

## Denuncias de usuarios

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| POST | `/reports/{userId}` | Bearer | Denuncia al usuario con un motivo. `400` si es uno mismo, `404` si el usuario no existe o ya está en revisión, `409` si el mismo usuario ya lo denunció en las últimas 24 horas, `422` si el motivo no es válido. |
| GET | `/admin/reports?cursor=` | Bearer con rol `MODERATOR` o `SUPERADMIN` | Denuncias pendientes para el backoffice, de la más nueva a la más vieja, de a 20. `403` para otros roles. |
| GET | `/admin/reports/cases?page=` | Bearer con rol `MODERATOR` o `SUPERADMIN` | Casos de denuncias (un usuario denunciado con sus denuncias pendientes), del más grave al menos, de a 20. `page` arranca en 0. `403` para otros roles, `422` si `page` es negativa. |
| POST | `/admin/reports/{reportId}/dismiss` | Bearer con rol `MODERATOR` o `SUPERADMIN` | Descarta una denuncia infundada. `403` si la denuncia es contra el propio administrador o para otros roles, `404` si no existe, `409` si ya está cerrada, `503` si era la última pendiente del usuario e Identity no confirmó sacarle la revisión. |
| POST | `/admin/reports/cases/{userId}/resolve` | Bearer con rol `MODERATOR` o `SUPERADMIN` | Resuelve el caso: cierra todas las denuncias pendientes del usuario y le saca la revisión. `403` si el caso es contra el propio administrador o para otros roles, `404` si no hay denuncias pendientes, `503` si Identity no confirma. |

El body de `POST /reports/{userId}` es `{"reason": "<motivo>"}`, con uno de
`SPAM`, `HARASSMENT`, `INAPPROPRIATE_CONTENT` o `IMPERSONATION`. Responde `201`:

```json
{"id": "...", "reportedId": "...", "reason": "SPAM", "createdAt": "2026-10-16T12:00:00Z"}
```

`GET /admin/reports` responde `{"items": [...], "nextCursor": "..." | null}`,
donde cada item tiene `id`, `reporterId`, `reportedId`, `reason` y `createdAt`.
Los ids no vienen hidratados: el perfil público de Identity omite las cuentas en
revisión, así que el backoffice las busca con el lookup administrativo de
Identity.

### Pase a "En revisión"

Cuando una cuenta acumula denuncias pendientes de **5 cuentas distintas**, Social
llama a `POST /internal/users/{userId}/under-review` de identity-service con
`X-Internal-Api-Key`. Identity pasa la cuenta a `UNDER_REVIEW` y revoca todas sus
sesiones y refresh tokens. Como el Gateway consulta el estado de la sesión en
cada request ([ADR 0003](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/adr/0003-gateway-unica-entrada-y-sesion-en-cada-request.md)),
el access token vigente deja de servir en el request siguiente. Login y refresh
responden `403` con `code: ACCOUNT_UNDER_REVIEW` mientras dure la revisión.

Si Identity no confirma el cambio, la denuncia que cumplía el umbral no se guarda
y el endpoint responde `503`. Las denuncias contra un mismo usuario se serializan
con un advisory lock, para que dos denuncias simultáneas no cuenten cuatro cada
una y nadie dispare la revisión.

Una denuncia nace `PENDING` y queda así hasta que un administrador la cierra
como `DISMISSED` o `RESOLVED`. Solo las pendientes cuentan para el umbral.

### Casos, descartar y resolver

`GET /admin/reports/cases` agrupa las denuncias pendientes por usuario
denunciado. La severidad es la cantidad de denunciantes distintos con denuncias
pendientes; desempata la denuncia pendiente más reciente y luego `reportedId`.
Pagina por offset porque la clave de orden es un agregado que cambia entre
páginas:

```json
{
  "items": [
    {
      "reportedId": "...",
      "reporterCount": 6,
      "reportCount": 7,
      "reasons": {"SPAM": 3, "HARASSMENT": 4},
      "lastReportedAt": "2026-10-16T12:00:00Z",
      "reports": [{"id": "...", "reporterId": "...", "reason": "SPAM", "createdAt": "..."}]
    }
  ],
  "page": 0,
  "hasNext": true
}
```

**Descartar** cierra una sola denuncia infundada: pasa a `DISMISSED`, sale del
caso y baja su severidad. No reevalúa el umbral: si la cuenta ya estaba en
revisión y le quedan pendientes, sigue así hasta que se resuelva el caso. Si era
la última pendiente del usuario, el caso desaparecería de la lista sin que nadie
pudiera resolverlo, así que Social llama a `review-cleared` (igual que Resolver)
antes de confirmar el descarte. Responde
`{"id", "status": "DISMISSED", "resolvedAt", "resolvedBy"}`.

Descartar la última pendiente falla cerrado como Resolver: si Identity no
confirma, la denuncia sigue pendiente y el endpoint responde `503`. Toma el
mismo advisory lock que Resolver, antes de la fila de la denuncia, así los dos
cierres nunca se esperan en cruz.

**Resolver** cierra el caso entero: todas las denuncias pendientes del usuario
pasan a `RESOLVED` y Social llama a `POST /internal/users/{userId}/review-cleared`
de identity-service con `X-Internal-Api-Key`. Si la cuenta estaba `UNDER_REVIEW`
vuelve a `ACTIVE` (las sesiones revocadas no reviven); en cualquier otro estado,
por ejemplo `SUSPENDED`, es un no-op. Responde `{"reportedId", "resolvedCount"}`.
Toma el mismo advisory lock que la denuncia, así una denuncia que llega en
paralelo queda o dentro del caso cerrado o como caso nuevo.

Resolver falla cerrado: si Identity no responde `204` ni `404`, no se cierra
ninguna denuncia y el endpoint responde `503`. Un `404` de Identity (no existe
la cuenta) se trata como "nada que reactivar" y el caso se cierra igual, para
que ningún caso quede trabado.

En ambos cierres se completan `resolved_at` y `resolved_by` (el administrador).
Nadie puede descartar ni resolver denuncias contra sí mismo.

## Solicitudes de seguimiento

Seguir a una cuenta privada deja la relación `PENDING`. Estas rutas son la vista
del destinatario (tds-gx-2s2026/udesa-x#242).
El actor siempre sale del token.

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| GET | `/follow-requests?cursor=` | Bearer | Pendientes **recibidas**, de la más reciente a la más vieja, paginadas (20) e hidratadas contra Identity. |
| POST | `/follow-requests/{requesterId}/approve` | Bearer | `PENDING → ACCEPTED`. Idempotente. |
| DELETE | `/follow-requests/{requesterId}` | Bearer | Rechaza: borra la fila `PENDING`. Nunca borra un follow `ACCEPTED`. |

### Cuerpos de respuesta

`GET /follow-requests` responde `200`. `id` es el del **solicitante**, el mismo
que se usa en approve y reject:

```json
{
  "items": [
    {
      "id": "3c4d...",
      "username": "@ana",
      "displayName": "Ana",
      "avatarUrl": null,
      "requestedAt": "2026-10-18T12:00:00+00:00"
    }
  ],
  "nextCursor": null
}
```

La paginación sigue las mismas reglas que `GET /blocks`: cursor opaco,
`nextCursor: null` como única señal de fin, páginas cortas posibles cuando
Identity omite cuentas, y `400 {"detail": "Invalid cursor"}`.

| Caso | approve | reject |
|---|---|---|
| Fila `PENDING` | `200 {"status": "ACCEPTED", "followersCount": n}` | `200 {"rejected": true}` |
| Fila ya `ACCEPTED` (reintento, o la cuenta pasó a pública) | `200` con el mismo cuerpo | `404`; el seguidor queda |
| Sin fila (nunca existió, cancelada, rechazada, borrada por un bloqueo o por el aviso de baja) o pedido de un tercero | `404 {"detail": "Follow request not found"}` | `404 {"detail": "Follow request not found"}` |
| Bloqueo en cualquier dirección con una fila `PENDING` heredada | `404`; la fila queda | `200 {"rejected": true}`; la borra |

El `404` es el mismo en todos los casos negativos, para no revelar relaciones
ajenas. Un `requesterId` que no es UUID responde `422`.

### Reintentos y carreras

- **Reintentar approve** después de un timeout es seguro: si ya se aplicó, responde `200`.
- **Reintentar reject** puede responder `404` si el primero ya se aplicó. El cliente lo trata como éxito y retira la fila.
- Approve y reject toman el mismo lock del par que `POST /follows` y `POST /blocks`, y modifican la fila con un `UPDATE`/`DELETE` condicionado a `status = 'PENDING'`. Entre aprobar, rechazar y cancelar gana uno solo, y nunca hay filas duplicadas.
- Un bloqueo concurrente espera a que la aprobación confirme y después borra el follow: nunca quedan bloqueo y follow vivos a la vez.
- **Cuentas eliminadas:** aprobar no consulta a Identity. Si el solicitante borró su cuenta y el aviso `POST /internal/users/{id}/deleted` todavía no llegó, la fila puede quedar `ACCEPTED` hasta que el aviso la borre (consistencia eventual, ADR 0005). La lista no muestra a los eliminados porque Identity los omite.


### Habilitación del outbox en EKS (#267)

El Deployment toma `NOTIFICATION_SERVICE_URL` del ConfigMap, apuntando al Service
interno de Notification. Desplegar primero notification-service y verificar su
readiness; después desplegar Social para vaciar los eventos pendientes. Si
Notification no responde, el outbox conserva los pendientes y reintenta con el
backoff existente. No se cambia el Namespace ni el Ingress.

## Silenciar usuarios (#44)

Migración Alembic d94400000001 crea mutes. POST/DELETE /mutes/{userId} y GET /mutes son privados y autenticados. Silenciar no altera follows, bloqueos ni acceso a perfiles. /internal/feed-authors agrega mutedAuthorIds y excluye silenciados de autores/sugerencias. GET /internal/users/{recipient}/muted/{actor} requiere API key y es para supresión de push. No exponer /internal en Gateway. Ver [contrato transversal](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/44-silenciar-usuario.md). Desplegar/migrar Social antes de sus consumidores.

POST /mutes/{userId} devuelve 201 con `{ "muted": true }`, incluso si ya existe. DELETE devuelve siempre 200 con `{ "muted": false }`, incluso si no existe (idempotente); a diferencia de DELETE /blocks/{userId}, no devuelve 404 por ausencia.
