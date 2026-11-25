import asyncio
import gzip
from unittest.mock import AsyncMock, patch

from google.transit import gtfs_realtime_pb2

from app.rt import RealtimeVehicleService


class FakeResponse:
    status_code = 200

    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


async def fetch_feed(payload: bytes, trip_to_route: dict[str, str]) -> RealtimeVehicleService:
    response = FakeResponse(payload)
    client = AsyncMock()
    client.__aenter__.return_value.get = AsyncMock(return_value=response)
    service = RealtimeVehicleService()
    service.configure("https://example.test/vehicle.pb", 10)
    with patch("httpx.AsyncClient", return_value=client):
        await service.fetch_once(trip_to_route)
    return service


def test_fetch_gzipped_vehicle_positions() -> None:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    entity = feed.entity.add()
    entity.id = "entity-1"
    entity.vehicle.position.latitude = 35.0
    entity.vehicle.position.longitude = 139.0
    entity.vehicle.vehicle.id = "bus-1"
    entity.vehicle.trip.trip_id = "trip-1"

    service = asyncio.run(fetch_feed(gzip.compress(feed.SerializeToString()), {"trip-1": "route-1"}))

    assert service.status()["last_error"] is None
    assert service.vehicles()["features"][0]["properties"] == {
        "vehicle_id": "bus-1",
        "vehicle_label": "",
        "trip_id": "trip-1",
        "route_id": "route-1",
        "bearing": 0.0,
        "has_bearing": False,
        "estimated_bearing": None,
        "has_direction": False,
        "speed": 0.0,
        "timestamp": None,
        "delay_seconds": None,
    }


def test_fetch_trip_update_delay_for_vehicle() -> None:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"

    trip_update = feed.entity.add()
    trip_update.id = "trip-update-1"
    trip_update.trip_update.trip.trip_id = "trip-1"
    trip_update.trip_update.stop_time_update.add(stop_sequence=3).departure.delay = 300

    vehicle_update = feed.entity.add()
    vehicle_update.id = "vehicle-1"
    vehicle_update.vehicle.position.latitude = 35.0
    vehicle_update.vehicle.position.longitude = 139.0
    vehicle_update.vehicle.trip.trip_id = "trip-1"
    vehicle_update.vehicle.current_stop_sequence = 3

    service = asyncio.run(fetch_feed(feed.SerializeToString(), {"trip-1": "route-1"}))

    assert service.vehicles()["features"][0]["properties"]["delay_seconds"] == 300


def test_trip_update_failure_keeps_vehicle_positions() -> None:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    entity = feed.entity.add()
    entity.id = "vehicle-1"
    entity.vehicle.position.latitude = 35.0
    entity.vehicle.position.longitude = 139.0
    entity.vehicle.trip.trip_id = "trip-1"

    client = AsyncMock()
    client.__aenter__.return_value.get = AsyncMock(
        side_effect=[FakeResponse(feed.SerializeToString()), RuntimeError("trip update down")]
    )
    service = RealtimeVehicleService()
    service.configure("https://example.test/vehicle.pb", 10, "https://example.test/trip.pb")
    with patch("httpx.AsyncClient", return_value=client):
        asyncio.run(service.fetch_once({"trip-1": "route-1"}))

    assert service.status()["last_error"] is None
    assert len(service.vehicles()["features"]) == 1


def _trip_update_feed_with_delays(delays: dict[int, int], current_stop_sequence: int | None) -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    trip_update = feed.entity.add()
    trip_update.id = "trip-update-1"
    trip_update.trip_update.trip.trip_id = "trip-1"
    for stop_sequence, delay in delays.items():
        trip_update.trip_update.stop_time_update.add(stop_sequence=stop_sequence).departure.delay = delay

    vehicle = feed.entity.add()
    vehicle.id = "vehicle-1"
    vehicle.vehicle.position.latitude = 35.0
    vehicle.vehicle.position.longitude = 139.0
    vehicle.vehicle.trip.trip_id = "trip-1"
    if current_stop_sequence is not None:
        vehicle.vehicle.current_stop_sequence = current_stop_sequence
    return feed.SerializeToString()


def test_delay_falls_back_to_nearest_previous_stop_sequence() -> None:
    payload = _trip_update_feed_with_delays({2: 120, 5: 300}, 4)

    service = asyncio.run(fetch_feed(payload, {"trip-1": "route-1"}))

    assert service.vehicles()["features"][0]["properties"]["delay_seconds"] == 120


def test_delay_uses_first_stop_sequence_when_current_sequence_is_missing() -> None:
    payload = _trip_update_feed_with_delays({2: 120, 5: 300}, None)

    service = asyncio.run(fetch_feed(payload, {"trip-1": "route-1"}))

    assert service.vehicles()["features"][0]["properties"]["delay_seconds"] == 120


def test_rejects_oversized_decompressed_payload(monkeypatch) -> None:
    import app.rt as rt

    monkeypatch.setattr(rt, "MAX_FEED_PAYLOAD_SIZE", 100)
    payload = gzip.compress(b"x" * 1024)

    service = asyncio.run(fetch_feed(payload, {}))

    assert "decompressed payload" in (service.status()["last_error"] or "")
