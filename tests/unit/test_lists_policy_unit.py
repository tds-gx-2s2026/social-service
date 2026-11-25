"""Unit tests de app/lists_policy.py (listas personalizadas, #42).

La sesion de DB es un MagicMock: se verifica que se hagan las llamadas
correctas y las ramas de error; el SQL real lo cubren los tests de integracion.
"""

import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.lists_policy import (
    NAME_MAX,
    delete_lists_of_user,
    get_owned_list,
    lock_owner,
    normalize_list_name,
    remove_from_owner_lists,
)
from app.models import ListMember, UserList


def test_normalize_recorta_espacios():
    assert normalize_list_name("  Amigos  ") == "Amigos"


@pytest.mark.parametrize("raw", ["", "   ", "\t\n"])
def test_normalize_rechaza_nombre_vacio(raw):
    with pytest.raises(HTTPException) as exc:
        normalize_list_name(raw)
    assert exc.value.status_code == 422
    assert exc.value.detail == "List name cannot be empty"


def test_normalize_acepta_exactamente_el_maximo():
    assert normalize_list_name("a" * NAME_MAX) == "a" * NAME_MAX


def test_normalize_cuenta_el_largo_despues_de_recortar():
    assert normalize_list_name(" " + "a" * NAME_MAX + " ") == "a" * NAME_MAX


def test_normalize_rechaza_nombre_que_excede_el_maximo():
    with pytest.raises(HTTPException) as exc:
        normalize_list_name("a" * (NAME_MAX + 1))
    assert exc.value.status_code == 422
    assert exc.value.detail == "List name exceeds 25 characters"


def test_lock_owner_toma_advisory_lock_con_el_id_del_duenio():
    db = MagicMock()
    owner = uuid.uuid4()

    lock_owner(db, owner)

    statement, params = db.execute.call_args.args
    assert "pg_advisory_xact_lock" in str(statement)
    assert params == {"owner": str(owner)}


def test_get_owned_list_devuelve_la_lista_del_duenio():
    db = MagicMock()
    row = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = row

    assert get_owned_list(db, uuid.uuid4(), uuid.uuid4()) is row
    db.query.assert_called_once_with(UserList)


@pytest.mark.parametrize("case", ["ajena", "inexistente"])
def test_get_owned_list_responde_404_si_no_es_del_usuario_o_no_existe(case):
    # El filtro incluye owner_id: una lista ajena es indistinguible de una inexistente.
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    with pytest.raises(HTTPException) as exc:
        get_owned_list(db, uuid.uuid4(), uuid.uuid4())

    assert exc.value.status_code == 404
    assert exc.value.detail == "List not found"


def test_remove_from_owner_lists_borra_sin_commit_y_devuelve_el_conteo():
    db = MagicMock()
    delete = db.query.return_value.filter.return_value.delete
    delete.return_value = 2

    assert remove_from_owner_lists(db, uuid.uuid4(), uuid.uuid4()) == 2

    db.query.assert_called_once_with(ListMember)
    delete.assert_called_once_with(synchronize_session=False)
    db.commit.assert_not_called()


def test_delete_lists_of_user_borra_membresias_y_listas_sin_commit():
    db = MagicMock()
    queried = []
    deleted = {ListMember: 3, UserList: 1}

    def query(entity):
        queried.append(entity)
        q = MagicMock()
        q.filter.return_value.delete.return_value = deleted[entity]
        return q

    db.query.side_effect = query

    assert delete_lists_of_user(db, uuid.uuid4()) == 1

    # Primero las membresias en listas ajenas, despues las listas propias.
    assert queried == [ListMember, UserList]
    db.commit.assert_not_called()
