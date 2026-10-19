from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import and_, distinct, func, or_, text
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.cursors import decode_cursor, encode_cursor
from app.database import get_db
from app.identity_moderation import clear_review, mark_under_review
from app.identity_profiles import assert_user_exists
from app.models import Report, ReportReason, ReportStatus
from app.schemas import (
    AdminCaseReport,
    AdminReportCase,
    AdminReportCasePage,
    AdminReportItem,
    AdminReportListResponse,
    CaseResolvedResponse,
    ReportClosedResponse,
    ReportCreate,
    ReportResponse,
)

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


@admin_router.get("/cases", response_model=AdminReportCasePage)
async def list_report_cases(
    page: int = Query(0, ge=0),
    _moderator: AuthenticatedContext = Depends(require_moderator),
    db: Session = Depends(get_db),
):
    """Casos de denuncias (un usuario denunciado con sus pendientes), del mas grave al menos.

    Severidad = denunciantes distintos con denuncias pendientes; desempata la
    denuncia pendiente mas reciente y luego reported_id. Pagina por offset y no
    por cursor (D8): la clave de orden es un agregado que cambia entre paginas,
    asi que no hay un valor estable donde apoyar un cursor.
    """
    reporter_count = func.count(distinct(Report.reporter_id)).label("reporter_count")
    last_reported_at = func.max(Report.created_at).label("last_reported_at")
    groups = (
        db.query(Report.reported_id, reporter_count, last_reported_at)
        .filter(Report.resolved_at.is_(None))
        .group_by(Report.reported_id)
        .order_by(reporter_count.desc(), last_reported_at.desc(), Report.reported_id)
        .offset(page * PAGE_SIZE)
        .limit(PAGE_SIZE + 1)
        .all()
    )
    has_next = len(groups) > PAGE_SIZE
    groups = groups[:PAGE_SIZE]

    reports_by_target: dict[UUID, list[Report]] = {group.reported_id: [] for group in groups}
    if groups:
        pending = (
            db.query(Report)
            .filter(Report.resolved_at.is_(None), Report.reported_id.in_(reports_by_target))
            .order_by(Report.created_at.desc(), Report.id.desc())
            .all()
        )
        for report in pending:
            reports_by_target[report.reported_id].append(report)

    items = []
    for group in groups:
        reports = reports_by_target[group.reported_id]
        reasons: dict[ReportReason, int] = {}
        for report in reports:
            reasons[report.reason] = reasons.get(report.reason, 0) + 1
        items.append(
            AdminReportCase(
                reportedId=group.reported_id,
                reporterCount=group.reporter_count,
                reportCount=len(reports),
                reasons=reasons,
                lastReportedAt=group.last_reported_at,
                reports=[AdminCaseReport.model_validate(report) for report in reports],
            )
        )
    return AdminReportCasePage(items=items, page=page, hasNext=has_next)


def _lock_report(db: Session, report_id: UUID, reported_id: UUID) -> Report:
    """Toma el lock del usuario denunciado y despues la fila de la denuncia.

    El orden es el mismo que resolve_case (advisory lock y despues las filas
    con el UPDATE), asi un descarte y un resolve del mismo usuario nunca
    quedan esperandose en cruz: el segundo espera el advisory lock sin tener
    ninguna fila. Por eso dismiss_report lee primero la denuncia sin lock,
    solo para conocer reported_id.

    populate_existing pisa la copia de esa primera lectura: si un resolve
    cerro la denuncia mientras se esperaba el lock, el estado que se mira
    despues es el confirmado. Las esperas van en el threadpool por lo mismo
    que _lock_reported_user.
    """
    _lock_reported_user(db, reported_id)
    return (
        db.query(Report).filter(Report.id == report_id).with_for_update().populate_existing().one()
    )


@admin_router.post("/{report_id}/dismiss", response_model=ReportClosedResponse)
async def dismiss_report(
    report_id: UUID,
    moderator: AuthenticatedContext = Depends(require_moderator),
    db: Session = Depends(get_db),
):
    """Descarta una denuncia infundada (D3): sale del caso y baja la severidad.

    No reevalua el umbral: si la cuenta ya estaba en revision y le quedan
    pendientes, sigue asi hasta que se resuelva el caso. Si era la ultima
    pendiente, el caso desaparece de la lista y nadie podria resolverlo, asi
    que le saca la revision en el mismo paso, con la misma falla cerrada que
    resolve_case: si Identity no confirma, el descarte se revierte y responde
    503.
    """
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    # D10: nadie cierra denuncias contra si mismo.
    if report.reported_id == UUID(moderator.sub):
        raise HTTPException(status_code=403, detail="Cannot close reports against yourself")

    report = await run_in_threadpool(_lock_report, db, report_id, report.reported_id)
    if report.status != ReportStatus.PENDING:
        db.rollback()
        raise HTTPException(status_code=409, detail="Report already closed")

    report.status = ReportStatus.DISMISSED
    report.resolved_at = datetime.now(UTC)
    report.resolved_by = UUID(moderator.sub)
    db.flush()

    remaining = (
        db.query(func.count(Report.id))
        .filter(Report.reported_id == report.reported_id, Report.status == ReportStatus.PENDING)
        .scalar()
    )
    if remaining == 0:
        try:
            await clear_review(str(report.reported_id))
        except HTTPException:
            db.rollback()
            raise

    db.commit()
    db.refresh(report)
    return report


def _close_pending(db: Session, user_id: UUID, moderator_id: UUID) -> int:
    """Toma el lock del usuario y pasa sus denuncias pendientes a RESOLVED.

    Las dos esperas van juntas en el threadpool. La larga es la del lock: un
    descarte de la ultima pendiente lo sostiene durante su llamada a Identity.
    Como dismiss_report toma la fila recien despues del mismo lock, cuando el
    UPDATE corre ningun descarte puede tener tomadas filas de este usuario.
    """
    _lock_reported_user(db, user_id)
    return (
        db.query(Report)
        .filter(Report.reported_id == user_id, Report.status == ReportStatus.PENDING)
        .update(
            {
                Report.status: ReportStatus.RESOLVED,
                Report.resolved_at: datetime.now(UTC),
                Report.resolved_by: moderator_id,
            },
            synchronize_session=False,
        )
    )


@admin_router.post("/cases/{user_id}/resolve", response_model=CaseResolvedResponse)
async def resolve_case(
    user_id: UUID,
    moderator: AuthenticatedContext = Depends(require_moderator),
    db: Session = Depends(get_db),
):
    """Resuelve el caso de user_id (D4): cierra sus pendientes y le saca la revision.

    Toma el mismo lock que create_report, asi una denuncia que llega en
    paralelo queda o dentro del caso cerrado o como caso nuevo, nunca a medias.

    Falla cerrada (D6): si Identity no confirma, se revierte el cierre y
    responde 503. Lo contrario dejaria el caso resuelto con la cuenta todavia
    expulsada, y nada volveria a sacarla de la revision.
    """
    moderator_id = UUID(moderator.sub)
    # D10: nadie resuelve su propio caso.
    if user_id == moderator_id:
        raise HTTPException(status_code=403, detail="Cannot close reports against yourself")

    resolved_count = await run_in_threadpool(_close_pending, db, user_id, moderator_id)
    if resolved_count == 0:
        db.rollback()
        raise HTTPException(status_code=404, detail="No pending reports for this user")

    try:
        await clear_review(str(user_id))
    except HTTPException:
        db.rollback()
        raise

    db.commit()
    return CaseResolvedResponse(reportedId=user_id, resolvedCount=resolved_count)
