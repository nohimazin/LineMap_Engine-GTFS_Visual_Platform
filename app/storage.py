import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

_DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "linemap.db"


class DataStore:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        self._gtfs_data: dict[str, dict[str, Any]] = {}
        self._active_gtfs_ids: list[str] = []
        self._map_data_cache: dict[str, Any] | None = None

        configured_path = db_path or os.environ.get("LINEMAP_DB_PATH") or _DEFAULT_DB_PATH
        self.db_path = Path(configured_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._load_from_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS blobs (
                    key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _load_blob(self, key: str, default: Any) -> Any:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT payload FROM blobs WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        return json.loads(row[0])

    def _save_blob(self, key: str, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO blobs(key, payload)
                VALUES(?, ?)
                ON CONFLICT(key) DO UPDATE SET payload = excluded.payload
                """,
                (key, data),
            )
            conn.commit()

    def _load_from_db(self) -> None:
        self._gtfs_data = self._load_blob("gtfs_data", {})
        self._active_gtfs_ids = self._load_blob("active_gtfs_ids", [])

    def list_gtfs(self) -> list[dict[str, Any]]:
        with self._lock:
            items: list[dict[str, Any]] = []
            for gid in sorted(self._gtfs_data.keys()):
                data = self._gtfs_data[gid]
                config = data["gtfs_rt_config"]
                items.append(
                    {
                        "gtfs_id": gid,
                        "agency_name": data["agency_name"],
                        "route_count": len(data["route_catalog"]),
                        "stop_count": len(data["stops_geojson"]["features"]),
                        "is_active": gid in self._active_gtfs_ids,
                        "gtfs_rt_url": config["gtfs_rt_url"],
                        "gtfs_trip_update_url": config["gtfs_trip_update_url"],
                        "interval_sec": config["interval_sec"],
                        "vehicle_color": config["vehicle_color"],
                    }
                )
            return items

    def delete_gtfs(self, gtfs_id: str) -> bool:
        with self._lock:
            if gtfs_id not in self._gtfs_data:
                return False

            del self._gtfs_data[gtfs_id]
            self._active_gtfs_ids = [gid for gid in self._active_gtfs_ids if gid != gtfs_id]
            self._map_data_cache = None
            self._save_blob("gtfs_data", self._gtfs_data)
            self._save_blob("active_gtfs_ids", self._active_gtfs_ids)
            return True

    def update_gtfs(
        self,
        routes_geojson: dict[str, Any],
        stops_geojson: dict[str, Any],
        stop_connections_geojson: dict[str, Any],
        trip_to_route: dict[str, str],
        route_catalog: list[dict[str, Any]],
        service_date: str,
        source_zip_base64: str,
        agency_name: str = "",
        gtfs_rt_url: str | None = None,
        interval_sec: int = 10,
        vehicle_color: str = "#e4572e",
        gtfs_trip_update_url: str | None = None,
        gtfs_id: str = "default",
        persist: bool = True,
    ) -> None:
        with self._lock:
            rt_config = {
                "gtfs_rt_url": gtfs_rt_url,
                "gtfs_trip_update_url": gtfs_trip_update_url,
                "interval_sec": max(5, min(interval_sec, 60)),
                "vehicle_color": vehicle_color or "#e4572e",
            }
            data = {
                "agency_name": agency_name,
                "routes_geojson": routes_geojson,
                "stops_geojson": stops_geojson,
                "stop_connections_geojson": stop_connections_geojson,
                "trip_to_route": trip_to_route,
                "route_catalog": route_catalog,
                "gtfs_rt_config": rt_config,
                "service_date": service_date,
                "source_zip_base64": source_zip_base64,
            }
            self._gtfs_data[gtfs_id] = data
            self._map_data_cache = None
            if gtfs_id not in self._active_gtfs_ids:
                self._active_gtfs_ids.append(gtfs_id)
            if persist:
                self._save_blob("gtfs_data", self._gtfs_data)
                self._save_blob("active_gtfs_ids", self._active_gtfs_ids)

    def flush(self) -> None:
        """Persist the in-memory state in a single write (used for batch updates)."""
        with self._lock:
            self._save_blob("gtfs_data", self._gtfs_data)
            self._save_blob("active_gtfs_ids", self._active_gtfs_ids)

    def active_gtfs_ids(self) -> list[str]:
        with self._lock:
            return list(self._active_gtfs_ids)

    def set_active_gtfs_ids(self, gtfs_ids: list[str]) -> None:
        with self._lock:
            invalid = [gid for gid in gtfs_ids if gid not in self._gtfs_data]
            if invalid or not gtfs_ids:
                raise ValueError("有効なGTFSを1つ以上指定してください。")
            self._active_gtfs_ids = list(dict.fromkeys(gtfs_ids))
            self._map_data_cache = None
            self._save_blob("active_gtfs_ids", self._active_gtfs_ids)

    def dataset_meta(self, gtfs_id: str) -> dict[str, Any] | None:
        """Return only the lightweight metadata used by API responses."""
        with self._lock:
            data = self._gtfs_data.get(gtfs_id)
            if not data:
                return None
            return {
                "agency_name": data["agency_name"],
                "gtfs_rt_config": dict(data["gtfs_rt_config"]),
                "service_date": data["service_date"],
                "source_zip_base64": data["source_zip_base64"],
            }

    def trip_to_route(self, gtfs_id: str) -> dict[str, str]:
        """Return the trip→route mapping without copying it (read-only use)."""
        with self._lock:
            data = self._gtfs_data.get(gtfs_id)
            if not data:
                return {}
            return data["trip_to_route"]

    def gtfs_data(self, gtfs_id: str) -> dict[str, Any] | None:
        with self._lock:
            data = self._gtfs_data.get(gtfs_id)
            if not data:
                return None
            return {
                "agency_name": data["agency_name"],
                "routes_geojson": data["routes_geojson"],
                "stops_geojson": data["stops_geojson"],
                "stop_connections_geojson": data["stop_connections_geojson"],
                "trip_to_route": dict(data["trip_to_route"]),
                "route_catalog": [dict(item) for item in data["route_catalog"]],
                "gtfs_rt_config": dict(data["gtfs_rt_config"]),
                "service_date": data["service_date"],
                "source_zip_base64": data["source_zip_base64"],
            }

    def active_map_data(self) -> dict[str, Any]:
        with self._lock:
            if self._map_data_cache is not None:
                return self._map_data_cache

            routes, stops, connections, catalog = [], [], [], []
            for gid in self._active_gtfs_ids:
                data = self._gtfs_data[gid]
                prefix = f"{gid}:"
                for collection, target in (
                    (data["routes_geojson"], routes),
                    (data["stops_geojson"], stops),
                    (data["stop_connections_geojson"], connections),
                ):
                    for feature in collection["features"]:
                        props = dict(feature["properties"])
                        if props.get("stop_id"):
                            props["stop_id"] = prefix + str(props["stop_id"])
                        for key in ("route_id",):
                            if props.get(key):
                                props[key] = prefix + str(props[key])
                        if props.get("routes"):
                            props["routes"] = [prefix + str(value) for value in props["routes"]]
                        if props.get("routes_all"):
                            props["routes_all"] = [prefix + str(value) for value in props["routes_all"]]
                        props["dataset_id"] = gid
                        target.append({
                            "type": feature["type"],
                            "geometry": feature["geometry"],
                            "properties": props,
                        })
                for item in data["route_catalog"]:
                    item = dict(item)
                    item["route_id"] = prefix + str(item["route_id"])
                    item["dataset_id"] = gid
                    catalog.append(item)
            result = {
                "routes": {"type": "FeatureCollection", "features": routes},
                "stops": {"type": "FeatureCollection", "features": stops},
                "stop_connections": {"type": "FeatureCollection", "features": connections},
                "route_catalog": catalog,
                "active_gtfs_ids": list(self._active_gtfs_ids),
            }
            self._map_data_cache = result
            return result

    def update_gtfs_rt_config(self, gtfs_id: str, gtfs_rt_url: str | None, interval_sec: int, vehicle_color: str, gtfs_trip_update_url: str | None = None) -> None:
        with self._lock:
            if gtfs_id not in self._gtfs_data:
                raise ValueError(f"GTFS {gtfs_id} が見つかりません")
            self._gtfs_data[gtfs_id]["gtfs_rt_config"] = {
                "gtfs_rt_url": gtfs_rt_url,
                "gtfs_trip_update_url": gtfs_trip_update_url,
                "interval_sec": max(5, min(interval_sec, 60)),
                "vehicle_color": vehicle_color,
            }
            self._save_blob("gtfs_data", self._gtfs_data)
