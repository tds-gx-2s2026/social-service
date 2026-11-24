import uuid

import pytest
from sqlalchemy import select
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
