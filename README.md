# social-service

[![Cobertura de unit tests](https://github.com/tds-gx-2s2026/social-service/raw/badges/coverage.svg)](https://github.com/tds-gx-2s2026/social-service/actions/workflows/ci.yml)

Microservicio de grafo social (follows, blocks) para UdeSA-X. Python/FastAPI + SQLAlchemy + PostgreSQL.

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
- **Base de datos**: PostgreSQL en Neon (endpoint directo, sin pooler). La
  connection string, con `sslmode=require`, llega por el GitHub Secret
  `DATABASE_URL`.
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

`DELETE /follows/{userId}` elimina inmediatamente una relación `ACCEPTED` o
`PENDING`, sin confirmación, y devuelve los contadores derivados después de la
transacción: `viewerFollowingCount` y `targetFollowersCount`. La siguiente
consulta a `feed-authors` deja de incluir al usuario eliminado.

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

## Solicitudes de seguimiento

Seguir a una cuenta privada deja la relación `PENDING`. Estas rutas son la vista
del destinatario (#242; spec en `udesa-x/docs/specs/242-solicitudes-de-seguimiento.md`).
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
