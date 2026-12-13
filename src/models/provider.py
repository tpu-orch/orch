from typing import NamedTuple

from src.models.booking import BookingOperation, Service


class Provider(NamedTuple):
    reserve: str
    cancel: str
    result: str
    resource: str


PROVIDERS = {
    "ticket": Provider("ticket.reserve", "ticket.cancel", "ticket.reservation-status", "ticketId"),
    "hotel": Provider("hotel.reserve", "hotel.cancel", "hotel.reservation-status", "roomId"),
    "transfer": Provider("transfer.booking", "transfer.booking.cancel", "transfer.booking-status", "tariff_id"),
}
TRANSFER_CANCEL_RESULT = "transfer.cancellation-result"
RESULT_TOPICS = {provider.result: service for service, provider in PROVIDERS.items()}
RESULT_TOPICS[TRANSFER_CANCEL_RESULT] = "transfer"


class Command(NamedTuple):
    topic: str
    payload: dict


class Result(NamedTuple):
    booking_id: int
    service: Service
    operation: str
    status: str
    resource_id: int | None
    service_booking_id: int | None
    reason: str


def command(booking_id: int, step: BookingOperation, cancel: bool) -> Command:
    provider = PROVIDERS[step.service]
    payload = step.payload
    if cancel and step.service == "transfer":
        payload = {"bookingId": step.serviceBookingId}
    return Command(provider.cancel if cancel else provider.reserve,
                   {**payload, "compositeBookingId": booking_id})


def parse_result(topic: str, payload: dict) -> Result:
    def positive_id(key: str) -> int:
        value = payload.get(key)
        if type(value) is not int or not 0 < value < 2**63:
            raise ValueError(f"invalid {key}")
        return value

    booking_id = positive_id("compositeBookingId")
    service = RESULT_TOPICS[topic]
    reason = payload.get("rejectionReason", "")
    if not isinstance(reason, str):
        raise ValueError("invalid rejectionReason")

    if topic == TRANSFER_CANCEL_RESULT:
        status = payload["cancellationStatus"]
        if status not in ("CANCELLED", "REJECTED"):
            raise ValueError("invalid transfer cancellation status")
        return Result(booking_id, service, "cancel", status, None, positive_id("bookingId"), reason)

    resource = positive_id(PROVIDERS[service].resource)
    if service == "transfer":
        status = payload["bookingStatus"]
        if status not in ("PENDING", "CONFIRMED", "REJECTED", "CANCELLED"):
            raise ValueError("invalid transfer booking status")
        result_id = positive_id("bookingId") if status == "CONFIRMED" else None
        return Result(booking_id, service, "reserve",
                      "RESERVED" if status == "CONFIRMED" else status, resource, result_id, reason)

    status = payload["status" if service == "ticket" else "reservationStatus"]
    if status not in ("AVAILABLE", "RESERVATION_PENDING", "RESERVED",
                      "CANCELLATION_PENDING", "CANCELLED", "REJECTED"):
        raise ValueError("invalid reservation status")
    operation = payload.get("operation", "cancel" if status == "CANCELLED" else "reserve")
    if operation not in ("reserve", "cancel") or (status == "REJECTED" and not reason):
        raise ValueError("invalid operation result")
    if status == "REJECTED" and "operation" not in payload:
        raise ValueError("rejection requires operation")
    result_id = resource if service == "ticket" else (
        positive_id("bookingId") if status in ("RESERVED", "CANCELLED") else None)
    return Result(booking_id, service, operation, status, resource, result_id, reason)
