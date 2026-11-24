from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import and_, func, or_, update
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user, verify_internal_service
from app.database import get_db
from app.follow_counts import follow_counts
from app.lists_policy import delete_lists_of_user, get_owned_list
from app.models import Block, Follow, FollowStatus, ListMember, Mute
from app.notification_outbox import record_follow_accepted
from app.pair_locks import pair_is_blocked
from app.schemas import FollowCountsResponse, RelationshipResponse

router = APIRouter(prefix="/internal", tags=["internal"])


@router.post(
    "/users/{user_id}/accept-pending-follows",
    status_code=200,
    dependencies=[Depends(verify_internal_service)],
)
async def accept_all_pending(
    user_id: str,
    db: Session = Depends(get_db),
):
    now = datetime.now(UTC)
    # Un solo UPDATE condicionado a PENDING, como en /follow-requests/{id}/approve:
    # si aprueban la misma solicitud en paralelo, Postgres serializa las dos
    # escrituras y la segunda ya no la encuentra pendiente. Así no se acepta dos
    # veces ni salen dos eventos para el mismo seguidor.
    accepted = (
        db.execute(
            update(Follow)
            .where(Follow.followee_id == user_id, Follow.status == FollowStatus.PENDING)
            .values(status=FollowStatus.ACCEPTED, accepted_at=now)
            .returning(Follow.follower_id)
        )
        .scalars()
        .all()
    )
    # Cada solicitante aceptado acá pasa a ser seguidor: un evento por cada uno (H1).
    for follower_id in accepted:
        record_follow_accepted(db, follower_id, user_id, now=now)

    db.commit()
    return {"accepted": len(accepted)}


@router.post(
    "/users/{user_id}/deleted",
    status_code=200,
    dependencies=[Depends(verify_internal_service)],
)
async def delete_user(
    user_id: UUID,
    db: Session = Depends(get_db),
):
    """Borra todas las relaciones de follow del usuario en ambas direcciones.

    Efecto: elimina todas las filas de `follows` donde `follower_id == user_id`
    o `followee_id == user_id`, sin importar el status.

    Borra tambien sus listas personalizadas y sus membresias en listas ajenas.

    No toca `blocks` ni `follow_request_log`.

    Idempotente: llamarlo dos veces devuelve 200 y la segunda vez borra 0.
    """
    deleted_count = (
        db.query(Follow)
        .filter(or_(Follow.follower_id == user_id, Follow.followee_id == user_id))
        .delete()
    )
    delete_lists_of_user(db, user_id)

    db.commit()
    return {"deletedFollows": deleted_count}


