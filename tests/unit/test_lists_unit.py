"""Unit tests de /lists y GET /internal/lists/{id}/feed-authors (#42).

Los handlers se llaman directo con una sesion MagicMock; los helpers que
tocan SQL (_name_taken, _member_count, get_owned_list) y los locks se
parchean para aseverar el orden de llamadas y las ramas de error. Las
consultas reales las cubren los tests de integracion.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, Response
from sqlalchemy.exc import IntegrityError

from app.auth import AuthenticatedContext
from app.cursors import encode_cursor
from app.lists_policy import MAX_LISTS, MAX_MEMBERS
from app.models import ListMember, Mute
from app.routers import lists
from app.routers.internal import list_feed_authors
from app.schemas import ListCreateRequest, ListUpdateRequest

OWNER = uuid.uuid4()
TARGET = uuid.uuid4()
LIST_ID = uuid.uuid4()
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _ctx(user_id=OWNER) -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")


def _row(name="Amigos", list_id=LIST_ID):
    row = MagicMock()
    row.id = list_id
    row.name = name
    row.created_at = NOW
    return row


# ---------------------------------------------------------------- create


def _create_db(total=0):
    db = MagicMock()
    db.query.return_value.select_from.return_value.filter.return_value.scalar.return_value = total

    def refresh(row):
        row.id = LIST_ID
        row.created_at = NOW

    db.refresh.side_effect = refresh
    return db


def test_create_ok_toma_lock_antes_de_contar_y_devuelve_201_body():
    db = _create_db(total=0)
    with (
        patch.object(lists, "lock_owner") as lock,
        patch.object(lists, "_name_taken", return_value=False),
    ):
        lock.side_effect = lambda *_: db.query.assert_not_called()  # el lock va primero
        item = lists.create_list(ListCreateRequest(name="  Amigos "), _ctx(), db)

    lock.assert_called_once_with(db, OWNER)
    added = db.add.call_args.args[0]
    assert (added.owner_id, added.name) == (OWNER, "Amigos")
    db.commit.assert_called_once()
    assert (item.id, item.name, item.memberCount) == (LIST_ID, "Amigos", 0)


def test_create_nombre_invalido_no_toma_lock_ni_toca_la_db():
    db = _create_db()
    with patch.object(lists, "lock_owner") as lock, pytest.raises(HTTPException) as exc:
        lists.create_list(ListCreateRequest(name="   "), _ctx(), db)
    assert exc.value.status_code == 422
    lock.assert_not_called()
    db.add.assert_not_called()


def test_create_en_el_tope_responde_409_y_hace_rollback():
    db = _create_db(total=MAX_LISTS)
    with patch.object(lists, "lock_owner"), pytest.raises(HTTPException) as exc:
        lists.create_list(ListCreateRequest(name="Nueva"), _ctx(), db)
    assert (exc.value.status_code, exc.value.detail) == (409, "LIST_LIMIT_REACHED")
    db.rollback.assert_called_once()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_create_con_nombre_tomado_responde_409_y_hace_rollback():
    db = _create_db(total=1)
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "_name_taken", return_value=True),
        pytest.raises(HTTPException) as exc,
    ):
        lists.create_list(ListCreateRequest(name="Amigos"), _ctx(), db)
    assert (exc.value.status_code, exc.value.detail) == (409, "LIST_NAME_TAKEN")
    db.rollback.assert_called_once()
    db.add.assert_not_called()


def test_create_integrity_error_en_commit_se_traduce_a_409():
    db = _create_db()
    db.commit.side_effect = IntegrityError("insert", {}, Exception("uq_lists_owner_name"))
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "_name_taken", return_value=False),
        pytest.raises(HTTPException) as exc,
    ):
        lists.create_list(ListCreateRequest(name="Amigos"), _ctx(), db)
    assert (exc.value.status_code, exc.value.detail) == (409, "LIST_NAME_TAKEN")
    db.rollback.assert_called_once()
    db.refresh.assert_not_called()


# ---------------------------------------------------------------- rename


def test_rename_ok_actualiza_nombre_y_devuelve_conteo():
    db = MagicMock()
    row = _row("Viejo")
    with (
        patch.object(lists, "lock_owner") as lock,
        patch.object(lists, "get_owned_list", return_value=row) as owned,
        patch.object(lists, "_name_taken", return_value=False) as taken,
        patch.object(lists, "_member_count", return_value=7),
    ):
        item = lists.rename_list(LIST_ID, ListUpdateRequest(name=" Nuevo "), _ctx(), db)

    lock.assert_called_once_with(db, OWNER)
    owned.assert_called_once_with(db, LIST_ID, OWNER)
    taken.assert_called_once_with(db, OWNER, "Nuevo", exclude=LIST_ID)
    assert row.name == "Nuevo"
    assert row.updated_at is not None
    db.commit.assert_called_once()
    assert (item.name, item.memberCount) == ("Nuevo", 7)


def test_rename_a_mismo_nombre_con_otro_case_excluye_la_propia_lista():
    # _name_taken excluye la lista renombrada, asi que "amigos" -> "AMIGOS" no choca consigo misma.
    db = MagicMock()
    row = _row("amigos")
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "get_owned_list", return_value=row),
        patch.object(lists, "_name_taken", return_value=False) as taken,
        patch.object(lists, "_member_count", return_value=0),
    ):
        item = lists.rename_list(LIST_ID, ListUpdateRequest(name="AMIGOS"), _ctx(), db)
    assert taken.call_args.kwargs == {"exclude": LIST_ID}
    assert item.name == "AMIGOS"


def test_rename_a_nombre_de_otra_lista_responde_409_sin_modificar():
    db = MagicMock()
    row = _row("Viejo")
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "get_owned_list", return_value=row),
        patch.object(lists, "_name_taken", return_value=True),
        pytest.raises(HTTPException) as exc,
    ):
        lists.rename_list(LIST_ID, ListUpdateRequest(name="Otro"), _ctx(), db)
    assert (exc.value.status_code, exc.value.detail) == (409, "LIST_NAME_TAKEN")
    assert row.name == "Viejo"
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_rename_lista_inexistente_o_ajena_responde_404():
    db = MagicMock()
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "get_owned_list", side_effect=HTTPException(404, "List not found")),
        pytest.raises(HTTPException) as exc,
    ):
        lists.rename_list(LIST_ID, ListUpdateRequest(name="X"), _ctx(), db)
    assert exc.value.status_code == 404
    db.commit.assert_not_called()


def test_rename_integrity_error_en_commit_se_traduce_a_409():
    db = MagicMock()
    db.commit.side_effect = IntegrityError("update", {}, Exception("uq_lists_owner_name"))
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "get_owned_list", return_value=_row()),
        patch.object(lists, "_name_taken", return_value=False),
        pytest.raises(HTTPException) as exc,
    ):
        lists.rename_list(LIST_ID, ListUpdateRequest(name="Otro"), _ctx(), db)
    assert (exc.value.status_code, exc.value.detail) == (409, "LIST_NAME_TAKEN")
    db.rollback.assert_called_once()


def test_rename_nombre_vacio_responde_422_antes_de_tomar_el_lock():
    with patch.object(lists, "lock_owner") as lock, pytest.raises(HTTPException) as exc:
        lists.rename_list(LIST_ID, ListUpdateRequest(name=" "), _ctx(), MagicMock())
    assert exc.value.status_code == 422
    lock.assert_not_called()


# ---------------------------------------------------------------- delete


def test_delete_toma_lock_del_dueno_antes_de_leer_y_borra():
    db = MagicMock()
    row = _row()
    with (
        patch.object(lists, "lock_owner") as lock,
        patch.object(lists, "get_owned_list", return_value=row) as owned,
    ):
        lock.side_effect = lambda *_: owned.assert_not_called()  # el lock va primero
        response = lists.delete_list(LIST_ID, _ctx(), db)
    lock.assert_called_once_with(db, OWNER)
    owned.assert_called_once_with(db, LIST_ID, OWNER)
    db.delete.assert_called_once_with(row)
    db.commit.assert_called_once()
    assert response.status_code == 204


def test_delete_lista_ajena_responde_404_sin_borrar():
    db = MagicMock()
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "get_owned_list", side_effect=HTTPException(404, "List not found")),
        pytest.raises(HTTPException) as exc,
    ):
        lists.delete_list(LIST_ID, _ctx(), db)
    assert exc.value.status_code == 404
    db.delete.assert_not_called()
    db.commit.assert_not_called()


# ---------------------------------------------------------------- list


def _list_db(rows, containing=()):
    db = MagicMock()
    main = MagicMock()
    chain = main.outerjoin.return_value.filter.return_value.group_by.return_value
    chain.order_by.return_value.all.return_value = rows
    member_q = MagicMock()
    member_q.filter.return_value = [(list_id,) for list_id in containing]

    def query(*entities):
        return main if len(entities) == 2 else member_q

    db.query.side_effect = query
    return db


def test_list_lists_sin_member_devuelve_conteos_y_contains_member_nulo():
    a, b = _row("A", uuid.uuid4()), _row("B", uuid.uuid4())
    db = _list_db([(a, 3), (b, 0)])

    result = lists.list_lists(member=None, current_user=_ctx(), db=db)

    assert [(i.name, i.memberCount, i.containsMember) for i in result.items] == [
        ("A", 3, None),
        ("B", 0, None),
    ]
    assert db.query.call_count == 1  # no consulta membresias


def test_list_lists_con_member_marca_las_listas_que_lo_contienen():
    a, b = _row("A", uuid.uuid4()), _row("B", uuid.uuid4())
    db = _list_db([(a, 1), (b, 0)], containing=[a.id])

    result = lists.list_lists(member=TARGET, current_user=_ctx(), db=db)

    assert [(i.name, i.containsMember) for i in result.items] == [("A", True), ("B", False)]


def test_list_lists_sin_listas_devuelve_items_vacio():
    result = lists.list_lists(member=TARGET, current_user=_ctx(), db=_list_db([]))
    assert result.items == []


# ---------------------------------------------------------------- members (GET)


def _member_rows(n):
    rows = []
    for _ in range(n):
        r = MagicMock()
        r.member_id = uuid.uuid4()
        r.added_at = NOW
        rows.append(r)
    return rows


def _members_db(rows):
    q = MagicMock()
    for step in ("filter", "order_by", "limit"):
        getattr(q, step).return_value = q
    q.all.return_value = rows
    db = MagicMock()
    db.query.return_value = q
    return db, q


def _profiles(ids):
    return {i: {"username": f"@{i[:4]}", "displayName": "N", "avatarUrl": None} for i in ids}


def test_list_members_hidrata_perfiles_y_sin_mas_paginas_no_hay_cursor():
    rows = _member_rows(2)
    db, _ = _members_db(rows)
    with (
        patch.object(lists, "get_owned_list") as owned,
        patch.object(lists, "get_profiles_batch", AsyncMock(side_effect=_profiles)),
    ):
        result = asyncio.run(lists.list_members(LIST_ID, None, _ctx(), db))

    owned.assert_called_once_with(db, LIST_ID, OWNER)
    assert [i.id for i in result.items] == [r.member_id for r in rows]
    assert result.items[0].username == f"@{str(rows[0].member_id)[:4]}"
    assert result.items[0].avatarUrl is None
    assert result.nextCursor is None


def test_list_members_con_cursor_agrega_filtro_keyset():
    db, q = _members_db([])
    cursor = encode_cursor(NOW, TARGET)
    with (
        patch.object(lists, "get_owned_list"),
        patch.object(lists, "get_profiles_batch", AsyncMock(return_value={})),
    ):
        result = asyncio.run(lists.list_members(LIST_ID, cursor, _ctx(), db))
    assert q.filter.call_count == 2  # list_id + keyset
    assert result.items == []


def test_list_members_cursor_invalido_responde_400():
    db, _ = _members_db([])
    with patch.object(lists, "get_owned_list"), pytest.raises(HTTPException) as exc:
        asyncio.run(lists.list_members(LIST_ID, "no-es-un-cursor", _ctx(), db))
    assert exc.value.status_code == 400


def test_list_members_lista_ajena_responde_404_sin_consultar_miembros():
    db, _ = _members_db([])
    with (
        patch.object(lists, "get_owned_list", side_effect=HTTPException(404, "List not found")),
        pytest.raises(HTTPException) as exc,
    ):
        asyncio.run(lists.list_members(LIST_ID, None, _ctx(), db))
    assert exc.value.status_code == 404
    db.query.assert_not_called()


# ---------------------------------------------------------------- members (PUT)


def _add_db(following=True, already=None, inserted=True):
    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = [
        (uuid.uuid4(),) if following else None,
        already,
    ]
    db.execute.return_value.first.return_value = (TARGET,) if inserted else None
    return db


def _add(db, count=0, user_id=TARGET, order=None):
    response = Response()
    with (
        patch.object(lists, "lock_owner") as lock,
        patch.object(lists, "get_owned_list") as owned,
        patch.object(lists, "lock_user_pair") as pair,
        patch.object(lists, "_member_count", return_value=count),
    ):
        if order is not None:
            order.attach_mock(lock, "lock_owner")
            order.attach_mock(owned, "get_owned_list")
            order.attach_mock(pair, "lock_user_pair")
        body = lists.add_member(LIST_ID, user_id, response, _ctx(), db)
    return body, response


def test_add_member_nuevo_responde_201_con_locks_en_orden_duenio_lista_par():
    order = MagicMock()
    db = _add_db(inserted=True)

    body, response = _add(db, order=order)

    assert body == {"member": True}
    assert response.status_code == 201
    assert [c[0] for c in order.mock_calls] == ["lock_owner", "get_owned_list", "lock_user_pair"]
    order.lock_user_pair.assert_called_once_with(db, OWNER, TARGET)
    db.commit.assert_called_once()


def test_add_member_ya_miembro_responde_200_idempotente():
    body, response = _add(_add_db(inserted=False))
    assert body == {"member": True}
    assert response.status_code == 200


def test_add_member_a_si_mismo_responde_400_sin_locks():
    db = _add_db()
    with patch.object(lists, "lock_owner") as lock, pytest.raises(HTTPException) as exc:
        lists.add_member(LIST_ID, OWNER, Response(), _ctx(), db)
    assert (exc.value.status_code, exc.value.detail) == (400, "Cannot add yourself to a list")
    lock.assert_not_called()


def test_add_member_sin_follow_aceptado_responde_409_not_following_y_rollback():
    db = _add_db(following=False)
    with pytest.raises(HTTPException) as exc:
        _add(db)
    assert (exc.value.status_code, exc.value.detail) == (409, "NOT_FOLLOWING")
    db.rollback.assert_called_once()
    db.execute.assert_not_called()
    db.commit.assert_not_called()


def test_add_member_en_el_tope_con_miembro_nuevo_responde_409_y_rollback():
    db = _add_db(already=None)
    with pytest.raises(HTTPException) as exc:
        _add(db, count=MAX_MEMBERS)
    assert (exc.value.status_code, exc.value.detail) == (409, "LIST_MEMBER_LIMIT_REACHED")
    db.rollback.assert_called_once()
    db.execute.assert_not_called()


def test_add_member_ya_presente_en_el_tope_responde_200_sin_error():
    db = _add_db(already=(TARGET,), inserted=False)
    body, response = _add(db, count=MAX_MEMBERS)
    assert body == {"member": True}
    assert response.status_code == 200
    db.rollback.assert_not_called()
    db.commit.assert_called_once()


def test_add_member_lista_ajena_responde_404_antes_de_tomar_el_lock_del_par():
    db = _add_db()
    with (
        patch.object(lists, "lock_owner"),
        patch.object(lists, "get_owned_list", side_effect=HTTPException(404, "List not found")),
        patch.object(lists, "lock_user_pair") as pair,
        pytest.raises(HTTPException) as exc,
    ):
        lists.add_member(LIST_ID, TARGET, Response(), _ctx(), db)
    assert exc.value.status_code == 404
    pair.assert_not_called()


# ---------------------------------------------------------------- members (DELETE)


def test_remove_member_borra_la_membresia_y_confirma():
    db = MagicMock()
    delete = db.query.return_value.filter.return_value.delete
    with patch.object(lists, "get_owned_list") as owned:
        response = lists.remove_member(LIST_ID, TARGET, _ctx(), db)
    owned.assert_called_once_with(db, LIST_ID, OWNER)
    db.query.assert_called_once_with(ListMember)
    delete.assert_called_once_with(synchronize_session=False)
    db.commit.assert_called_once()
    assert response.status_code == 204


def test_remove_member_lista_ajena_responde_404_sin_borrar():
    db = MagicMock()
    with (
        patch.object(lists, "get_owned_list", side_effect=HTTPException(404, "List not found")),
        pytest.raises(HTTPException) as exc,
    ):
        lists.remove_member(LIST_ID, TARGET, _ctx(), db)
    assert exc.value.status_code == 404
    db.query.assert_not_called()
    db.commit.assert_not_called()


# ---------------------------------------------------------------- helpers


def test_name_taken_sin_exclude_y_con_exclude():
    db = MagicMock()
    q = db.query.return_value.filter.return_value
    q.first.return_value = (uuid.uuid4(),)
    assert lists._name_taken(db, OWNER, "Amigos") is True
    q.filter.assert_not_called()

    q.filter.return_value.first.return_value = None
    assert lists._name_taken(db, OWNER, "Amigos", exclude=LIST_ID) is False
    q.filter.assert_called_once()


def test_member_count_devuelve_el_escalar():
    db = MagicMock()
    db.query.return_value.select_from.return_value.filter.return_value.scalar.return_value = 4
    assert lists._member_count(db, LIST_ID) == 4


# ---------------------------------------------------------------- internal feed-authors


def _feed_db(members, muted=()):
    members_q = MagicMock()
    members_q.join.return_value.filter.return_value.all.return_value = [(m,) for m in members]
    muted_q = MagicMock()
    muted_q.filter.return_value.all.return_value = [(m,) for m in muted]
    db = MagicMock()
    db.query.side_effect = lambda entity: {
        ListMember.member_id: members_q,
        Mute.muted_id: muted_q,
    }.get(entity, MagicMock())
    return db


def test_feed_authors_saca_miembros_silenciados_y_devuelve_todos_los_silenciados():
    a, b, c, outsider = sorted(uuid.uuid4() for _ in range(4))
    db = _feed_db(members=[c, b, a], muted=[outsider, b])
    with patch("app.routers.internal.get_owned_list") as owned:
        result = list_feed_authors(LIST_ID, _ctx(), db)
    owned.assert_called_once_with(db, LIST_ID, OWNER)
    assert result == {
        "authorIds": [str(a), str(c)],
        "mutedAuthorIds": sorted([str(b), str(outsider)]),
    }


def test_feed_authors_lista_vacia_igual_informa_silenciados():
    muted = uuid.uuid4()
    with patch("app.routers.internal.get_owned_list"):
        result = list_feed_authors(LIST_ID, _ctx(), _feed_db([], muted=[muted]))
    assert result == {"authorIds": [], "mutedAuthorIds": [str(muted)]}


def test_feed_authors_lista_ajena_responde_404_sin_consultar():
    db = _feed_db([])
    with (
        patch(
            "app.routers.internal.get_owned_list",
            side_effect=HTTPException(404, "List not found"),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        list_feed_authors(LIST_ID, _ctx(), db)
    assert exc.value.status_code == 404
    db.query.assert_not_called()
