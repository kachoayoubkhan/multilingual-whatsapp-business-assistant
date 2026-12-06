from alembic import context
from sqlalchemy import create_engine, pool

from whatsapp_assistant.core.config import get_settings
from whatsapp_assistant.db import (
    business,  # noqa: F401
    conversations,  # noqa: F401
    finance,  # noqa: F401
    inventory,  # noqa: F401
    jobs,  # noqa: F401
    speech,  # noqa: F401
    whatsapp,  # noqa: F401
)
from whatsapp_assistant.db.base import Base
from whatsapp_assistant.db.models import Message  # noqa: F401

target_metadata = Base.metadata
url = get_settings().database_url

if context.is_offline_mode():
    context.configure(
        url=url, target_metadata=target_metadata, literal_binds=True, compare_type=True
    )
    with context.begin_transaction():
        context.run_migrations()
elif context.config.attributes.get("connection") is not None:
    context.configure(
        connection=context.config.attributes["connection"],
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(
        url, poolclass=pool.NullPool, hide_parameters=True, connect_args={"connect_timeout": 3}
    )
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
