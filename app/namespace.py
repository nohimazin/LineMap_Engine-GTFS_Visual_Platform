"""GTFS ID の名前空間ユーティリティ。"""


def namespace_vehicle_route_id(route_id: str, gtfs_id: str) -> str:
    """Keep realtime route IDs consistent with IDs returned by active_map_data."""
    route_id = str(route_id or "")
    if not route_id or route_id.startswith(f"{gtfs_id}:"):
        return route_id
    return f"{gtfs_id}:{route_id}"
