import logging
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from app.core.config import settings

engine = create_async_engine(
    settings.DATABASE_URL,
    # SQL-лог включается через logging ("sqlalchemy.engine"), а не echo:
    # echo печатает параметры запросов (хеши паролей и т.п.) в stdout
    echo=False,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
BASELINE_REVISION = "0001"
_MIGRATION_LOCK_ID = 727_001  # pg_advisory_lock: один мигрирующий процесс за раз

# Догоняющие изменения для баз, созданных до подключения Alembic (через create_all):
# после них схема совпадает с базовой миграцией 0001, и база помечается этой ревизией.
_LEGACY_UPGRADE_STATEMENTS = [
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS custom_role_id UUID REFERENCES chat_roles(id) ON DELETE SET NULL",
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS custom_title VARCHAR(64)",
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS can_manage_roles BOOLEAN DEFAULT FALSE NOT NULL",
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS can_manage_members BOOLEAN DEFAULT FALSE NOT NULL",
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS can_delete_messages BOOLEAN DEFAULT FALSE NOT NULL",
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS can_pin_messages BOOLEAN DEFAULT FALSE NOT NULL",
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS can_change_info BOOLEAN DEFAULT FALSE NOT NULL",
    "ALTER TABLE chat_members ADD COLUMN IF NOT EXISTS can_post_messages BOOLEAN DEFAULT TRUE NOT NULL",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(128)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255)",
    "ALTER TABLE users ALTER COLUMN phone DROP NOT NULL",
    # Колонка email, добавленная через ALTER, не получала уникальный индекс
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)",
    "CREATE INDEX IF NOT EXISTS ix_messages_chat_created ON messages (chat_id, created_at, id)",
    # Покрываются составным индексом выше
    "DROP INDEX IF EXISTS ix_messages_chat_id",
    "DROP INDEX IF EXISTS ix_messages_created_at",
]


def _upgrade_legacy_schema(conn: Connection) -> None:
    # Таблицы, появившиеся позже (chat_roles, message_reactions)
    Base.metadata.create_all(conn)
    for statement in _LEGACY_UPGRADE_STATEMENTS:
        # Savepoint: в PostgreSQL ошибка команды прерывает всю транзакцию
        savepoint = conn.begin_nested()
        try:
            conn.execute(text(statement))
            savepoint.commit()
        except Exception:
            savepoint.rollback()
            logger.exception("legacy schema update failed: %s", statement)


def _migrate(conn: Connection) -> None:
    from alembic import command
    from alembic.config import Config

    import app.models  # noqa: F401 — модели должны быть в Base.metadata

    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["connection"] = conn
    cfg.attributes["skip_logging_config"] = True

    tables = set(inspect(conn).get_table_names())
    if "alembic_version" not in tables and "users" in tables:
        logger.info("Обнаружена база без Alembic — обновляю схему и помечаю ревизией %s", BASELINE_REVISION)
        _upgrade_legacy_schema(conn)
        command.stamp(cfg, BASELINE_REVISION)

    command.upgrade(cfg, "head")


async def run_migrations() -> None:
    """Применить миграции Alembic при старте (безопасно при нескольких воркерах)."""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT pg_advisory_lock(:id)"), {"id": _MIGRATION_LOCK_ID})
        await conn.commit()
        try:
            await conn.run_sync(_migrate)
            await conn.commit()
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": _MIGRATION_LOCK_ID})
            await conn.commit()
