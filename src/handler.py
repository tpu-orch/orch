from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Path, Request, Response

from src.infra.repos.pg_repo import Conflict
from src.models.booking import CompositeBooking, Error
from src.models.payload import CompositeBookingRequest


router = APIRouter(prefix="/composite-bookings")
BookingId = Annotated[int, Path(gt=0, le=2**63 - 1)]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.error = Error(code=code, message=message)


@router.post("", status_code=202, response_model=CompositeBooking, response_model_exclude_none=True,
             responses={202: {"headers": {"Location": {"schema": {"type": "string"}}}},
                        400: {"model": Error}, 409: {"model": Error}, 503: {"model": Error}})
async def create_booking(payload: CompositeBookingRequest, request: Request, response: Response,
                         key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    try:
        booking = await request.app.state.repo.create(key, payload)
    except Conflict as exc:
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", str(exc)) from exc
    response.headers["Location"] = f"/composite-bookings/{booking.id}"
    return booking


@router.get("/{id}", response_model=CompositeBooking, response_model_exclude_none=True,
            responses={400: {"model": Error}, 404: {"model": Error}, 503: {"model": Error}})
async def get_booking(id: BookingId, request: Request):
    booking = await request.app.state.repo.get(id)
    if booking is None:
        raise ApiError(404, "BOOKING_NOT_FOUND", "Composite booking not found")
    return booking


@router.post("/{id}/cancellation", status_code=202, response_model=CompositeBooking, response_model_exclude_none=True,
             responses={400: {"model": Error}, 404: {"model": Error}, 409: {"model": Error}, 503: {"model": Error}})
async def cancel_booking(id: BookingId, request: Request):
    try:
        booking = await request.app.state.repo.cancel(id)
    except Conflict as exc:
        raise ApiError(409, "CANCELLATION_CONFLICT", str(exc)) from exc
    if booking is None:
        raise ApiError(404, "BOOKING_NOT_FOUND", "Composite booking not found")
    return booking
