import csv
import hashlib
import io
import zipfile
from datetime import date
from math import asin, cos, radians, sin, sqrt
from collections import defaultdict
from typing import Any


def _distance_km(coord_a: list[float], coord_b: list[float]) -> float:
    earth_radius_km = 6371.0088
    lon_a, lat_a = map(radians, coord_a)
    lon_b, lat_b = map(radians, coord_b)
    delta_lon = lon_b - lon_a
    delta_lat = lat_b - lat_a
    haversine = sin(delta_lat / 2) ** 2 + cos(lat_a) * cos(lat_b) * sin(delta_lon / 2) ** 2
    return 2 * earth_radius_km * asin(sqrt(haversine))


def _read_csv_from_zip(archive: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    target = name.lower()
    member_name = None
    for info in archive.infolist():
        if info.is_dir():
            continue
        base_name = info.filename.replace("\\", "/").split("/")[-1].lower()
        if base_name == target:
            member_name = info.filename
            break

    if member_name is None:
        return []

    try:
        with archive.open(member_name) as raw:
            payload = raw.read()

        # GTFS feeds in Japan are often encoded in CP932/Shift_JIS.
        # Try UTF-8 first, then fallback encodings for compatibility.
        for encoding in ("utf-8-sig", "cp932", "shift_jis"):
            try:
                text = payload.decode(encoding)
                return list(csv.DictReader(io.StringIO(text)))
            except UnicodeDecodeError:
                continue

        # As a last resort, decode with replacement to keep parser resilient.
        text = payload.decode("utf-8", errors="replace")
        return list(csv.DictReader(io.StringIO(text)))
    except KeyError:
        return []


def _color_from_route_id(route_id: str) -> str:
    seed = hashlib.md5(route_id.encode("utf-8"), usedforsecurity=False).hexdigest()[:6]
    return seed.upper()


def _normalize_color(value: str | None, route_id: str) -> str:
    if not value:
        return _color_from_route_id(route_id)
    hex_color = value.strip().lstrip("#")
    if len(hex_color) != 6:
        return _color_from_route_id(route_id)
    try:
        int(hex_color, 16)
        return hex_color.upper()
    except ValueError:
        return _color_from_route_id(route_id)


def _distance(a: list[float] | tuple[float, float], b: list[float] | tuple[float, float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _lerp_point(
    start: list[float] | tuple[float, float],
    end: list[float] | tuple[float, float],
    ratio: float,
) -> list[float]:
    return [start[0] + (end[0] - start[0]) * ratio, start[1] + (end[1] - start[1]) * ratio]


def _project_point_to_segment(
    point: list[float] | tuple[float, float],
    start: list[float] | tuple[float, float],
    end: list[float] | tuple[float, float],
) -> tuple[float, list[float], float]:
    segment_length = _distance(start, end)
    if segment_length == 0:
        return _distance(point, start), [float(start[0]), float(start[1])], 0.0

    raw_ratio = ((point[0] - start[0]) * (end[0] - start[0]) + (point[1] - start[1]) * (end[1] - start[1])) / (segment_length**2)
    ratio = max(0.0, min(1.0, raw_ratio))
    projected = _lerp_point(start, end, ratio)
    return _distance(point, projected), projected, ratio


def _points_close(a: list[float] | tuple[float, float], b: list[float] | tuple[float, float], tol: float = 1e-7) -> bool:
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _project_point_to_polyline(
    point: list[float] | tuple[float, float],
    polyline: list[list[float]],
) -> tuple[float, list[float]]:
    if not polyline:
        return 0.0, [float(point[0]), float(point[1])]
    best_distance = float("inf")
    best_along = 0.0
    best_point = polyline[0]
    cumulative = 0.0

    for index in range(len(polyline) - 1):
        start = polyline[index]
        end = polyline[index + 1]
        segment_length = _distance(start, end)
        if segment_length == 0:
            continue

        projected_distance, projected_point, ratio = _project_point_to_segment(point, start, end)
        along = cumulative + segment_length * ratio
        if projected_distance < best_distance:
            best_distance = projected_distance
            best_along = along
            best_point = projected_point

        cumulative += segment_length

    return best_along, best_point


def _polyline_cumulative_lengths(polyline: list[list[float]]) -> list[float]:
    lengths = [0.0]
    for index in range(len(polyline) - 1):
        lengths.append(lengths[-1] + _distance(polyline[index], polyline[index + 1]))
    return lengths


def _point_at_distance(polyline: list[list[float]], distance_value: float) -> list[float]:
    if not polyline:
        return [0.0, 0.0]
    if len(polyline) < 2:
        return polyline[0]

    cumulative = _polyline_cumulative_lengths(polyline)
    if distance_value <= 0:
        return polyline[0]
    if distance_value >= cumulative[-1]:
        return polyline[-1]

    for index in range(len(polyline) - 1):
        segment_start = cumulative[index]
        segment_end = cumulative[index + 1]
        if distance_value > segment_end:
            continue

        segment_length = segment_end - segment_start
        if segment_length == 0:
            return polyline[index]
        ratio = (distance_value - segment_start) / segment_length
        return _lerp_point(polyline[index], polyline[index + 1], ratio)

    return polyline[-1]


def _extract_polyline_between(polyline: list[list[float]], start_distance: float, end_distance: float) -> list[list[float]]:
    if len(polyline) < 2:
        return []

    reverse = False
    if start_distance > end_distance:
        start_distance, end_distance = end_distance, start_distance
        reverse = True

    cumulative = _polyline_cumulative_lengths(polyline)
    result: list[list[float]] = []

    for index in range(len(polyline) - 1):
        segment_start = cumulative[index]
        segment_end = cumulative[index + 1]
        if segment_end < start_distance or segment_start > end_distance:
            continue

        if not result:
            result.append(_point_at_distance(polyline, start_distance))

        if segment_end <= end_distance:
            if not _points_close(result[-1], polyline[index + 1]):
                result.append(polyline[index + 1])
        else:
            result.append(_point_at_distance(polyline, end_distance))
            break

    if reverse:
        result.reverse()

    return result


def _active_service_ids(
    calendar_rows: list[dict[str, str]],
    calendar_date_rows: list[dict[str, str]],
    target_date: date,
) -> set[str] | None:
    if not calendar_rows and not calendar_date_rows:
        return None

    target_yyyymmdd = target_date.strftime("%Y%m%d")
    weekday_column = (
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    )[target_date.weekday()]
    active: set[str] = set()

    for row in calendar_rows:
        service_id = row.get("service_id", "").strip()
        start_date = row.get("start_date", "").strip()
        end_date = row.get("end_date", "").strip()
        if (
            service_id
            and start_date <= target_yyyymmdd <= end_date
            and row.get(weekday_column, "").strip() == "1"
        ):
            active.add(service_id)

    for row in calendar_date_rows:
        if row.get("date", "").strip() != target_yyyymmdd:
            continue
        service_id = row.get("service_id", "").strip()
        exception_type = row.get("exception_type", "").strip()
        if not service_id:
            continue
        if exception_type == "1":
            active.add(service_id)
        elif exception_type == "2":
            active.discard(service_id)

    return active


def _time_sort_key(time_text: str) -> int:
    parts = str(time_text or "").strip().split(":")
    if len(parts) < 2:
        return 0
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = int(parts[2]) if len(parts) > 2 and parts[2] else 0
    except ValueError:
        return 0
    return hours * 3600 + minutes * 60 + seconds


def parse_gtfs_zip(raw_zip: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as archive:
        routes_rows = _read_csv_from_zip(archive, "routes.txt")
        agency_rows = _read_csv_from_zip(archive, "agency.txt")
        calendar_rows = _read_csv_from_zip(archive, "calendar.txt")
        calendar_date_rows = _read_csv_from_zip(archive, "calendar_dates.txt")
        trips_rows = _read_csv_from_zip(archive, "trips.txt")
        shapes_rows = _read_csv_from_zip(archive, "shapes.txt")
        stops_rows = _read_csv_from_zip(archive, "stops.txt")
        stop_times_rows = _read_csv_from_zip(archive, "stop_times.txt")

    if not routes_rows or not trips_rows or not stops_rows:
        raise ValueError("GTFS ZIPに必要な routes.txt / trips.txt / stops.txt が不足しています。")

    service_date = date.today()
    active_service_ids = _active_service_ids(calendar_rows, calendar_date_rows, service_date)
    weekday_labels = ("月", "火", "水", "木", "金", "土", "日")
    service_label = f"{service_date:%Y年%m月%d日}（{weekday_labels[service_date.weekday()]}）"
    agency_name = next(
        (row.get("agency_name", "").strip() for row in agency_rows if row.get("agency_name", "").strip()),
        "",
    )

    stop_coords: dict[str, list[float]] = {}
    stop_names: dict[str, str] = {}
    stop_codes: dict[str, str] = {}
    stop_parent_station: dict[str, str] = {}
    stop_meta: dict[str, dict[str, str]] = {}

    for row in stops_rows:
        stop_id = row.get("stop_id", "").strip()
        if not stop_id:
            continue
        stop_meta[stop_id] = {
            "stop_name": row.get("stop_name", "").strip(),
            "stop_desc": row.get("stop_desc", "").strip(),
            "stop_code": row.get("stop_code", "").strip(),
            "parent_station": row.get("parent_station", "").strip(),
        }

    def _resolve_stop_display_name(stop_id: str) -> str:
        seen: set[str] = set()
        current = stop_id
        while current and current not in seen:
            seen.add(current)
            meta = stop_meta.get(current, {})
            candidate = meta.get("stop_name", "") or meta.get("stop_desc", "") or meta.get("stop_code", "")
            if candidate:
                return candidate
            current = meta.get("parent_station", "")
        return stop_id

    for row in stops_rows:
        stop_id = row.get("stop_id", "").strip()
        stop_lat = row.get("stop_lat", "").strip()
        stop_lon = row.get("stop_lon", "").strip()
        stop_name = row.get("stop_name", "").strip()
        stop_desc = row.get("stop_desc", "").strip()
        stop_code = row.get("stop_code", "").strip()
        parent_station = row.get("parent_station", "").strip()
        if not stop_id or not stop_lat or not stop_lon:
            continue
        try:
            lat = float(stop_lat)
            lon = float(stop_lon)
        except ValueError:
            continue
        stop_coords[stop_id] = [lon, lat]
        stop_names[stop_id] = stop_name or stop_desc or stop_code or _resolve_stop_display_name(stop_id)
        stop_codes[stop_id] = stop_code
        stop_parent_station[stop_id] = parent_station
    del stops_rows

    routes: dict[str, dict[str, str]] = {}
    for row in routes_rows:
        route_id = row.get("route_id", "").strip()
        if not route_id:
            continue
        routes[route_id] = {
            "route_id": route_id,
            "route_short_name": row.get("route_short_name", "").strip(),
            "route_long_name": row.get("route_long_name", "").strip(),
            "route_color": _normalize_color(row.get("route_color"), route_id),
            "route_text_color": row.get("route_text_color", "").strip(),
        }
    del routes_rows, calendar_rows, calendar_date_rows

    trip_to_route: dict[str, str] = {}
    trip_to_route_all: dict[str, str] = {}
    trip_to_shape_all: dict[str, str] = {}
    # 運行日でない路線も形状を描画できるよう、全tripから shape -> routes を作る
    shape_to_routes: dict[str, set[str]] = defaultdict(set)
    for row in trips_rows:
        trip_id = row.get("trip_id", "").strip()
        route_id = row.get("route_id", "").strip()
        shape_id = row.get("shape_id", "").strip()
        if trip_id and route_id:
            trip_to_route_all[trip_id] = route_id
        if trip_id and shape_id:
            trip_to_shape_all[trip_id] = shape_id
        if shape_id and route_id:
            shape_to_routes[shape_id].add(route_id)
        if active_service_ids is not None and row.get("service_id", "").strip() not in active_service_ids:
            continue
        if trip_id and route_id:
            trip_to_route[trip_id] = route_id
    del trips_rows

    trip_stop_times: dict[str, list[tuple[int, str]]] = defaultdict(list)
    trip_stop_times_map: dict[tuple[str, int], str] = {}  # (trip_id, stop_sequence) -> arrival/departure time
    for row in stop_times_rows:
        trip_id = row.get("trip_id", "").strip()
        stop_id = row.get("stop_id", "").strip()
        stop_sequence = row.get("stop_sequence", "").strip()
        if not trip_id or not stop_id:
            continue
        try:
            sequence_value = int(stop_sequence) if stop_sequence else 0
        except ValueError:
            sequence_value = 0
        trip_stop_times[trip_id].append((sequence_value, stop_id))
        arrival_time = row.get("arrival_time", "").strip() or row.get("departure_time", "").strip()
        if arrival_time:
            trip_stop_times_map[(trip_id, sequence_value)] = arrival_time
    del stop_times_rows

    shape_points: dict[str, list[tuple[float, float, int]]] = defaultdict(list)
    for row in shapes_rows:
        shape_id = row.get("shape_id", "").strip()
        lat = row.get("shape_pt_lat", "").strip()
        lon = row.get("shape_pt_lon", "").strip()
        seq = row.get("shape_pt_sequence", "").strip()
        if not shape_id or not lat or not lon:
            continue
        try:
            lat_f = float(lat)
            lon_f = float(lon)
            seq_i = int(seq) if seq else 0
        except ValueError:
            continue
        shape_points[shape_id].append((lon_f, lat_f, seq_i))
    del shapes_rows

    route_lines: dict[str, list[list[list[float]]]] = defaultdict(list)
    shape_lines: dict[str, list[list[float]]] = {}
    for shape_id, pts in shape_points.items():
        sorted_pts = sorted(pts, key=lambda p: p[2])
        line = [[p[0], p[1]] for p in sorted_pts]
        if len(line) < 2:
            continue
        shape_lines[shape_id] = line
        for route_id in shape_to_routes.get(shape_id, ()):
            route_lines[route_id].append(line)
    del shape_points, shape_to_routes

    stop_connection_features: list[dict[str, Any]] = []
    generated_connection_indexes: dict[tuple[str, str, tuple[str, ...]], int] = {}
    trip_stop_items = sorted(
        trip_stop_times.items(),
        key=lambda item: (item[0] not in trip_to_route, item[0]),
    )
    for trip_id, stop_items in trip_stop_items:
        route_id = trip_to_route_all.get(trip_id, "")
        shape_id = trip_to_shape_all.get(trip_id, "")
        if not route_id:
            continue

        shape_line = shape_lines.get(shape_id, [])

        ordered_stops = []
        for sequence_value, stop_id in sorted(stop_items, key=lambda item: item[0]):
            coord = stop_coords.get(stop_id)
            if not coord:
                continue
            ordered_stops.append((sequence_value, stop_id, coord))

        if len(ordered_stops) < 2:
            continue

        stop_id_sequence = tuple(stop_id for _, stop_id, _ in ordered_stops)
        dedup_shape_key = shape_id if shape_id else "stops"
        connection_key = (route_id, dedup_shape_key, stop_id_sequence)
        existing_index = generated_connection_indexes.get(connection_key)
        service_active_today = active_service_ids is None or trip_id in trip_to_route
        if existing_index is not None:
            existing_properties = stop_connection_features[existing_index]["properties"]
            existing_properties["service_active_today"] = (
                existing_properties["service_active_today"] or service_active_today
            )
            continue

        max_stop_spacing_km = max(
            _distance_km(ordered_stops[index][2], ordered_stops[index + 1][2])
            for index in range(len(ordered_stops) - 1)
        )

        connection_coordinates: list[list[float]] = []
        if len(shape_line) >= 2:
            projected_points: list[tuple[int, float, list[float]]] = []
            for sequence_value, stop_id, coord in ordered_stops:
                along, projected_point = _project_point_to_polyline(coord, shape_line)
                projected_points.append((sequence_value, along, projected_point))

            projected_points.sort(key=lambda item: item[0])
            for index in range(len(projected_points) - 1):
                start_along = projected_points[index][1]
                end_along = projected_points[index + 1][1]
                segment = _extract_polyline_between(shape_line, start_along, end_along)
                if len(segment) < 2:
                    segment = [projected_points[index][2], projected_points[index + 1][2]]

                if not connection_coordinates:
                    connection_coordinates.extend(segment)
                else:
                    connection_coordinates.extend(segment[1:] if _points_close(connection_coordinates[-1], segment[0]) else segment)
        else:
            connection_coordinates = [coord for _, _, coord in ordered_stops]

        if len(connection_coordinates) < 2:
            continue

        stop_connection_features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": connection_coordinates,
                },
                "properties": {
                    "route_id": route_id,
                    "route_color": routes.get(route_id, {}).get("route_color", _color_from_route_id(route_id)),
                    "trip_id": trip_id,
                    "shape_id": shape_id,
                    "stop_count": len(ordered_stops),
                    "max_stop_spacing_km": round(max_stop_spacing_km, 3),
                    "service_active_today": service_active_today,
                },
            }
        )
        generated_connection_indexes[connection_key] = len(stop_connection_features) - 1

    # 路線形状は shapes.txt 由来のものだけを使う。
    # shapes.txt が無いフィードでは停留所連結線レイヤーが線形を担うため、
    # ここで連結線を路線形状に流用すると二重描画になる。
    route_features: list[dict[str, Any]] = []
    route_catalog: list[dict[str, Any]] = []
    for route_id, route in routes.items():
        lines = route_lines.get(route_id, [])
        geometry = None
        line_count = len(lines)

        if lines:
            geometry = {"type": "MultiLineString", "coordinates": lines}

        props = {
            "route_id": route_id,
            "route_short_name": route["route_short_name"],
            "route_long_name": route["route_long_name"],
            "route_color": route["route_color"],
            "route_text_color": route["route_text_color"],
            "line_count": line_count,
        }
        route_catalog.append(props)

        if geometry:
            route_features.append(
                {
                    "type": "Feature",
                    "geometry": geometry,
                    "properties": props,
                }
            )

    stop_features: list[dict[str, Any]] = []

    # 停留所ごとの通過路線・発時刻を辞書で事前計算
    stop_to_routes: dict[str, set[str]] = defaultdict(set)
    stop_to_all_routes: dict[str, set[str]] = defaultdict(set)
    stop_to_times: dict[str, set[str]] = defaultdict(set)

    for trip_id, stop_times in trip_stop_times.items():
        all_route_id = trip_to_route_all.get(trip_id, "")
        route_id = trip_to_route.get(trip_id, "")
        if all_route_id:
            for _, stop_id in stop_times:
                stop_to_all_routes[stop_id].add(all_route_id)
        if not route_id:
            continue
        for sequence, stop_id in stop_times:
            stop_to_routes[stop_id].add(route_id)
            arrival_time = trip_stop_times_map.get((trip_id, sequence))
            if arrival_time:
                stop_to_times[stop_id].add(arrival_time)

    del trip_stop_times, trip_stop_times_map, trip_stop_items

    for stop_id, coord in stop_coords.items():
        stop_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": coord},
                "properties": {
                    "stop_id": stop_id,
                    "stop_name": stop_names.get(stop_id, ""),
                    "stop_code": stop_codes.get(stop_id, ""),
                    "parent_station": stop_parent_station.get(stop_id, ""),
                    "routes": sorted(list(stop_to_routes.get(stop_id, set()))),
                    "routes_all": sorted(list(stop_to_all_routes.get(stop_id, set()))),
                    "times": sorted(list(stop_to_times.get(stop_id, set())), key=_time_sort_key),
                    "service_active_today": bool(stop_to_routes.get(stop_id)),
                    "service_date": service_date.isoformat(),
                    "service_label": service_label,
                },
            }
        )

    return {
        "agency_name": agency_name,
        "service_date": service_date.isoformat(),
        "service_label": service_label,
        "routes_geojson": {"type": "FeatureCollection", "features": route_features},
        "stops_geojson": {"type": "FeatureCollection", "features": stop_features},
        "stop_connections_geojson": {"type": "FeatureCollection", "features": stop_connection_features},
        "trip_to_route": trip_to_route,
        "route_catalog": sorted(route_catalog, key=lambda x: x["route_short_name"] or x["route_long_name"]),
    }
