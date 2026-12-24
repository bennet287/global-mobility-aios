from logging.config import fileConfig

from alembic import context
from sqlalchemy import VARCHAR, Connection, engine_from_config, inspect, pool, text
from sqlmodel import SQLModel

from app.core.config import settings
from app.core.database_url import configured_database_url, is_sqlite_url
from app.core.db import register_models

config = context.config
database_url = configured_database_url()
# ConfigParser treats percent signs in URL-encoded passwords as interpolation.
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

register_models()
target_metadata = SQLModel.metadata

def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
        render_as_batch=is_sqlite_url(url),
    )

    with context.begin_transaction():
        context.run_migrations()

def _widen_legacy_version_column(connection: Connection) -> None:
    # Only migration commands supply a single destination. Read-only commands
    # have none and stamp supplies a tuple. Never narrow a wider column.
    if connection.dialect.name != "postgresql":
        return
    if not isinstance(context.get_context().opts.get("destination_rev"), str):
        return
    version_type = next(
        col["type"] for col in inspect(connection).get_columns("alembic_version")
        if col["name"] == "version_num"
    )
    if not isinstance(version_type, VARCHAR) or version_type.length is None:
        return
    if version_type.length < 128 and any(
        len(rev.revision) > version_type.length for rev in context.script.walk_revisions()
    ):
        connection.execute(text(
            "ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)"
        ))


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    # Published revision IDs exceed Alembic's default VARCHAR(32) from 0002.
    with connectable.begin() as connection:
        if not inspect(connection).has_table("alembic_version"):
            connection.execute(text(
                "CREATE TABLE alembic_version ("
                "version_num VARCHAR(128) NOT NULL PRIMARY KEY"
                ")"
            ))

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            render_as_batch=is_sqlite_url(database_url),
        )

        with context.begin_transaction():
            _widen_legacy_version_column(connection)
            context.run_migrations()

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
