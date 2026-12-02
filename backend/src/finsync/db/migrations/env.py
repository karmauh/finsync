from alembic import context
from sqlalchemy import Connection

from finsync.config import get_settings
from finsync.db import models
from finsync.db.session import open_engine

target_metadata = models.metadata


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


provided_connection = context.config.attributes.get("connection")
if provided_connection is not None:
    run_migrations(provided_connection)
else:
    with open_engine(get_settings().database_path) as engine, engine.begin() as connection:
        run_migrations(connection)
