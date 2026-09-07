# social-service

## Contrato interno para Feed

`GET /internal/feed-authors` recibe el mismo Bearer del usuario final y devuelve
`{"authorIds": [...], "suggestionIds": [...]}` con sus follows `ACCEPTED` y
hasta cinco cuentas populares todavía no seguidas. Excluye relaciones pendientes
y usuarios bloqueados en cualquiera de las dos direcciones. El viewer se deriva
del token validado; el endpoint no acepta un `viewerId` enviado por el cliente.

`DELETE /follows/{userId}` elimina inmediatamente una relación `ACCEPTED` o
`PENDING`, sin confirmación, y devuelve los contadores derivados después de la
transacción: `viewerFollowingCount` y `targetFollowersCount`. La siguiente
consulta a `feed-authors` deja de incluir al usuario eliminado.

## Credencial entre servicios

Social consulta la privacidad mediante `GET /internal/users/{userId}` de
Identity. Para esa llamada debe configurarse `INTERNAL_API_KEY` con el mismo
secreto que usa Identity; Social lo envía sólo en el header
`X-Internal-Api-Key`. Si falta la variable, la operación falla cerrada con 503.
