import asyncio
import base64
import logging
import re
import zipfile
from contextlib import asynccontextmanager, suppress
from datetime import date
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, HttpUrl

from app.gtfs import parse_gtfs_zip
from app.namespace import namespace_vehicle_route_id
from app.rt import RealtimeVehicleService
from app.storage import DataStore

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50MB
# gtfs_id は既存の日本語データセット名も許容しつつ、空白・区切り記号・制御文字を禁止する
_GTFS_ID_PATTERN = re.compile(r"^[^\s:/\\\x00-\x1f\x7f]{1,64}$")


class DatasetSettingsRequest(BaseModel):
    gtfs_id: str = "default"
    gtfs_rt_url: HttpUrl | None = None
    gtfs_trip_update_url: HttpUrl | None = None
    interval_sec: int = 10
    vehicle_color: str = "#e4572e"


class ActiveDatasetsRequest(BaseModel):
    gtfs_ids: list[str]


store = DataStore()
rt_services: dict[str, RealtimeVehicleService] = {}
rt_tasks: dict[str, asyncio.Task] = {}

static_dir = Path(__file__).resolve().parent.parent / "static"


def _validate_gtfs_id(gtfs_id: str) -> str:
    value = (gtfs_id or "").strip()
    if value in {".", ".."} or not _GTFS_ID_PATTERN.fullmatch(value):
        raise HTTPException(
            status_code=400,
            detail="gtfs_id は空白・コロン・スラッシュ・制御文字を含まず64文字以内で指定してください。",
        )
    return value


def _stop_rt_task(gtfs_id: str) -> None:
    task = rt_tasks.pop(gtfs_id, None)
    if task is not None:
        task.cancel()


def _start_rt_task(gtfs_id: str) -> None:
    _stop_rt_task(gtfs_id)
    service = rt_services.get(gtfs_id)
    if service is None or not service.status().get("url"):
        return
    rt_tasks[gtfs_id] = asyncio.create_task(
        service.polling_loop(lambda gid=gtfs_id: store.trip_to_route(gid))
    )


def _refresh_service_data_if_needed() -> None:
    today = date.today().isoformat()
    refreshed = False
    for gid in store.active_gtfs_ids():
        meta = store.dataset_meta(gid)
        if meta is None or meta["service_date"] == today:
            continue
        try:
            source_zip = meta["source_zip_base64"]
            if not source_zip:
                continue
            parsed = parse_gtfs_zip(base64.b64decode(source_zip))
            config = meta["gtfs_rt_config"]
            store.update_gtfs(
                routes_geojson=parsed["routes_geojson"],
                stops_geojson=parsed["stops_geojson"],
                stop_connections_geojson=parsed["stop_connections_geojson"],
                trip_to_route=parsed["trip_to_route"],
                route_catalog=parsed["route_catalog"],
                agency_name=parsed["agency_name"],
                gtfs_rt_url=config["gtfs_rt_url"],
                gtfs_trip_update_url=config["gtfs_trip_update_url"],
                interval_sec=config["interval_sec"],
                vehicle_color=config["vehicle_color"],
                gtfs_id=gid,
                service_date=parsed["service_date"],
                source_zip_base64=source_zip,
                persist=False,
            )
            refreshed = True
        except Exception:  # noqa: BLE001
            # 1データセットの再解析失敗で他のデータセットやAPI全体を止めない
            logger.exception("GTFSデータセット %s の日次再解析に失敗しました", gid)
    if refreshed:
        store.flush()


@asynccontextmanager
async def lifespan(_: FastAPI):
    for item in store.list_gtfs():
        gid = item["gtfs_id"]
        meta = store.dataset_meta(gid)
        if meta is None:
            continue
        config = meta["gtfs_rt_config"]
        service = RealtimeVehicleService()
        service.configure(config["gtfs_rt_url"], config["interval_sec"], config["gtfs_trip_update_url"])
        rt_services[gid] = service
        _start_rt_task(gid)
    try:
        yield
    finally:
        tasks = list(rt_tasks.values())
        for gid in list(rt_tasks.keys()):
            _stop_rt_task(gid)
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        rt_services.clear()
        rt_tasks.clear()


app = FastAPI(title="LineMap Engine GTFS Visual Platform", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def disable_cache_for_web_assets(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(static_dir / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/upload")
async def upload_gtfs(
    file: UploadFile = File(...),
    gtfs_id: str = Query("default"),
    gtfs_rt_url: HttpUrl | None = Query(None),
    gtfs_trip_update_url: HttpUrl | None = Query(None),
    interval_sec: int = Query(10, ge=5, le=60),
    vehicle_color: str = Query("#e4572e"),
) -> dict[str, int | str]:
    gtfs_id = _validate_gtfs_id(gtfs_id)
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="GTFS ZIPファイルを指定してください。")

    raw_zip = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw_zip) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="GTFS ZIPファイルが大きすぎます（上限50MB）。")
    try:
        parsed = await asyncio.to_thread(parse_gtfs_zip, raw_zip)
    except (ValueError, zipfile.BadZipFile) as exc:
        detail = str(exc) or "有効なGTFS ZIPファイルを指定してください。"
        raise HTTPException(status_code=400, detail=detail) from exc

    source_zip_base64 = base64.b64encode(raw_zip).decode("ascii")
    await asyncio.to_thread(
        store.update_gtfs,
        routes_geojson=parsed["routes_geojson"],
        stops_geojson=parsed["stops_geojson"],
        stop_connections_geojson=parsed["stop_connections_geojson"],
        trip_to_route=parsed["trip_to_route"],
        route_catalog=parsed["route_catalog"],
        agency_name=parsed["agency_name"],
        gtfs_rt_url=str(gtfs_rt_url) if gtfs_rt_url else None,
        gtfs_trip_update_url=str(gtfs_trip_update_url) if gtfs_trip_update_url else None,
        interval_sec=interval_sec,
        vehicle_color=vehicle_color,
        gtfs_id=gtfs_id,
        service_date=parsed["service_date"],
        source_zip_base64=source_zip_base64,
    )
    config = store.dataset_meta(gtfs_id)["gtfs_rt_config"]
    service = rt_services.setdefault(gtfs_id, RealtimeVehicleService())
    service.configure(config["gtfs_rt_url"], config["interval_sec"], config["gtfs_trip_update_url"])
    if config["gtfs_rt_url"]:
        await service.fetch_once(parsed["trip_to_route"])

    _start_rt_task(gtfs_id)

    return {
        "message": "GTFSを登録しました。",
        "gtfs_id": gtfs_id,
        "routes": len(parsed["routes_geojson"]["features"]),
        "stops": len(parsed["stops_geojson"]["features"]),
        "stop_connections": len(parsed["stop_connections_geojson"]["features"]),
    }


