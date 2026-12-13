"""Run against the isolated Compose project. Creates and cancels test bookings."""
from datetime import UTC, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


TRAVEL = "http://127.0.0.1:18082"
BOOKINGS = TRAVEL + "/api/composite-bookings"
ORCH = "http://127.0.0.1:" + os.getenv("ORCH_PORT", "18081")
HOTEL = "http://127.0.0.1:14000"
COMPOSE = ["docker", "compose", "-p", os.getenv("COMPOSE_PROJECT_NAME", "travel-demo"),
           "-f", "compose.yml", "-f", "compose.integration.yml"]


def request(url, data=None, expected=200, key=None, method=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    query = Request(url, json.dumps(data).encode() if data is not None else None, headers, method=method)
    try:
        response = urlopen(query, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        body = json.load(response)
        assert response.code == expected, (url, response.code, body)
        return body, response.headers


def ready(url):
    until = monotonic() + 120
    while True:
        try:
            return request(url)[0]
        except (URLError, OSError, AssertionError):
            if monotonic() >= until:
                raise
            sleep(1)


def status(location, target):
    until = monotonic() + 100
    while monotonic() < until:
        result, _ = request(TRAVEL + location)
        if result["status"] == target:
            return result
        if result["status"] in {"FAILED", "PARTIALLY_COMPENSATED", "CANCELLED"}:
            raise AssertionError(result)
        sleep(0.5)
    raise AssertionError(result)


def create(body, key=None):
    result, headers = request(BOOKINGS, body, expected=202, key=key or str(uuid4()))
    assert isinstance(result["id"], str), result
    assert headers["Location"] == f"/api/composite-bookings/{result['id']}"
    return result, headers["Location"]


def run():
    ready(ORCH + "/openapi.json")
    ready(TRAVEL + "/openapi.json")
    assert "Moscow" in ready(TRAVEL + "/api/tickets/cities?query=Moscow")
    assert "Moscow" in ready(TRAVEL + "/api/hotels/cities?query=Moscow")
    tickets = ready(TRAVEL + "/api/tickets?" + urlencode({"from": "Saint Petersburg", "to": "Moscow"}))
    available = [item["id"] for item in tickets if item["reservationStatus"] == "AVAILABLE"]
    assert len(available) >= 3, available

    flight_arrival = datetime.fromisoformat(next(item["flight"]["arrivalDate"] for item in tickets
                                                 if item["id"] == available[0]))
    arrival = max(datetime.now(UTC) + timedelta(days=14), flight_arrival + timedelta(hours=2))
    departure = arrival + timedelta(days=2)
    dates = {"arrivalDate": arrival.isoformat(), "departureDate": departure.isoformat()}
    hotels = ready(TRAVEL + "/api/hotels?city=Moscow")
    room_path = f"/hotels/{hotels[0]['id']}/rooms?"
    rooms, _ = request(TRAVEL + "/api" + room_path + urlencode({**dates, "guestsCount": 1}))
    request(HOTEL + room_path + urlencode({
        **dates, "arrivalDate": arrival.replace(tzinfo=None).isoformat(), "guestsCount": 1,
    }), expected=400)
    hotel = {"roomId": rooms[0]["id"], **dates}
    trip = {"start_datetime": arrival.isoformat(), "start_latitude": 55.7558,
            "start_longitude": 37.6173, "end_latitude": 55.7658, "end_longitude": 37.6273}
    quote, _ = request(TRAVEL + "/api/transfers/quote", trip)
    assert quote["distance_km"] == 1.28, quote
    assert [(item["tariff_name"], item["calculated_price"]) for item in quote["tariffs"]] == [
        ("Economy", 108.45), ("Business", 185.0),
    ], quote
    trip["tariff_id"] = quote["tariffs"][0]["tariff_id"]

    body = {"ticketId": available[0], "hotel": hotel, "transfer": trip}
    key = str(uuid4())
    order, location = create(body, key)
    assert create(body, key)[0]["id"] == order["id"]
    request(BOOKINGS, {"ticketId": available[1]}, expected=409, key=key)
    reserved = status(location, "COMPLETED")["steps"]
    assert [step["status"] for step in reserved] == ["RESERVED"] * 3
    assert all(isinstance(step["serviceBookingId"], str) for step in reserved)
    for _ in range(2):
        request(BOOKINGS + f"/{order['id']}/cancellation", expected=202, method="POST")
    assert [step["status"] for step in status(location, "CANCELLED")["steps"]] == ["CANCELLED"] * 3

    print(f"Demo success and explicit cancellation: {order['id']}", flush=True)

    occupant, occupant_location = create({"hotel": hotel})
    try:
        status(occupant_location, "COMPLETED")
        failed, failed_location = create({"ticketId": available[1], "hotel": hotel})
        steps = status(failed_location, "FAILED")["steps"]
        assert [step["status"] for step in steps] == ["CANCELLED", "REJECTED"], steps
        assert "unavailable" in steps[1]["error"]["message"], steps
        print(f"Demo occupied room and reverse compensation: {failed['id']}", flush=True)
    finally:
        request(BOOKINGS + f"/{occupant['id']}/cancellation", expected=202, method="POST")
        status(occupant_location, "CANCELLED")

    cases = (
        ({"ticketId": 2**63 - 1, "hotel": hotel}, ["REJECTED", "NOT_STARTED"]),
        ({"ticketId": available[2], "hotel": hotel, "transfer": {**trip, "tariff_id": 2**63 - 1}},
         ["CANCELLED", "CANCELLED", "REJECTED"]),
    )
    for selection, expected in cases:
        _, location = create(selection)
        assert [step["status"] for step in status(location, "FAILED")["steps"]] == expected
    for selection in ({"hotel": hotel}, {"hotel": hotel, "transfer": trip}):
        order, location = create(selection)
        status(location, "COMPLETED")
        request(BOOKINGS + f"/{order['id']}/cancellation", expected=202, method="POST")
        status(location, "CANCELLED")

    with ThreadPoolExecutor(max_workers=2) as pool:
        orders = list(pool.map(create, [{"hotel": hotel}, {"hotel": hotel}]))
    until = monotonic() + 100
    while monotonic() < until:
        results = [request(TRAVEL + location)[0] for _, location in orders]
        if all(result["status"] in {"COMPLETED", "FAILED"} for result in results):
            break
        sleep(0.5)
    assert sorted(result["status"] for result in results) == ["COMPLETED", "FAILED"], results
    winner = next(result for result in results if result["status"] == "COMPLETED")
    request(BOOKINGS + f"/{winner['id']}/cancellation", expected=202, method="POST")
    status("/api/composite-bookings/" + winner["id"], "CANCELLED")

    subprocess.run([*COMPOSE, "stop", "hotel"], check=True, timeout=30)
    try:
        order, location = create({"hotel": hotel})
        until = monotonic() + 10
        while monotonic() < until:
            snapshot = request(TRAVEL + location)[0]
            if snapshot["steps"][0]["status"] == "IN_PROGRESS":
                break
            sleep(0.5)
        assert snapshot["steps"][0]["status"] == "IN_PROGRESS", snapshot
        subprocess.run([*COMPOSE, "restart", "orch"], check=True, timeout=30)
        ready(ORCH + "/openapi.json")
    finally:
        subprocess.run([*COMPOSE, "restart", "--no-deps", "hotel"], check=True, timeout=30)
    status(location, "COMPLETED")
    request(BOOKINGS + f"/{order['id']}/cancellation", expected=202, method="POST")
    status(location, "CANCELLED")
    print("Booking, compensation, cancellation, idempotency, concurrency and restart passed")


if __name__ == "__main__":
    run()