@router.get("/feed-authors")
def feed_authors(
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Autores que el actor puede consumir en su feed.

    El viewer siempre se deriva del Bearer validado: nunca se acepta un id
    arbitrario en la URL. Los bloqueos en cualquiera de las dos direcciones
    excluyen al autor aunque exista un follow aceptado.
    """
    viewer_id = UUID(current_user.sub)
    blocked_ids = {
        str(blocked_id)
        for (blocked_id,) in db.query(Block.blocked_id.label("blocked_id")).filter(
            Block.blocker_id == viewer_id
        )
    }
    blocked_ids.update(
        str(blocker_id)
        for (blocker_id,) in db.query(Block.blocker_id.label("blocker_id")).filter(
            Block.blocked_id == viewer_id
        )
    )
    muted_ids = {str(id_) for (id_,) in db.query(Mute.muted_id).filter(Mute.muter_id == viewer_id)}
    author_ids = [
        str(followee_id)
        for (followee_id,) in db.query(Follow.followee_id)
        .filter(
            Follow.follower_id == viewer_id,
            Follow.status == FollowStatus.ACCEPTED,
        )
        .order_by(Follow.followee_id)
        if str(followee_id) not in blocked_ids | muted_ids
    ]
    excluded_ids = {str(viewer_id), *author_ids, *blocked_ids, *muted_ids}
    suggestions = [
        str(followee_id)
        for followee_id, _followers in db.query(
            Follow.followee_id, func.count(Follow.id).label("followers")
        )
        .filter(Follow.status == FollowStatus.ACCEPTED)
        .group_by(Follow.followee_id)
        .order_by(func.count(Follow.id).desc(), Follow.followee_id)
        .limit(20)
        if str(followee_id) not in excluded_ids
    ][:5]
    return {
        "authorIds": author_ids,
        "suggestionIds": suggestions,
        "mutedAuthorIds": sorted(muted_ids),
    }


@router.get("/lists/{list_id}/feed-authors")
def list_feed_authors(
    list_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Autores del feed de una lista del viewer, para post-service.

    Solo cuentan los miembros que el viewer sigue con follow ACCEPTED y sin
    bloqueo en ninguna direccion. Los miembros silenciados salen de `authorIds`.
    `mutedAuthorIds` trae TODOS los silenciados del viewer (no solo miembros),
    igual que `/internal/feed-authors`: post-service lo usa tambien para
    descartar reposts cuyo original es de un silenciado.
    """
    viewer_id = UUID(current_user.sub)
    get_owned_list(db, list_id, viewer_id)
    muted_ids = {
        str(id_) for (id_,) in db.query(Mute.muted_id).filter(Mute.muter_id == viewer_id).all()
    }
    blocked = or_(
        and_(Block.blocker_id == viewer_id, Block.blocked_id == ListMember.member_id),
        and_(Block.blocker_id == ListMember.member_id, Block.blocked_id == viewer_id),
    )
    members = (
        db.query(ListMember.member_id)
        .join(
            Follow,
            and_(
                Follow.follower_id == viewer_id,
                Follow.followee_id == ListMember.member_id,
                Follow.status == FollowStatus.ACCEPTED,
            ),
        )
        .filter(ListMember.list_id == list_id, ~db.query(Block.id).filter(blocked).exists())
        .all()
    )
    return {
        "authorIds": sorted(str(m) for (m,) in members if str(m) not in muted_ids),
        "mutedAuthorIds": sorted(muted_ids),
    }


# Tope defensivo: identity mete estos ids en un NOT IN, y una lista sin limite
# seria un query gigante. Por encima del tope se filtra best-effort y se avisa.
MAX_BLOCKED_IDS = 1000


@router.get(
    "/users/{viewer_id}/blocked-ids",
    dependencies=[Depends(verify_internal_service)],
)
def blocked_ids(viewer_id: UUID, db: Session = Depends(get_db)):
    """Set bidireccional de bloqueos del viewer, para que Identity filtre busqueda.

    Unico endpoint que acepta el viewer por path: lo llama identity-service con
    la API key interna, y identity es quien emite el token, asi que es el unico
    servicio que no puede equivocarse sobre quien es el viewer.
    """
    rows = (
        db.query(Block.blocker_id, Block.blocked_id)
        .filter(or_(Block.blocker_id == viewer_id, Block.blocked_id == viewer_id))
        .order_by(Block.created_at.desc())
        .limit(MAX_BLOCKED_IDS + 1)
        .all()
    )
    # Cuenta filas, no ids distintos: un bloqueo mutuo son dos filas y un solo id,
    # asi que el tope puede dispararse un poco antes. Identity usa el flag como
    # "el filtrado es best-effort", asi que errar por exceso no rompe nada.
    truncated = len(rows) > MAX_BLOCKED_IDS
    ids = sorted(
        {
            str(blocked_id) if blocker_id == viewer_id else str(blocker_id)
            for blocker_id, blocked_id in rows[:MAX_BLOCKED_IDS]
        }
    )
    return {"blockedIds": ids, "truncated": truncated}


@router.get(
    "/users/{user_a}/relationship/{user_b}",
    response_model=RelationshipResponse,
    dependencies=[Depends(verify_internal_service)],
)
def relationship(user_a: UUID, user_b: UUID, db: Session = Depends(get_db)):
    """Follows y bloqueos entre dos usuarios, para messaging-service (udesa-x#135)
    y post-service (udesa-x#108).

    `blocked` es verdadero si hay un bloqueo en cualquiera de los dos sentidos, sin
    decir quién bloqueó a quién. `aFollowsB` y `bFollowsA` dicen si hay un follow
    ACCEPTED en cada sentido, y `mutualFollow` es que estén los dos: una solicitud
    pendiente no cuenta. Social informa los hechos por separado y cada servicio
    decide; un bloqueo gana aunque exista el follow. Post los usa para notificar
    una mención solo si el mencionado puede ver el post (si el autor es privado,
    el mencionado tiene que seguirlo).
    """
    blocked = pair_is_blocked(db, user_a, user_b)
    # uq_follow_pair deja a lo sumo una fila por sentido, así que el seguidor de
    # cada follow aceptado entre el par alcanza para saber el sentido.
    followers = {
        follower_id
        for (follower_id,) in db.query(Follow.follower_id)
        .filter(
            Follow.status == FollowStatus.ACCEPTED,
            or_(
                and_(Follow.follower_id == user_a, Follow.followee_id == user_b),
                and_(Follow.follower_id == user_b, Follow.followee_id == user_a),
            ),
        )
        .all()
    }
    a_follows_b = user_a in followers
    b_follows_a = user_b in followers
    return {
        "mutualFollow": a_follows_b and b_follows_a,
        "blocked": blocked,
        "aFollowsB": a_follows_b,
        "bFollowsA": b_follows_a,
    }


@router.get(
    "/users/{user_id}/follow-counts",
    response_model=FollowCountsResponse,
    dependencies=[Depends(verify_internal_service)],
)
def user_follow_counts(user_id: UUID, db: Session = Depends(get_db)) -> FollowCountsResponse:
    """Seguidores y seguidos de un usuario, para el detalle del Backoffice (udesa-x#53).

    Lo llama identity con la API key interna. Cuenta solo follows ACCEPTED, la
    misma fuente que el perfil publico. Un id sin relaciones devuelve ceros:
    social no sabe si el usuario existe, eso lo decide identity.
    """
    counts = follow_counts(db, user_id)
    return FollowCountsResponse(followers=counts.followers, following=counts.following)


@router.get(
    "/users/{recipient_id}/muted/{actor_id}", dependencies=[Depends(verify_internal_service)]
)
def push_mute_policy(recipient_id: UUID, actor_id: UUID, db: Session = Depends(get_db)):
    muted = (
        db.query(Mute.id).filter(Mute.muter_id == recipient_id, Mute.muted_id == actor_id).first()
        is not None
    )
    return {"muted": muted}
