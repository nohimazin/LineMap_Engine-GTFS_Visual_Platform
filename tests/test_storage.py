from pathlib import Path

from app.storage import DataStore


def _update(store: DataStore, gtfs_id: str = "alpha", *, persist: bool = True, route_id: str = "r1") -> None:
    store.update_gtfs(
        routes_geojson={
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
                    "properties": {"route_id": route_id, "routes": [route_id], "routes_all": [route_id]},
                }
            ],
        },
        stops_geojson={
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [0, 0]},
                    "properties": {"stop_id": "s1"},
                }
            ],
        },
        stop_connections_geojson={"type": "FeatureCollection", "features": []},
        trip_to_route={"t1": route_id},
        route_catalog=[{"route_id": route_id, "route_short_name": "1"}],
        service_date="2026-01-01",
        source_zip_base64="",
        agency_name="Agency",
        gtfs_id=gtfs_id,
        persist=persist,
    )


def test_active_map_data_namespaces_ids_and_caches(tmp_path: Path) -> None:
    store = DataStore(db_path=tmp_path / "linemap.db")
    _update(store)

    first = store.active_map_data()
    assert first is store.active_map_data()

    route_props = first["routes"]["features"][0]["properties"]
    assert route_props["route_id"] == "alpha:r1"
    assert route_props["routes"] == ["alpha:r1"]
    assert route_props["routes_all"] == ["alpha:r1"]
    assert route_props["dataset_id"] == "alpha"

    stop_props = first["stops"]["features"][0]["properties"]
    assert stop_props["stop_id"] == "alpha:s1"
    assert stop_props["dataset_id"] == "alpha"
    assert first["route_catalog"][0]["route_id"] == "alpha:r1"


def test_cache_is_invalidated_by_updates(tmp_path: Path) -> None:
    store = DataStore(db_path=tmp_path / "linemap.db")
    _update(store)
    store.active_map_data()

    _update(store, route_id="r2")
    assert store.active_map_data()["routes"]["features"][0]["properties"]["route_id"] == "alpha:r2"

    store.set_active_gtfs_ids(["alpha"])
    assert store.active_map_data()["active_gtfs_ids"] == ["alpha"]

    assert store.delete_gtfs("alpha") is True
    assert store.active_map_data()["routes"]["features"] == []


def test_persist_false_requires_flush(tmp_path: Path) -> None:
    db_path = tmp_path / "linemap.db"
    store = DataStore(db_path=db_path)
    _update(store, persist=False)

    assert DataStore(db_path=db_path).list_gtfs() == []

    store.flush()
    reloaded = DataStore(db_path=db_path)
    assert [item["gtfs_id"] for item in reloaded.list_gtfs()] == ["alpha"]
    assert reloaded.dataset_meta("alpha")["agency_name"] == "Agency"
    assert reloaded.trip_to_route("alpha") == {"t1": "r1"}


def test_dataset_meta_and_missing_gtfs(tmp_path: Path) -> None:
    store = DataStore(db_path=tmp_path / "linemap.db")
    _update(store)

    meta = store.dataset_meta("alpha")
    assert meta is not None
    assert meta["service_date"] == "2026-01-01"
    assert meta["gtfs_rt_config"]["interval_sec"] == 10

    assert store.dataset_meta("missing") is None
    assert store.trip_to_route("missing") == {}
    assert store.gtfs_data("missing") is None
