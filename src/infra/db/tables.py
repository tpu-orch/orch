from sqlalchemy import BigInteger, Column, DateTime, MetaData, String, Table, Uuid
from sqlalchemy.dialects.postgresql import JSONB


metadata = MetaData()
bookings = Table(
    "composite_bookings",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=False),
    Column("request_key", Uuid, nullable=False, unique=True),
    Column("request", JSONB, nullable=False),
    Column("status", String, nullable=False, index=True),
    Column("createdAt", DateTime(timezone=True), nullable=False),
    Column("updatedAt", DateTime(timezone=True), nullable=False),
    Column("steps", JSONB, nullable=False),
)
