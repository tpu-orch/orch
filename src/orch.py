from datetime import datetime, timedelta

from src.models.booking import Booking, Error
from src.models.provider import PROVIDERS, Command, Result, command
from src.models.status import BookingStatus as BookingState, OperationStatus as StepState


ACTIVE = (BookingState.IN_PROGRESS, BookingState.COMPENSATING, BookingState.CANCELLATION_IN_PROGRESS)


def advance(booking: Booking, now: datetime, timeout: timedelta, retry: timedelta) -> Command | None:
    if booking.status not in ACTIVE:
        return None

    running = next((step for step in booking.steps if step.status in
                    (StepState.IN_PROGRESS, StepState.CANCELLATION_IN_PROGRESS)), None)
    if running is not None:
        cancelling = running.status == StepState.CANCELLATION_IN_PROGRESS
        if now < running.deadline:
            if now < running.next_send:
                return None
            running.next_send = now + retry
            return command(booking.id, running, cancelling)
        running.status = StepState.CANCELLATION_FAILED if cancelling else StepState.FAILED
        running.error = Error(code="PROVIDER_TIMEOUT", message="No final result received")
        if not cancelling:
            booking.status = BookingState.COMPENSATING

    if booking.status == BookingState.IN_PROGRESS:
        step = next((step for step in booking.steps if step.status == StepState.NOT_STARTED), None)
        if step is None:
            booking.status = BookingState.COMPLETED
            return None
        step.status = StepState.IN_PROGRESS
        cancelling = False
    else:
        step = next((step for step in reversed(booking.steps) if step.status == StepState.RESERVED), None)
        if step is None:
            unresolved = any(
                step.status == StepState.CANCELLATION_FAILED
                or (step.status == StepState.FAILED and step.error is not None
                    and step.error.code == "PROVIDER_TIMEOUT")
                for step in booking.steps
            )
            booking.status = (BookingState.PARTIALLY_COMPENSATED if unresolved else
                              BookingState.CANCELLED if booking.status == BookingState.CANCELLATION_IN_PROGRESS
                              else BookingState.FAILED)
            return None
        step.status = StepState.CANCELLATION_IN_PROGRESS
        cancelling = True

    step.deadline = now + timeout
    step.next_send = now + retry
    return command(booking.id, step, cancelling)


def apply_result(booking: Booking, result: Result) -> bool:
    step = next((step for step in booking.steps if step.service == result.service), None)
    if step is None or booking.id != result.booking_id:
        return False
    if result.resource_id is not None and step.payload[PROVIDERS[step.service].resource] != result.resource_id:
        return False
    if result.operation == "reserve":
        late = (step.status == StepState.FAILED and step.error is not None
                and step.error.code == "PROVIDER_TIMEOUT")
        if step.status != StepState.IN_PROGRESS and not late:
            return False
        if result.status == "RESERVED":
            step.status = StepState.RESERVED
            step.serviceBookingId = result.service_booking_id
            step.error = None
            if late:
                booking.status = BookingState.COMPENSATING
        elif result.status == "REJECTED":
            step.status = StepState.REJECTED
            step.error = Error(code="BOOKING_REJECTED", message=result.reason or "Provider rejected booking")
            booking.status = BookingState.COMPENSATING
        else:
            return False
    else:
        if step.status not in (StepState.CANCELLATION_IN_PROGRESS, StepState.CANCELLATION_FAILED):
            return False
        if result.service_booking_id is not None and result.service_booking_id != step.serviceBookingId:
            return False
        if result.status == "CANCELLED":
            step.status = StepState.CANCELLED
            step.error = None
        elif result.status == "REJECTED" and step.status == StepState.CANCELLATION_IN_PROGRESS:
            step.status = StepState.CANCELLATION_FAILED
            step.error = Error(code="CANCELLATION_REJECTED", message=result.reason or "Provider rejected cancellation")
        else:
            return False
        if booking.status == BookingState.PARTIALLY_COMPENSATED:
            was_compensation = any(s.status in (StepState.FAILED, StepState.REJECTED) for s in booking.steps)
            booking.status = (BookingState.COMPENSATING if was_compensation
                              else BookingState.CANCELLATION_IN_PROGRESS)
    return True


def request_cancellation(booking: Booking) -> bool:
    if booking.status in (BookingState.CANCELLATION_IN_PROGRESS, BookingState.CANCELLED):
        return True
    if booking.status == BookingState.PARTIALLY_COMPENSATED:
        failed = [step for step in booking.steps if step.status == StepState.CANCELLATION_FAILED]
        if not failed:
            return False
        for step in failed:
            step.status = StepState.RESERVED
            step.error = None
        is_compensation = any(s.status in (StepState.FAILED, StepState.REJECTED) for s in booking.steps)
        booking.status = (BookingState.COMPENSATING if is_compensation
                          else BookingState.CANCELLATION_IN_PROGRESS)
        return True
    if booking.status != BookingState.COMPLETED:
        return False
    booking.status = BookingState.CANCELLATION_IN_PROGRESS
    return True
