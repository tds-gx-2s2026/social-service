import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import ListMember, UserList


def test_list_name_unique_per_owner_case_insensitive(db_session):
    owner = uuid.uuid4()
    db_session.add(UserList(owner_id=owner, name="Amigos"))
    db_session.commit()
    db_session.add(UserList(owner_id=owner, name="amigos"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_same_name_allowed_for_other_owner(db_session):
    db_session.add(UserList(owner_id=uuid.uuid4(), name="Amigos"))
    db_session.add(UserList(owner_id=uuid.uuid4(), name="Amigos"))
    db_session.commit()
    assert len(db_session.scalars(select(UserList)).all()) == 2


def test_deleting_list_cascades_members(db_session):
    user_list = UserList(owner_id=uuid.uuid4(), name="Amigos")
    db_session.add(user_list)
    db_session.commit()
    db_session.add_all([ListMember(list_id=user_list.id, member_id=uuid.uuid4()) for _ in range(2)])
    db_session.commit()
    assert len(db_session.scalars(select(ListMember)).all()) == 2

    db_session.delete(user_list)
    db_session.commit()
    assert db_session.scalars(select(ListMember)).all() == []


def test_timestamps_default_in_database(db_session):
    list_id, member_id = uuid.uuid4(), uuid.uuid4()
    db_session.execute(
        text("INSERT INTO lists (id, owner_id, name) VALUES (:id, :owner, 'Amigos')"),
        {"id": list_id, "owner": uuid.uuid4()},
    )
    db_session.execute(
        text("INSERT INTO list_members (list_id, member_id) VALUES (:l, :m)"),
        {"l": list_id, "m": member_id},
    )
    row = db_session.execute(
        text("SELECT created_at, updated_at FROM lists WHERE id = :id"), {"id": list_id}
    ).one()
    added = db_session.execute(text("SELECT added_at FROM list_members")).scalar_one()
    assert row.created_at is not None
    assert row.updated_at is not None
    assert added is not None
