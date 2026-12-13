from datetime import UTC, datetime, timedelta
from unittest import TestCase

from fastapi.testclient import TestClient

from src.app import app
from src.infra.repos.pg_repo import Conflict
from src.models.booking import Booking
from src.models.payload import CompositeBookingRequest
from src.models.provider import parse_result
from src.models.status import BookingStatus
from src.orch import advance, apply_result, request_cancellation


NOW = datetime(2026, 12, 4, tzinfo=UTC)
WAIT = timedelta(seconds=60)
RETRY = timedelta(seconds=10)
BODY = {
    "ticketId": 2,
    "hotel": {"roomId": 3, "arrivalDate": "2027-01-10T12:00:00Z", "departureDate": "2027-01-13T12:00:00Z"},
    "transfer": {"tariff_id": 1, "start_datetime": "2027-01-10T09:00:00Z", "start_latitude": 55.8,
                 "start_longitude": 37.6, "end_latitude": 55.9, "end_longitude": 37.7},
}


def booking(payload=BODY):
    return Booking(id=42, status=BookingStatus.IN_PROGRESS, createdAt=NOW, updatedAt=NOW,
                   steps=CompositeBookingRequest.model_validate(payload).operations())


def event(order, topic, **data):
    return apply_result(order, parse_result(topic, {"compositeBookingId": 42, **data}))


class SagaTests(TestCase):
    def test_sequential_compensation_and_cancel_rejection(self):
        order = booking()
        self.assertEqual(advance(order, NOW, WAIT, RETRY).topic, "ticket.reserve")
        self.assertIsNone(advance(order, NOW, WAIT, RETRY))
        self.assertFalse(event(order, "ticket.reservation-status", ticketId=99, status="RESERVED"))
        self.assertTrue(event(order, "ticket.reservation-status", ticketId=2, status="RESERVED"))
        self.assertFalse(event(order, "ticket.reservation-status", ticketId=2, status="RESERVED"))
        self.assertEqual(advance(order, NOW, WAIT, RETRY).topic, "hotel.reserve")
        self.assertTrue(event(order, "hotel.reservation-status", roomId=3, bookingId=5,
                              reservationStatus="RESERVED"))
        self.assertEqual(advance(order, NOW, WAIT, RETRY).topic, "transfer.booking")
        self.assertTrue(event(order, "transfer.booking-status", tariff_id=1, bookingStatus="REJECTED",
                              rejectionReason="Unavailable"))
        self.assertEqual(advance(order, NOW, WAIT, RETRY).topic, "hotel.cancel")
        self.assertTrue(event(order, "hotel.reservation-status", roomId=3, operation="cancel",
                              reservationStatus="REJECTED", rejectionReason="Unavailable"))
        self.assertEqual(advance(order, NOW, WAIT, RETRY).topic, "ticket.cancel")
        self.assertTrue(event(order, "ticket.reservation-status", ticketId=2, status="CANCELLED"))
        self.assertIsNone(advance(order, NOW, WAIT, RETRY))
        self.assertEqual(order.status, "PARTIALLY_COMPENSATED")
        self.assertTrue(request_cancellation(order))
        self.assertEqual(advance(order, NOW, WAIT, RETRY).topic, "hotel.cancel")
        self.assertTrue(event(order, "hotel.reservation-status", roomId=3, bookingId=5,
                              reservationStatus="CANCELLED"))
        advance(order, NOW, WAIT, RETRY)
        self.assertEqual(order.status, "FAILED")

    def test_recovery_after_publish_gap_and_late_success(self):
        order = booking({"transfer": BODY["transfer"]})
        first = advance(order, NOW, WAIT, RETRY)
        order = Booking.model_validate_json(order.model_dump_json())
        self.assertEqual(advance(order, NOW + RETRY, WAIT, RETRY), first)
        self.assertIsNone(advance(order, NOW + WAIT, WAIT, RETRY))
        self.assertEqual(order.status, "PARTIALLY_COMPENSATED")
        self.assertTrue(event(order, "transfer.booking-status", tariff_id=1, bookingId=12, bookingStatus="CONFIRMED"))
        self.assertEqual(advance(order, NOW + WAIT, WAIT, RETRY).payload,
                         {"compositeBookingId": 42, "bookingId": 12})
        self.assertFalse(event(order, "transfer.cancellation-result", bookingId=1, cancellationStatus="CANCELLED"))
        self.assertTrue(event(order, "transfer.cancellation-result", bookingId=12, cancellationStatus="CANCELLED"))
        advance(order, NOW + WAIT, WAIT, RETRY)
        self.assertEqual(order.status, "FAILED")


class ApiTests(TestCase):
    def test_contract_headers_validation_and_public_response(self):
        class Repo:
            async def create(self, key, payload):
                return booking(payload.model_dump(mode="json", exclude_none=True))

            async def get(self, booking_id):
                return None

            async def cancel(self, booking_id):
                raise Conflict("Current booking status does not allow cancellation")

        app.state.repo = Repo()
        client = TestClient(app)
        url = "/composite-bookings"
        headers = {"Idempotency-Key": "3534b80e-a3dc-4cce-bd45-5b2ab756dd1d"}
        self.assertEqual(client.post(url, json=BODY).status_code, 400)
        self.assertEqual(client.post(url, json={}, headers=headers).status_code, 400)
        self.assertEqual(client.post(url, json={"ticketId": True}, headers=headers).status_code, 400)
        result = client.post(url, json=BODY, headers=headers)
        self.assertEqual(result.status_code, 202)
        self.assertEqual(result.headers["Location"], url + "/42")
        self.assertEqual(result.json()["steps"][0], {"service": "ticket", "status": "NOT_STARTED"})
        self.assertEqual(client.get(url + "/42").status_code, 404)
        self.assertEqual(client.post(url + "/42/cancellation").status_code, 409)
