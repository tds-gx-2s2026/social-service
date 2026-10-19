from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import and_, distinct, func, or_, text
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.cursors import decode_cursor, encode_cursor
from app.database import get_db
from app.identity_moderation import mark_under_review
from app.identity_profiles import assert_user_exists
from app.models import Report
from app.schemas import AdminReportItem, AdminReportListResponse, ReportCreate, ReportResponse

router = APIRouter(prefix="/reports", tags=["reports"])
admin_router = APIRouter(prefix="/admin/reports", tags=["admin"])

# CA.2/CA.4: con la quinta cuenta distinta que denuncia, la cuenta pasa a
# "En revision". Se acordo >= 5 (CA.4 habla de "la condicion de 5 reportes").
REVIEW_THRESHOLD = 5
# CA.3: un mismo usuario no puede denunciar a la misma persona dos veces en 24 h.
DUPLICATE_WINDOW = timedelta(hours=24)
PAGE_SIZE = 20
MODERATION_ROLES = {"MODERATOR", "SUPERADMIN"}

_LOCK_TARGET = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")


def _lock_reported_user(db: Session, reported_id: UUID) -> None:
    """Serializa las denuncias contra un mismo usuario hasta el fin de la transaccion.

    Cubre las dos carreras: el mismo denunciante desde dos dispositivos (los
    dos verian que no hay denuncia en 24 h) y dos denunciantes distintos que
    llegan juntos a la cuarta y quinta denuncia (los dos contarian cuatro y
    nadie dispararia la revision). El prefijo separa este lock del de pares de
    app/pair_locks.py.

    A diferencia del lock de pares, este se sostiene durante un await (la
    llamada a Identity), asi que hay que esperarlo con run_in_threadpool: si
    la espera bloqueara el event loop, el request que tiene el lock no podria
    terminar su await para soltarlo y el servicio entero quedaria colgado.
    """
    db.execute(_LOCK_TARGET, {"key": f"report-target:{reported_id}"})


@router.post("/{user_id}", response_model=ReportResponse, status_code=201)
async def create_report(
    user_id: UUID,
    body: ReportCreate,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Denuncia a user_id con un motivo y, si se cumple el umbral, lo pone en revision.

    Una cuenta ya en revision no figura como activa en Identity, asi que una
    denuncia nueva contra ella responde 404 como cualquier usuario inexistente.
    """
    reporter_id = UUID(current_user.sub)

    if reporter_id == user_id:
        raise HTTPException(status_code=400, detail="Cannot report yourself")

    await assert_user_exists(str(user_id))

    await run_in_threadpool(_lock_reported_user, db, user_id)

    since = datetime.now(UTC) - DUPLICATE_WINDOW
    duplicate = (
        db.query(Report.id)
        .filter(
            Report.reporter_id == reporter_id,
            Report.reported_id == user_id,
            Report.created_at > since,
        )
        .first()
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="User already reported in the last 24 hours")

    report = Report(reporter_id=reporter_id, reported_id=user_id, reason=body.reason)
    db.add(report)
    db.flush()

    pending_reporters = (
        db.query(func.count(distinct(Report.reporter_id)))
        .filter(Report.reported_id == user_id, Report.resolved_at.is_(None))
        .scalar()
    )

    if pending_reporters >= REVIEW_THRESHOLD:
        # Falla cerrada: si Identity no confirma la revision, la denuncia no se
        # guarda y el denunciante reintenta. Lo contrario dejaria el umbral
        # cumplido con el usuario todavia adentro, y nada volveria a dispararlo.
        try:
            await mark_under_review(str(user_id))
        except HTTPException:
            db.rollback()
            raise

    db.commit()
    db.refresh(report)
    return report


async def require_moderator(
    current_user: AuthenticatedContext = Depends(get_current_user),
) -> AuthenticatedContext:
    # El Gateway ya filtra por rol; esto es la validacion propia que pide ADR 0003.
    if current_user.role not in MODERATION_ROLES:
        raise HTTPException(status_code=403, detail="Moderator role required")
    return current_user


@admin_router.get("", response_model=AdminReportListResponse)
async def list_pending_reports(
    cursor: str | None = None,
    _moderator: AuthenticatedContext = Depends(require_moderator),
    db: Session = Depends(get_db),
):
    """Denuncias pendientes para el backoffice, de la mas nueva a la mas vieja.

    Devuelve ids sin hidratar: el perfil publico de Identity omite las cuentas
    en revision, que son justamente las que el moderador necesita ver. El
    backoffice las busca por id en el lookup administrativo de Identity.
    """
    query = db.query(Report).filter(Report.resolved_at.is_(None))
    cursor_value = decode_cursor(cursor)
    if cursor_value is not None:
        cursor_time, cursor_id = cursor_value
        query = query.filter(
            or_(
                Report.created_at < cursor_time,
                and_(Report.created_at == cursor_time, Report.id < cursor_id),
            )
        )
    rows = query.order_by(Report.created_at.desc(), Report.id.desc()).limit(PAGE_SIZE + 1).all()

    page = rows[:PAGE_SIZE]
    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > PAGE_SIZE else None
    return AdminReportListResponse(
        items=[AdminReportItem.model_validate(row) for row in page],
        nextCursor=next_cursor,
    )
