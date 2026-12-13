from datetime import UTC, datetime, timedelta
from secrets import randbits
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.infra.db.tables import bookings
from src.models.booking import Booking
from src.models.payload import CompositeBookingRequest
from src.models.provider import Command, Result
from src.models.status import BookingStatus
from src.orch import ACTIVE, advance, apply_result, request_cancellation


class Conflict(ValueError):
    pass


class PostgresBookingRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def create(self, key: UUID, payload: CompositeBookingRequest) -> Booking:
        now = datetime.now(UTC)
        body = payload.model_dump(mode="json", exclude_none=True)
        async with self.engine.begin() as conn:
            while True:
                # A fresh database can share Kafka with earlier test runs.
                booking = Booking(id=randbits(63) or 1, status=BookingStatus.IN_PROGRESS,
                                  createdAt=now, updatedAt=now, steps=payload.operations())
                values = booking.model_dump(exclude={"steps"})
                values.update(request_key=key, request=body, steps=self._steps(booking))
                result = await conn.execute(insert(bookings).values(**values).on_conflict_do_nothing())
                if result.rowcount:
                    return booking
                existing = (await conn.execute(select(bookings).where(bookings.c.request_key == key))).mappings().one_or_none()
                if existing is not None:
                    if existing["request"] != body:
                        raise Conflict("Idempotency-Key already used with a different request")
                    return Booking.model_validate(existing)

    async def get(self, booking_id: int) -> Booking | None:
        async with self.engine.connect() as conn:
            return await self._get(conn, booking_id)

    async def cancel(self, booking_id: int) -> Booking | None:
        async with self.engine.begin() as conn:
            booking = await self._get(conn, booking_id, lock=True)
            if booking is not None:
                before = booking.model_dump()
                if not request_cancellation(booking):
                    raise Conflict("Current booking status does not allow cancellation")
                if before != booking.model_dump():
                    await self._save(conn, booking)
            return booking

    async def active_ids(self) -> list[int]:
        async with self.engine.connect() as conn:
            result = await conn.scalars(select(bookings.c.id).where(bookings.c.status.in_(ACTIVE)))
            return list(result)

    async def next_command(self, booking_id: int, timeout: timedelta, retry: timedelta) -> Command | None:
        async with self.engine.begin() as conn:
            booking = await self._get(conn, booking_id, lock=True)
            if booking is None:
                return None
            before = booking.model_dump()
            cmd = advance(booking, datetime.now(UTC), timeout, retry)
            if before != booking.model_dump():
                await self._save(conn, booking)
            return cmd

    async def record(self, event: Result) -> None:
        async with self.engine.begin() as conn:
            booking = await self._get(conn, event.booking_id, lock=True)
            if booking is not None and apply_result(booking, event):
                await self._save(conn, booking)

    @staticmethod
    async def _get(conn: AsyncConnection, booking_id: int, lock: bool = False) -> Booking | None:
        query = select(bookings).where(bookings.c.id == booking_id)
        if lock:
            query = query.with_for_update()
        row = (await conn.execute(query)).mappings().one_or_none()
        return Booking.model_validate(row) if row is not None else None

    @staticmethod
    def _steps(booking: Booking) -> list:
        return booking.model_dump(mode="json")["steps"]

    async def _save(self, conn: AsyncConnection, booking: Booking) -> None:
        booking.updatedAt = datetime.now(UTC)
        await conn.execute(update(bookings).where(bookings.c.id == booking.id).values(
            status=booking.status, updatedAt=booking.updatedAt, steps=self._steps(booking)))
