from alembic import context
from sqlalchemy import create_engine, pool

from app.db.session import database_url


def run():
    connection = context.config.attributes.get("connection")
    if connection is not None:
        migrate(connection)
    else:
        eng = create_engine(database_url(), poolclass=pool.NullPool)
        with eng.connect() as conn:
            migrate(conn)


def migrate(connection):
    context.configure(connection=connection, transactional_ddl=True)
    with context.begin_transaction():
        context.run_migrations()


run()
