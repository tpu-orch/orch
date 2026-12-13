from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from src.models.status import BookingStatus, OperationStatus


Service = Literal["ticket", "hotel", "transfer"]


class Error(BaseModel):
    code: str
    message: str


class BookingStep(BaseModel):
    service: Service
    status: OperationStatus = OperationStatus.NOT_STARTED
    serviceBookingId: int | None = None
    error: Error | None = None


class BookingOperation(BookingStep):
    payload: dict
    deadline: datetime | None = None
    next_send: datetime | None = None


class CompositeBooking(BaseModel):
    id: int
    status: BookingStatus
    createdAt: datetime
    updatedAt: datetime
    steps: list[BookingStep]


class Booking(CompositeBooking):
    steps: list[BookingOperation]
