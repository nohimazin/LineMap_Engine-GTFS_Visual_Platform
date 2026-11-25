import io
import zipfile
from datetime import date

from app.gtfs import parse_gtfs_zip

STOPS_CSV = """stop_id,stop_name,stop_lat,stop_lon
S1,Stop 1,35.0,139.0
S2,Stop 2,35.01,139.01
S3,Stop 3,35.02,139.02
"""

ROUTES_CSV = """route_id,route_short_name,route_long_name,route_color,route_text_color
R1,1,Route One,FF0000,
R2,2,Route Two,00FF00,
"""

SHAPES_CSV = """shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence
SH1,35.0,139.0,1
SH1,35.01,139.01,2
SH2,35.0,139.0,1
SH2,35.02,139.02,2
"""


def _build_zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _calendar_dates_for_today(service_ids: list[str]) -> str:
    today = date.today().strftime("%Y%m%d")
    rows = "\n".join(f"{service_id},{today},1" for service_id in service_ids)
    return f"service_id,date,exception_type\n{rows}\n"


def _base_files(*, with_shapes: bool = True, trips: str | None = None, stop_times: str | None = None) -> dict[str, str]:
    files = {
        "routes.txt": ROUTES_CSV,
        "stops.txt": STOPS_CSV,
        "calendar_dates.txt": _calendar_dates_for_today(["WK"]),
        "trips.txt": trips
        or """route_id,service_id,trip_id,shape_id
R1,WK,T1,SH1
R2,WE,T2,SH2
""",
        "stop_times.txt": stop_times
        or """trip_id,arrival_time,departure_time,stop_id,stop_sequence
T1,08:00:00,,S1,1
T1,,08:10:00,S2,2
T2,09:00:00,,S1,1
T2,09:10:00,,S3,2
""",
    }
    if with_shapes:
        files["shapes.txt"] = SHAPES_CSV
    return files


def _route_by_id(parsed: dict, route_id: str) -> dict:
    return next(
        feature
        for feature in parsed["routes_geojson"]["features"]
        if feature["properties"]["route_id"] == route_id
    )


def _stop_by_id(parsed: dict, stop_id: str) -> dict:
    return next(
        feature
        for feature in parsed["stops_geojson"]["features"]
        if feature["properties"]["stop_id"] == stop_id
    )


def test_inactive_route_keeps_shape_geometry() -> None:
    parsed = parse_gtfs_zip(_build_zip(_base_files()))

    # R2 は今日運行しないが、shapes.txt の形状は保持される
    assert _route_by_id(parsed, "R2")["geometry"]["type"] == "MultiLineString"
    assert _route_by_id(parsed, "R1")["geometry"]["coordinates"] == [[[139.0, 35.0], [139.01, 35.01]]]


def test_shared_shape_is_available_to_every_route() -> None:
    trips = """route_id,service_id,trip_id,shape_id
R1,WK,T1,SH1
R2,WE,T2,SH1
"""
    parsed = parse_gtfs_zip(_build_zip(_base_files(trips=trips)))

    expected = [[[139.0, 35.0], [139.01, 35.01]]]
    assert _route_by_id(parsed, "R1")["geometry"]["coordinates"] == expected
    assert _route_by_id(parsed, "R2")["geometry"]["coordinates"] == expected


def test_shapes_missing_does_not_duplicate_stop_connections_as_route_geometry() -> None:
    parsed = parse_gtfs_zip(_build_zip(_base_files(with_shapes=False)))

    # shapes.txt が無い場合は路線形状を生成しない（描画は停留所連結線レイヤーが担う）
    assert parsed["routes_geojson"]["features"] == []
    assert len(parsed["route_catalog"]) == 2
    assert len(parsed["stop_connections_geojson"]["features"]) >= 1


def test_departure_time_is_used_when_arrival_time_is_empty() -> None:
    parsed = parse_gtfs_zip(_build_zip(_base_files()))

    assert "08:10:00" in _stop_by_id(parsed, "S2")["properties"]["times"]


def test_loop_trip_keeps_each_visit_time_for_the_same_stop() -> None:
    trips = """route_id,service_id,trip_id,shape_id
R1,WK,T1,SH1
R1,WK,T3,SH1
"""
    stop_times = """trip_id,arrival_time,departure_time,stop_id,stop_sequence
T1,08:00:00,,S1,1
T1,08:10:00,,S2,2
T3,10:00:00,,S1,1
T3,10:30:00,,S2,2
T3,11:00:00,,S1,3
"""
    parsed = parse_gtfs_zip(_build_zip(_base_files(trips=trips, stop_times=stop_times)))

    times = _stop_by_id(parsed, "S1")["properties"]["times"]
    assert "10:00:00" in times
    assert "11:00:00" in times
