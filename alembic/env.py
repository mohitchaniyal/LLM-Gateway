from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from sqlmodel import SQLModel

from alembic import context

# Import our models so Alembic can see them!
from llm_gateway.apps.config import models  # noqa: F401
from llm_gateway.apps.conversations import models as _conv  # noqa: F401
from llm_gateway.apps.tenants import models as _tenants  # noqa: F401
from llm_gateway.apps.usage import models as _usage  # noqa: F401
from llm_gateway.core.config import get_settings

config = context.config

# Inject the database URL from our settings
config.set_main_option("sqlalchemy.url", get_settings().SYNC_DB_WRITER)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Point target_metadata to SQLModel's metadata
target_metadata = SQLModel.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
