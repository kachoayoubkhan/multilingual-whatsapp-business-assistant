from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import select

from whatsapp_assistant.api.auth import DB, Actor, Owner
from whatsapp_assistant.core.security import hash_password
from whatsapp_assistant.db.business import Business, Customer, Product, Supplier, User
from whatsapp_assistant.schemas.business import (
    BusinessOut,
    BusinessUpdate,
    PartyInput,
    PartyOut,
    ProductInput,
    ProductOut,
    UserCreate,
    UserOut,
    UserUpdate,
)
from whatsapp_assistant.services.business import create_record, update_record
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned

router = APIRouter(prefix="/api/v1", tags=["business management"])


@router.get("/business", response_model=BusinessOut)
def get_business(session: DB, user: Actor):
    return session.get(Business, user.business_id)


@router.put("/business", response_model=BusinessOut)
def update_business(payload: BusinessUpdate, session: DB, user: Owner):
    with atomic(session):
        record = lock_business(session, user.business_id)
        record.name = payload.name
    return record


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(payload: UserCreate, session: DB, user: Owner):
    return create_record(
        session,
        User,
        user.business_id,
        {
            "name": payload.name,
            "email": payload.email,
            "role": "staff",
            "password_hash": hash_password(payload.password.get_secret_value()),
        },
    )


@router.get("/users", response_model=list[UserOut])
def list_users(
    session: DB, user: Owner, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)
):
    return session.scalars(
        select(User)
        .where(User.business_id == user.business_id)
        .order_by(User.id)
        .offset(offset)
        .limit(limit)
    ).all()


@router.put("/users/{record_id}", response_model=UserOut)
def update_user(record_id: UUID, payload: UserUpdate, session: DB, user: Owner):
    target = owned(session, User, user.business_id, record_id)
    if target.role == "owner" and not payload.active:
        raise DomainError(409, "The business owner cannot be deactivated")
    return update_record(session, User, user.business_id, record_id, payload.model_dump())


def resource_router(path, model, input_schema, output_schema):
    """Register the same constrained CRUD contract for each master-data resource."""
    routes = APIRouter(prefix=f"/{path}", tags=[path])

    def create(payload, session: DB, user: Owner):
        return create_record(session, model, user.business_id, payload.model_dump())

    create.__annotations__["payload"] = input_schema
    routes.add_api_route(
        "", create, methods=["POST"], response_model=output_schema, status_code=201
    )

    @routes.get("", response_model=list[output_schema])
    def listing(
        session: DB,
        user: Actor,
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=200),
        include_inactive: bool = False,
    ):
        statement = select(model).where(model.business_id == user.business_id)
        if not include_inactive:
            statement = statement.where(model.active.is_(True))
        return session.scalars(statement.order_by(model.id).offset(offset).limit(limit)).all()

    @routes.get("/{record_id}", response_model=output_schema)
    def retrieve(record_id: UUID, session: DB, user: Actor):
        return owned(session, model, user.business_id, record_id)

    def update(record_id: UUID, payload, session: DB, user: Owner):
        return update_record(session, model, user.business_id, record_id, payload.model_dump())

    update.__annotations__["payload"] = input_schema
    routes.add_api_route("/{record_id}", update, methods=["PUT"], response_model=output_schema)

    @routes.delete("/{record_id}", response_model=output_schema)
    def archive(record_id: UUID, session: DB, user: Owner):
        return update_record(session, model, user.business_id, record_id, {"active": False})

    return routes


for path, model, input_schema, output_schema in [
    ("products", Product, ProductInput, ProductOut),
    ("customers", Customer, PartyInput, PartyOut),
    ("suppliers", Supplier, PartyInput, PartyOut),
]:
    router.include_router(resource_router(path, model, input_schema, output_schema))
