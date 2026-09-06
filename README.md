# social-service

## Contrato interno para Feed

`GET /internal/feed-authors` recibe el mismo Bearer del usuario final y devuelve
`{"authorIds": [...], "suggestionIds": [...]}` con sus follows `ACCEPTED` y
hasta cinco cuentas populares todavía no seguidas. Excluye relaciones pendientes
y usuarios bloqueados en cualquiera de las dos direcciones. El viewer se deriva
del token validado; el endpoint no acepta un `viewerId` enviado por el cliente.