@app.get("/routes")
def routes() -> dict:
    _refresh_service_data_if_needed()
    return store.active_map_data()["routes"]


@app.get("/route_catalog")
def route_catalog() -> list[dict]:
    _refresh_service_data_if_needed()
    return store.active_map_data()["route_catalog"]


@app.get("/stops")
def stops() -> dict:
    _refresh_service_data_if_needed()
    return store.active_map_data()["stops"]


@app.get("/stop_connections")
def stop_connections() -> dict:
    _refresh_service_data_if_needed()
    return store.active_map_data()["stop_connections"]


@app.get("/agency")
def agency() -> dict[str, str]:
    _refresh_service_data_if_needed()
    names = []
    for gtfs_id in store.active_gtfs_ids():
        meta = store.dataset_meta(gtfs_id)
        if meta["agency_name"]:
            names.append(meta["agency_name"])
    return {"agency_name": " / ".join(names)}


@app.get("/vehicles")
def vehicles() -> dict:
    features = []
    statuses = {}
    for gid in store.active_gtfs_ids():
        service = rt_services.get(gid)
        if not service:
            continue
        meta = store.dataset_meta(gid)
        config = meta["gtfs_rt_config"]
        color = config["vehicle_color"]
        agency_name = meta["agency_name"]
        for feature in service.vehicles()["features"]:
            feature = dict(feature)
            properties = {
                **feature.get("properties", {}),
                "dataset_id": gid,
                "vehicle_color": color,
                "vehicle_agency_name": agency_name,
            }
            if properties.get("vehicle_id"):
                properties["vehicle_id"] = f"{gid}:{properties['vehicle_id']}"
            if properties.get("route_id"):
                properties["route_id"] = namespace_vehicle_route_id(properties["route_id"], gid)
            feature["properties"] = properties
            features.append(feature)
        statuses[gid] = service.status()
    return {
        "vehicles": {"type": "FeatureCollection", "features": features},
        "status": statuses,
    }


@app.get("/gtfs_list")
def gtfs_list() -> dict:
    return {"gtfs_list": store.list_gtfs()}


@app.delete("/gtfs/delete")
async def delete_gtfs(gtfs_id: str) -> dict:
    gtfs_id = _validate_gtfs_id(gtfs_id)
    if store.delete_gtfs(gtfs_id):
        _stop_rt_task(gtfs_id)
        rt_services.pop(gtfs_id, None)
        return {
            "message": f"GTFS {gtfs_id} を削除しました",
            "list": store.list_gtfs(),
        }
    raise HTTPException(status_code=404, detail=f"GTFS {gtfs_id} が見つかりません")


@app.post("/gtfs/active")
def active_gtfs(payload: ActiveDatasetsRequest) -> dict:
    try:
        store.set_active_gtfs_ids(payload.gtfs_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"active_gtfs_ids": store.active_gtfs_ids()}


@app.post("/settings/dataset")
async def update_dataset_settings(payload: DatasetSettingsRequest) -> dict:
    gtfs_id = _validate_gtfs_id(payload.gtfs_id)
    meta = store.dataset_meta(gtfs_id)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"GTFS {gtfs_id} が見つかりません")

    trip_update_url = str(payload.gtfs_trip_update_url) if payload.gtfs_trip_update_url else None
    service = rt_services.setdefault(gtfs_id, RealtimeVehicleService())
    service.configure(
        str(payload.gtfs_rt_url) if payload.gtfs_rt_url else None,
        payload.interval_sec,
        trip_update_url,
    )
    status = service.status()
    store.update_gtfs_rt_config(
        gtfs_id,
        status["url"],
        status["interval_sec"],
        payload.vehicle_color,
        trip_update_url,
    )
    if payload.gtfs_rt_url:
        await service.fetch_once(store.trip_to_route(gtfs_id))
    _start_rt_task(gtfs_id)
    return {
        "message": "GTFSとGTFS-RT設定を保存しました。",
        "gtfs_id": gtfs_id,
        "status": {**service.status(), "vehicle_color": payload.vehicle_color},
    }


if __name__ == "__main__":
    import uvicorn

    app_dir = Path(__file__).resolve().parent
    project_dir = app_dir.parent
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
        app_dir=str(project_dir),
        reload_dirs=[str(project_dir)],
    )
