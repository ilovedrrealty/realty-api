from anyio import CancelScope, CapacityLimiter, to_thread
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from config import settings
from utils.database_connection import engine_options

engine = create_engine(settings.database_url, **engine_options(settings.database_url))
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


async def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        # Cleanup must survive request cancellation and cannot queue behind
        # authentication workers waiting for this same connection pool.
        with CancelScope(shield=True):
            await to_thread.run_sync(db.close, limiter=CapacityLimiter(1))
