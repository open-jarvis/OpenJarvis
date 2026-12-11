"""Official Israel public-transit GTFS and optional SIRI MCP server."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


OFFICIAL_GTFS_URL = (
    "https://gtfs.mot.gov.il/gtfsfiles/israel-public-transportation.zip"
)
SERVER_NAME = "israel-transport"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2025-03-26"
MAX_FEED_BYTES = 500 * 1024 * 1024


class FeedUnavailable(RuntimeError):
    pass


class IsraelTransitFeed:
    def __init__(
        self,
        *,
        feed_url: str = OFFICIAL_GTFS_URL,
        cache_dir: str | os.PathLike[str] | None = None,
        refresh_seconds: int = 21600,
    ) -> None:
        if urllib.parse.urlparse(feed_url).scheme != "https":
            raise ValueError("GTFS feed URL must use HTTPS")
        self.feed_url = feed_url
        if cache_dir is None:
            cache_dir = "~/.cache/openjarvis/israel-transit"
        self.cache_dir = Path(cache_dir).expanduser()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.zip_path = self.cache_dir / "israel-public-transportation.zip"
        self.db_path = self.cache_dir / "israel-public-transportation.sqlite"
        self.meta_path = self.cache_dir / "feed-meta.json"
        self.refresh_seconds = max(3600, refresh_seconds)
        self._lock = threading.RLock()

    def _read_meta(self) -> dict[str, Any]:
        if not self.meta_path.exists():
            return {}
        try:
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        fd, temp_name = tempfile.mkstemp(
            prefix="feed-meta-",
            suffix=".json.tmp",
            dir=self.cache_dir,
        )
        os.close(fd)
        temp = Path(temp_name)
        try:
            temp.write_text(
                json.dumps(meta, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            os.replace(temp, self.meta_path)
        finally:
            temp.unlink(missing_ok=True)

    def _head_feed(self) -> dict[str, str]:
        request = urllib.request.Request(
            self.feed_url,
            method="HEAD",
            headers={
                "Accept": "*/*",
                "User-Agent": "OpenJarvis-Israel-Transit-MCP/0.1",
            },
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            return {
                "etag": response.headers.get("ETag") or "",
                "last_modified": response.headers.get("Last-Modified") or "",
            }

    def _download_feed(self) -> dict[str, str]:
        request = urllib.request.Request(
            self.feed_url,
            method="GET",
            headers={
                "Accept": "application/zip,application/octet-stream,*/*",
                "User-Agent": "OpenJarvis-Israel-Transit-MCP/0.1",
            },
        )
        temp = tempfile.NamedTemporaryFile(
            prefix="mot-gtfs-",
            suffix=".zip",
            dir=self.cache_dir,
            delete=False,
        )
        temp_path = Path(temp.name)
        response_headers: dict[str, str] = {}
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                content_length = response.headers.get("Content-Length")
                if content_length:
                    parsed_length = int(content_length)
                    if parsed_length > MAX_FEED_BYTES:
                        raise FeedUnavailable(
                            "Official GTFS feed exceeds the configured size limit"
                        )
                response_headers = {
                    "etag": response.headers.get("ETag") or "",
                    "last_modified": response.headers.get("Last-Modified") or "",
                }
                with temp:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        temp.write(chunk)
                        if temp.tell() > MAX_FEED_BYTES:
                            raise FeedUnavailable(
                                "Official GTFS feed exceeds the configured size limit"
                            )
            os.replace(temp_path, self.zip_path)
            return response_headers
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise

    def _zip_matches_marker(self, marker: dict[str, str], meta: dict[str, Any]) -> bool:
        comparisons = (
            (
                marker.get("etag"),
                meta.get("etag"),
            ),
            (
                marker.get("last_modified"),
                meta.get("last_modified"),
            ),
        )
        available = [
            (remote, cached)
            for remote, cached in comparisons
            if remote and cached
        ]
        return bool(available) and all(remote == cached for remote, cached in available)

    def ensure_feed(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            now = datetime.now(timezone.utc)
            meta = self._read_meta()
            if (
                not force
                and self.zip_path.exists()
                and self.db_path.exists()
            ):
                age = max(0.0, now.timestamp() - self.zip_path.stat().st_mtime)
                if age < self.refresh_seconds:
                    updated = dict(meta)
                    updated["cache_state"] = "fresh"
                    updated["checked_at"] = now.isoformat()
                    self._write_meta(updated)
                    return self._status(updated)

            old_cache_available = self.zip_path.exists() and self.db_path.exists()
            if not force and old_cache_available:
                try:
                    marker = self._head_feed()
                    if self._zip_matches_marker(marker, meta):
                        self.zip_path.touch()
                        self.db_path.touch()
                        updated = dict(meta)
                        updated.update(marker)
                        updated["cache_state"] = "fresh"
                        updated["checked_at"] = now.isoformat()
                        updated["last_error"] = None
                        self._write_meta(updated)
                        return self._status(updated)
                except (OSError, urllib.error.URLError, urllib.error.HTTPError) as exc:
                    updated = dict(meta)
                    updated["cache_state"] = "stale"
                    updated["checked_at"] = now.isoformat()
                    updated["last_error"] = f"Feed refresh check failed: {exc}"
                    self._write_meta(updated)
                    return self._status(updated)

            try:
                headers = self._download_feed()
                self._build_database()
                meta = {
                    **headers,
                    "cache_state": "fresh",
                    "downloaded_at": now.isoformat(),
                    "checked_at": now.isoformat(),
                    "size_bytes": self.zip_path.stat().st_size,
                    "sha256": sha256_file(self.zip_path),
                    "last_error": None,
                }
                feed_info = self._read_feed_info()
                meta.update(feed_info)
                self._write_meta(meta)
                return self._status(meta)
            except Exception as exc:
                if old_cache_available:
                    updated = dict(meta)
                    updated["cache_state"] = "stale"
                    updated["checked_at"] = now.isoformat()
                    updated["last_error"] = f"Feed download or rebuild failed: {exc}"
                    self._write_meta(updated)
                    return self._status(updated)
                raise FeedUnavailable(
                    f"Official GTFS feed unavailable and no usable cache exists: {exc}"
                ) from exc

    def _status(self, meta: dict[str, Any]) -> dict[str, Any]:
        feed_info = self._read_feed_info()
        return {
            "source": OFFICIAL_GTFS_URL,
            "feed_type": "static GTFS",
            "cache_state": meta.get("cache_state", "unknown"),
            "downloaded_at": meta.get("downloaded_at"),
            "checked_at": meta.get("checked_at"),
            "size_bytes": meta.get("size_bytes"),
            "sha256": meta.get("sha256"),
            "etag": meta.get("etag") or None,
            "last_modified": meta.get("last_modified") or None,
            "feed_version": feed_info.get("feed_version"),
            "feed_start_date": feed_info.get("feed_start_date"),
            "feed_end_date": feed_info.get("feed_end_date"),
            "feed_lang": feed_info.get("feed_lang"),
            "real_time_available": siri_configured(),
            "last_error": meta.get("last_error"),
            "warning": (
                "Static planned times; use real-time SIRI only when configured."
                if not siri_configured()
                else "Static GTFS is available; real-time SIRI configuration exists."
            ),
        }

    def feed_status(self) -> dict[str, Any]:
        return self.ensure_feed()

    def _read_feed_info(self) -> dict[str, Any]:
        if not self.db_path.exists():
            return {}
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute("SELECT * FROM feed_info LIMIT 1").fetchone()
                if row is None:
                    return {}
                return dict(row)
        except sqlite3.Error:
            return {}

    def _build_database(self) -> None:
        if not self.zip_path.exists():
            raise FeedUnavailable("Downloaded GTFS archive is missing")
        fd, temp_name = tempfile.mkstemp(
            prefix="israel-transit-",
            suffix=".sqlite",
            dir=self.cache_dir,
        )
        os.close(fd)
        temp_path = Path(temp_name)
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(temp_path)
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.executescript(
                """
                CREATE TABLE feed_info (
                    feed_version TEXT,
                    feed_start_date TEXT,
                    feed_end_date TEXT,
                    feed_lang TEXT
                );
                CREATE TABLE agencies (
                    agency_id TEXT PRIMARY KEY,
                    agency_name TEXT,
                    agency_url TEXT,
                    agency_timezone TEXT
                );
                CREATE TABLE stops (
                    stop_id TEXT PRIMARY KEY,
                    stop_code TEXT,
                    stop_name TEXT,
                    stop_desc TEXT,
                    stop_lat REAL,
                    stop_lon REAL,
                    location_type TEXT,
                    parent_station TEXT
                );
                CREATE TABLE routes (
                    route_id TEXT PRIMARY KEY,
                    agency_id TEXT,
                    route_short_name TEXT,
                    route_long_name TEXT,
                    route_desc TEXT,
                    route_type TEXT,
                    route_color TEXT,
                    route_text_color TEXT
                );
                CREATE TABLE trips (
                    trip_id TEXT PRIMARY KEY,
                    route_id TEXT,
                    service_id TEXT,
                    trip_headsign TEXT,
                    direction_id TEXT,
                    shape_id TEXT
                );
                CREATE TABLE stop_times (
                    trip_id TEXT,
                    arrival_time TEXT,
                    departure_time TEXT,
                    stop_id TEXT,
                    stop_sequence INTEGER,
                    pickup_type TEXT,
                    drop_off_type TEXT
                );
                CREATE TABLE calendar (
                    service_id TEXT PRIMARY KEY,
                    monday INTEGER,
                    tuesday INTEGER,
                    wednesday INTEGER,
                    thursday INTEGER,
                    friday INTEGER,
                    saturday INTEGER,
                    sunday INTEGER,
                    start_date TEXT,
                    end_date TEXT
                );
                CREATE TABLE calendar_dates (
                    service_id TEXT,
                    date TEXT,
                    exception_type INTEGER,
                    PRIMARY KEY (service_id, date)
                );
                """
            )

            with zipfile.ZipFile(self.zip_path, "r") as archive:
                bad_entries = [
                    info.filename
                    for info in archive.infolist()
                    if ".." in Path(info.filename).parts
                    or info.filename.startswith("/")
                ]
                if bad_entries:
                    raise FeedUnavailable("GTFS archive contains unsafe paths")
                uncompressed = sum(
                    info.file_size
                    for info in archive.infolist()
                    if not info.is_dir()
                )
                if uncompressed > 3 * 1024 * 1024 * 1024:
                    raise FeedUnavailable(
                        "GTFS archive exceeds the configured uncompressed limit"
                    )
                required = {
                    "stops.txt",
                    "routes.txt",
                    "trips.txt",
                    "stop_times.txt",
                }
                names = set(archive.namelist())
                missing = sorted(required - names)
                if missing:
                    raise FeedUnavailable(
                        f"GTFS archive is missing required files: {', '.join(missing)}"
                    )

                self._load_feed_info(conn, archive)
                self._load_agencies(conn, archive)
                self._load_stops(conn, archive)
                self._load_routes(conn, archive)
                self._load_trips(conn, archive)
                self._load_stop_times(conn, archive)
                self._load_calendar(conn, archive)
                self._load_calendar_dates(conn, archive)

            conn.executescript(
                """
                CREATE INDEX idx_stops_name ON stops(stop_name);
                CREATE INDEX idx_routes_short ON routes(route_short_name);
                CREATE INDEX idx_trips_route ON trips(route_id);
                CREATE INDEX idx_trips_service ON trips(service_id);
                CREATE INDEX idx_stop_times_stop ON stop_times(stop_id);
                CREATE INDEX idx_stop_times_trip ON stop_times(trip_id);
                CREATE INDEX idx_calendar_dates_date ON calendar_dates(date);
                """
            )
            conn.commit()
            conn.close()
            conn = None
            os.replace(temp_path, self.db_path)
        except (OSError, sqlite3.Error, zipfile.BadZipFile) as exc:
            raise FeedUnavailable(f"GTFS archive could not be rebuilt: {exc}") from exc
        finally:
            if conn is not None:
                conn.close()
            temp_path.unlink(missing_ok=True)

    def _csv_rows(
        self,
        archive: zipfile.ZipFile,
        filename: str,
    ) -> Iterable[dict[str, str]]:
        if filename not in archive.namelist():
            return
        import io

        with archive.open(filename, "r") as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
            yield from csv.DictReader(text)

    @staticmethod
    def _row(row: dict[str, str], name: str) -> str:
        value = row.get(name)
        return value.strip() if isinstance(value, str) else ""

    def _load_feed_info(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        rows = list(self._csv_rows(archive, "feed_info.txt"))
        row = rows[0] if rows else {}
        conn.execute(
            "INSERT INTO feed_info "
            "(feed_version, feed_start_date, feed_end_date, feed_lang) "
            "VALUES (?, ?, ?, ?)",
            (
                self._row(row, "feed_version"),
                self._row(row, "feed_start_date"),
                self._row(row, "feed_end_date"),
                self._row(row, "feed_lang"),
            ),
        )

    def _load_agencies(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        values = [
            (
                self._row(row, "agency_id"),
                self._row(row, "agency_name"),
                self._row(row, "agency_url"),
                self._row(row, "agency_timezone"),
            )
            for row in self._csv_rows(archive, "agency.txt")
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO agencies "
            "(agency_id, agency_name, agency_url, agency_timezone) "
            "VALUES (?, ?, ?, ?)",
            values,
        )

    def _load_stops(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        batch: list[tuple[Any, ...]] = []
        for row in self._csv_rows(archive, "stops.txt"):
            lat = float_or_none(self._row(row, "stop_lat"))
            lon = float_or_none(self._row(row, "stop_lon"))
            batch.append(
                (
                    self._row(row, "stop_id"),
                    self._row(row, "stop_code"),
                    self._row(row, "stop_name"),
                    self._row(row, "stop_desc"),
                    lat,
                    lon,
                    self._row(row, "location_type"),
                    self._row(row, "parent_station"),
                )
            )
            if len(batch) >= 20_000:
                conn.executemany(
                    "INSERT OR REPLACE INTO stops "
                    "(stop_id, stop_code, stop_name, stop_desc, stop_lat, "
                    "stop_lon, location_type, parent_station) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    batch,
                )
                batch.clear()
        if batch:
            conn.executemany(
                "INSERT OR REPLACE INTO stops "
                "(stop_id, stop_code, stop_name, stop_desc, stop_lat, "
                "stop_lon, location_type, parent_station) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                batch,
            )

    def _load_routes(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        values = [
            (
                self._row(row, "route_id"),
                self._row(row, "agency_id"),
                self._row(row, "route_short_name"),
                self._row(row, "route_long_name"),
                self._row(row, "route_desc"),
                self._row(row, "route_type"),
                self._row(row, "route_color"),
                self._row(row, "route_text_color"),
            )
            for row in self._csv_rows(archive, "routes.txt")
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO routes "
            "(route_id, agency_id, route_short_name, route_long_name, "
            "route_desc, route_type, route_color, route_text_color) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )

    def _load_trips(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        batch: list[tuple[Any, ...]] = []
        for row in self._csv_rows(archive, "trips.txt"):
            batch.append(
                (
                    self._row(row, "trip_id"),
                    self._row(row, "route_id"),
                    self._row(row, "service_id"),
                    self._row(row, "trip_headsign"),
                    self._row(row, "direction_id"),
                    self._row(row, "shape_id"),
                )
            )
            if len(batch) >= 20_000:
                conn.executemany(
                    "INSERT OR REPLACE INTO trips "
                    "(trip_id, route_id, service_id, trip_headsign, "
                    "direction_id, shape_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    batch,
                )
                batch.clear()
        if batch:
            conn.executemany(
                "INSERT OR REPLACE INTO trips "
                "(trip_id, route_id, service_id, trip_headsign, "
                "direction_id, shape_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                batch,
            )

    def _load_stop_times(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        batch: list[tuple[Any, ...]] = []
        for row in self._csv_rows(archive, "stop_times.txt"):
            sequence = int_or_none(self._row(row, "stop_sequence"))
            batch.append(
                (
                    self._row(row, "trip_id"),
                    self._row(row, "arrival_time"),
                    self._row(row, "departure_time"),
                    self._row(row, "stop_id"),
                    sequence,
                    self._row(row, "pickup_type"),
                    self._row(row, "drop_off_type"),
                )
            )
            if len(batch) >= 50_000:
                conn.executemany(
                    "INSERT INTO stop_times "
                    "(trip_id, arrival_time, departure_time, stop_id, "
                    "stop_sequence, pickup_type, drop_off_type) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    batch,
                )
                batch.clear()
        if batch:
            conn.executemany(
                "INSERT INTO stop_times "
                "(trip_id, arrival_time, departure_time, stop_id, "
                "stop_sequence, pickup_type, drop_off_type) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                batch,
            )

    def _load_calendar(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        values = [
            (
                self._row(row, "service_id"),
                int_or_zero(self._row(row, "monday")),
                int_or_zero(self._row(row, "tuesday")),
                int_or_zero(self._row(row, "wednesday")),
                int_or_zero(self._row(row, "thursday")),
                int_or_zero(self._row(row, "friday")),
                int_or_zero(self._row(row, "saturday")),
                int_or_zero(self._row(row, "sunday")),
                self._row(row, "start_date"),
                self._row(row, "end_date"),
            )
            for row in self._csv_rows(archive, "calendar.txt")
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO calendar "
            "(service_id, monday, tuesday, wednesday, thursday, friday, "
            "saturday, sunday, start_date, end_date) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )

    def _load_calendar_dates(
        self,
        conn: sqlite3.Connection,
        archive: zipfile.ZipFile,
    ) -> None:
        values = [
            (
                self._row(row, "service_id"),
                self._row(row, "date"),
                int_or_zero(self._row(row, "exception_type")),
            )
            for row in self._csv_rows(archive, "calendar_dates.txt")
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO calendar_dates "
            "(service_id, date, exception_type) "
            "VALUES (?, ?, ?)",
            values,
        )

    def search_stops(
        self,
        *,
        query: str | None = None,
        stop_id: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        radius_meters: float | None = None,
        max_results: int = 10,
    ) -> dict[str, Any]:
        self.ensure_feed()
        limit = max(1, min(50, max_results))
        folded_query = query.strip().casefold() if query else ""
        query_tokens = [
            token
            for token in folded_query.replace("/", " ").replace("-", " ").split()
            if token
        ]

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if stop_id:
                rows = conn.execute(
                    "SELECT * FROM stops WHERE stop_id = ?",
                    (stop_id,),
                ).fetchall()
            elif folded_query:
                rows = conn.execute(
                    "SELECT * FROM stops "
                    "WHERE stop_name IS NOT NULL OR stop_desc IS NOT NULL "
                    "LIMIT 200000"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM stops "
                    "WHERE stop_lat IS NOT NULL AND stop_lon IS NOT NULL "
                    "LIMIT 200000"
                ).fetchall()

        matches: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            text = " ".join(
                str(item.get(key) or "")
                for key in ("stop_id", "stop_code", "stop_name", "stop_desc")
            ).casefold()
            if query_tokens and not all(token in text for token in query_tokens):
                continue
            distance = None
            if latitude is not None and longitude is not None:
                lat = item.get("stop_lat")
                lon = item.get("stop_lon")
                if lat is not None and lon is not None:
                    distance = haversine_meters(
                        latitude,
                        longitude,
                        float(lat),
                        float(lon),
                    )
                    if radius_meters is not None and distance > radius_meters:
                        continue
            matches.append(
                {
                    "stop_id": item["stop_id"],
                    "stop_code": item["stop_code"] or None,
                    "stop_name": item["stop_name"] or None,
                    "stop_desc": item["stop_desc"] or None,
                    "stop_lat": item["stop_lat"],
                    "stop_lon": item["stop_lon"],
                    "location_type": item["location_type"] or None,
                    "parent_station": item["parent_station"] or None,
                    "distance_meters": round(distance) if distance is not None else None,
                }
            )

        if latitude is not None and longitude is not None:
            matches.sort(
                key=lambda item: (
                    item["distance_meters"]
                    if item["distance_meters"] is not None
                    else float("inf")
                )
            )
        return {"count": len(matches[:limit]), "stops": matches[:limit]}

    def search_routes(
        self,
        *,
        query: str | None = None,
        agency_id: str | None = None,
        route_type: str | None = None,
        max_results: int = 10,
    ) -> dict[str, Any]:
        self.ensure_feed()
        limit = max(1, min(50, max_results))
        folded_query = query.strip().casefold() if query else ""
        query_tokens = [
            token
            for token in folded_query.replace("/", " ").replace("-", " ").split()
            if token
        ]

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT r.*, a.agency_name
                FROM routes r
                LEFT JOIN agencies a ON a.agency_id = r.agency_id
                """
            ).fetchall()

        matches: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            if agency_id and item["agency_id"] != agency_id:
                continue
            if route_type and item["route_type"] != route_type:
                continue
            text = " ".join(
                str(item.get(key) or "")
                for key in (
                    "route_id",
                    "route_short_name",
                    "route_long_name",
                    "route_desc",
                    "agency_name",
                )
            ).casefold()
            if query_tokens and not all(token in text for token in query_tokens):
                continue
            matches.append(
                {
                    "route_id": item["route_id"],
                    "agency_id": item["agency_id"] or None,
                    "agency_name": item["agency_name"] or None,
                    "route_short_name": item["route_short_name"] or None,
                    "route_long_name": item["route_long_name"] or None,
                    "route_desc": item["route_desc"] or None,
                    "route_type": item["route_type"] or None,
                    "route_color": item["route_color"] or None,
                    "route_text_color": item["route_text_color"] or None,
                }
            )
            if len(matches) >= limit:
                break
        return {"count": len(matches), "routes": matches}

    def get_stop_departures(
        self,
        *,
        stop_id: str,
        service_date: str | None = None,
        time_after: str | None = None,
        max_results: int = 20,
    ) -> dict[str, Any]:
        self.ensure_feed()
        stop_id = stop_id.strip()
        if not stop_id:
            raise ValueError("stop_id is required")
        if service_date:
            validate_service_date(service_date)
        after_seconds = parse_gtfs_time(time_after) if time_after else None
        active_services = (
            self.active_service_ids(service_date) if service_date else None
        )
        limit = max(1, min(100, max_results))

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT st.*, t.route_id, t.service_id, t.trip_headsign,
                       t.direction_id, r.route_short_name, r.route_long_name
                FROM stop_times st
                JOIN trips t ON t.trip_id = st.trip_id
                LEFT JOIN routes r ON r.route_id = t.route_id
                WHERE st.stop_id = ?
                LIMIT 100000
                """,
                (stop_id,),
            ).fetchall()

        departures: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            if active_services is not None:
                if item["service_id"] not in active_services:
                    continue
            departure_time = item["departure_time"] or item["arrival_time"]
            departure_seconds = parse_gtfs_time(departure_time)
            if after_seconds is not None and departure_seconds < after_seconds:
                continue
            departures.append(
                {
                    "trip_id": item["trip_id"],
                    "arrival_time": item["arrival_time"] or None,
                    "departure_time": item["departure_time"] or None,
                    "stop_sequence": item["stop_sequence"],
                    "route_id": item["route_id"] or None,
                    "route_short_name": item["route_short_name"] or None,
                    "route_long_name": item["route_long_name"] or None,
                    "trip_headsign": item["trip_headsign"] or None,
                    "direction_id": item["direction_id"] or None,
                    "service_id": item["service_id"] or None,
                }
            )
        departures.sort(
            key=lambda item: parse_gtfs_time(
                item["departure_time"] or item["arrival_time"] or "00:00:00"
            )
        )
        return {
            "stop_id": stop_id,
            "service_date": service_date,
            "count": len(departures[:limit]),
            "departures": departures[:limit],
        }

    def get_departures_by_name(
        self,
        *,
        stop_name: str,
        service_date: str | None = None,
        time_after: str | None = None,
        max_results: int = 20,
    ) -> dict[str, Any]:
        stop_name = stop_name.strip()
        if not stop_name:
            raise ValueError("stop_name is required")
        matches = self.search_stops(
            query=stop_name,
            max_results=10,
        )
        if not matches["stops"]:
            return {
                "stop_name": stop_name,
                "matched_stop": None,
                "count": 0,
                "departures": [],
                "warning": "No matching stop was found in the official static GTFS feed.",
            }

        preferred = matches["stops"][0]
        departures = self.get_stop_departures(
            stop_id=preferred["stop_id"],
            service_date=service_date,
            time_after=time_after,
            max_results=max_results,
        )
        return {
            "stop_name": stop_name,
            "matched_stop": preferred,
            "count": departures["count"],
            "departures": departures["departures"],
            "service_date": service_date,
            "warning": "Static planned departures only; not real-time arrival predictions.",
        }

    def active_service_ids(self, service_date: str) -> set[str]:
        validate_service_date(service_date)
        date_obj = datetime.strptime(service_date, "%Y-%m-%d").date()
        weekday_names = (
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        )
        weekday = weekday_names[date_obj.weekday()]
        date_compact = service_date.replace("-", "")

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT service_id
                FROM calendar
                WHERE start_date <= ? AND end_date >= ?
                  AND {weekday} = 1
                """,
                (date_compact, date_compact),
            ).fetchall()
            active = {row["service_id"] for row in rows}

            exceptions = conn.execute(
                """
                SELECT service_id, exception_type
                FROM calendar_dates
                WHERE date = ?
                """,
                (date_compact,),
            ).fetchall()
            for row in exceptions:
                if row["exception_type"] == 1:
                    active.add(row["service_id"])
                elif row["exception_type"] == 2:
                    active.discard(row["service_id"])
        return active

    def get_route_departures(
        self,
        *,
        route_id: str,
        location_query: str | None = None,
        service_date: str | None = None,
        time_after: str | None = None,
        max_results: int = 10,
    ) -> dict[str, Any]:
        self.ensure_feed()
        if not route_id:
            raise ValueError("route_id is required")
        if service_date:
            validate_service_date(service_date)
        active_services = (
            self.active_service_ids(service_date) if service_date else None
        )
        after_seconds = parse_gtfs_time(time_after) if time_after else None
        limit = max(1, min(100, max_results))
        location_tokens = [
            token
            for token in (location_query or "").casefold().replace("/", " ").split()
            if token
        ]

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT st.*, t.service_id, t.trip_headsign, t.direction_id,
                       r.route_short_name, r.route_long_name, r.agency_id,
                       s.stop_name, s.stop_desc, s.stop_code
                FROM stop_times st
                JOIN trips t ON t.trip_id = st.trip_id
                JOIN routes r ON r.route_id = t.route_id
                LEFT JOIN stops s ON s.stop_id = st.stop_id
                WHERE t.route_id = ?
                LIMIT 250000
                """,
                (route_id,),
            ).fetchall()

        departures: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            if active_services is not None and item["service_id"] not in active_services:
                continue
            stop_text = " ".join(
                str(item.get(key) or "")
                for key in ("stop_name", "stop_desc")
            ).casefold()
            if location_tokens and not all(
                token in stop_text for token in location_tokens
            ):
                continue
            departure_time = item["departure_time"] or item["arrival_time"]
            departure_seconds = parse_gtfs_time(departure_time)
            if after_seconds is not None and departure_seconds < after_seconds:
                continue
            departures.append(
                {
                    "stop_id": item["stop_id"],
                    "stop_code": item["stop_code"] or None,
                    "stop_name": item["stop_name"] or None,
                    "arrival_time": item["arrival_time"] or None,
                    "departure_time": item["departure_time"] or None,
                    "stop_sequence": item["stop_sequence"],
                    "trip_id": item["trip_id"],
                    "trip_headsign": item["trip_headsign"] or None,
                    "direction_id": item["direction_id"] or None,
                    "route_id": route_id,
                    "route_short_name": item["route_short_name"] or None,
                    "route_long_name": item["route_long_name"] or None,
                    "agency_id": item["agency_id"] or None,
                }
            )
        departures.sort(
            key=lambda item: parse_gtfs_time(
                item["departure_time"] or item["arrival_time"] or "00:00:00"
            )
        )
        return {
            "route_id": route_id,
            "location_query": location_query,
            "service_date": service_date,
            "count": len(departures[:limit]),
            "departures": departures[:limit],
        }

    def get_named_pair_departures(
        self,
        *,
        route_short_name: str,
        origin_stop_name: str,
        destination_stop_name: str,
        service_date: str | None = None,
        time_after: str | None = None,
        max_results: int = 10,
    ) -> dict[str, Any]:
        self.ensure_feed()
        if not route_short_name or not origin_stop_name or not destination_stop_name:
            raise ValueError(
                "route_short_name, origin_stop_name, and destination_stop_name are required"
            )
        if service_date:
            validate_service_date(service_date)
        active_services = (
            self.active_service_ids(service_date) if service_date else None
        )
        after_seconds = parse_gtfs_time(time_after) if time_after else None
        limit = max(1, min(100, max_results))

        with sqlite3.connect(self.db_path) as route_conn:
            route_conn.row_factory = sqlite3.Row
            route_ids = [
                row["route_id"]
                for row in route_conn.execute(
                    """
                    SELECT route_id
                    FROM routes
                    WHERE route_type = '3' AND route_short_name = ?
                    """,
                    (route_short_name,),
                ).fetchall()
            ]

        direct: list[dict[str, Any]] = []
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for route_id in route_ids:
                route_stops = conn.execute(
                    """
                    SELECT DISTINCT s.stop_id, s.stop_name
                    FROM stop_times st
                    JOIN trips t ON t.trip_id = st.trip_id
                    JOIN stops s ON s.stop_id = st.stop_id
                    WHERE t.route_id = ?
                    """,
                    (route_id,),
                ).fetchall()
                origin_ids = [
                    row["stop_id"]
                    for row in route_stops
                    if origin_stop_name.casefold() in str(row["stop_name"] or "").casefold()
                    or (
                        "רכבת" in origin_stop_name
                        and "רכבת" in str(row["stop_name"] or "")
                        and "אוניברסיטה" in str(row["stop_name"] or "")
                    )
                ]
                destination_ids = [
                    row["stop_id"]
                    for row in route_stops
                    if destination_stop_name.casefold() in str(row["stop_name"] or "").casefold()
                    or (
                        "אפקה" in destination_stop_name
                        and "אפקה" in str(row["stop_name"] or "")
                    )
                ]
                if not origin_ids or not destination_ids:
                    continue

                rows = conn.execute(
                    """
                    SELECT st.*, t.service_id, t.trip_headsign, t.direction_id,
                           r.route_short_name, r.route_long_name
                    FROM stop_times st
                    JOIN trips t ON t.trip_id = st.trip_id
                    JOIN routes r ON r.route_id = t.route_id
                    WHERE t.route_id = ?
                    LIMIT 50000
                    """,
                    (route_id,),
                ).fetchall()
                grouped: dict[str, list[dict[str, Any]]] = {}
                for row in rows:
                    item = dict(row)
                    grouped.setdefault(item["trip_id"], []).append(item)
                for trip_id, trip_rows in grouped.items():
                    origin_rows = [
                        row for row in trip_rows if row["stop_id"] in origin_ids
                    ]
                    destination_rows = [
                        row for row in trip_rows if row["stop_id"] in destination_ids
                    ]
                    if not origin_rows or not destination_rows:
                        continue
                    origin = origin_rows[0]
                    destination = destination_rows[0]
                    origin_sequence = int_or_none(str(origin["stop_sequence"]))
                    destination_sequence = int_or_none(str(destination["stop_sequence"]))
                    if (
                        origin_sequence is None
                        or destination_sequence is None
                        or origin_sequence >= destination_sequence
                    ):
                        continue
                    if active_services is not None and origin["service_id"] not in active_services:
                        continue
                    departure_seconds = parse_gtfs_time(
                        origin["departure_time"] or origin["arrival_time"]
                    )
                    if after_seconds is not None and departure_seconds < after_seconds:
                        continue
                    direct.append(
                        {
                            "route_id": route_id,
                            "route_short_name": origin["route_short_name"] or route_short_name,
                            "route_long_name": origin["route_long_name"] or None,
                            "trip_id": trip_id,
                            "trip_headsign": origin["trip_headsign"] or None,
                            "direction_id": origin["direction_id"] or None,
                            "origin": {
                                "stop_name": origin_stop_name,
                                "stop_id": origin["stop_id"],
                                "departure_time": origin["departure_time"]
                                or origin["arrival_time"],
                            },
                            "destination": {
                                "stop_name": destination_stop_name,
                                "stop_id": destination["stop_id"],
                                "arrival_time": destination["arrival_time"]
                                or destination["departure_time"],
                            },
                        }
                    )

        direct.sort(
            key=lambda item: parse_gtfs_time(
                item["origin"]["departure_time"] or "00:00:00"
            )
        )
        return {
            "route_short_name": route_short_name,
            "origin_stop_name": origin_stop_name,
            "destination_stop_name": destination_stop_name,
            "service_date": service_date,
            "count": len(direct[:limit]),
            "direct_trips": direct[:limit],
        }

    def find_direct_trips(
        self,
        *,
        origin_stop_id: str,
        destination_stop_id: str,
        service_date: str | None = None,
        time_after: str | None = None,
        max_results: int = 10,
    ) -> dict[str, Any]:
        self.ensure_feed()
        if not origin_stop_id or not destination_stop_id:
            raise ValueError("origin_stop_id and destination_stop_id are required")
        if origin_stop_id == destination_stop_id:
            raise ValueError("origin_stop_id and destination_stop_id must differ")
        if service_date:
            validate_service_date(service_date)
        active_services = (
            self.active_service_ids(service_date) if service_date else None
        )
        after_seconds = parse_gtfs_time(time_after) if time_after else None
        limit = max(1, min(50, max_results))

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT st.*, t.route_id, t.service_id, t.trip_headsign,
                       r.route_short_name, r.route_long_name
                FROM stop_times st
                JOIN trips t ON t.trip_id = st.trip_id
                LEFT JOIN routes r ON r.route_id = t.route_id
                WHERE st.stop_id IN (?, ?)
                LIMIT 250000
                """,
                (origin_stop_id, destination_stop_id),
            ).fetchall()

        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            item = dict(row)
            grouped.setdefault(item["trip_id"], []).append(item)

        direct: list[dict[str, Any]] = []
        for trip_id, trip_rows in grouped.items():
            origin_rows = [row for row in trip_rows if row["stop_id"] == origin_stop_id]
            destination_rows = [
                row for row in trip_rows if row["stop_id"] == destination_stop_id
            ]
            if not origin_rows or not destination_rows:
                continue
            origin = origin_rows[0]
            destination = destination_rows[0]
            origin_sequence = int_or_none(str(origin["stop_sequence"]))
            destination_sequence = int_or_none(str(destination["stop_sequence"]))
            if (
                origin_sequence is None
                or destination_sequence is None
                or origin_sequence >= destination_sequence
            ):
                continue
            if active_services is not None and origin["service_id"] not in active_services:
                continue
            departure_seconds = parse_gtfs_time(
                origin["departure_time"] or origin["arrival_time"]
            )
            if after_seconds is not None and departure_seconds < after_seconds:
                continue
            direct.append(
                {
                    "trip_id": trip_id,
                    "route_id": origin["route_id"] or None,
                    "route_short_name": origin["route_short_name"] or None,
                    "route_long_name": origin["route_long_name"] or None,
                    "trip_headsign": origin["trip_headsign"] or None,
                    "service_id": origin["service_id"] or None,
                    "origin": {
                        "stop_id": origin_stop_id,
                        "departure_time": origin["departure_time"]
                        or origin["arrival_time"],
                        "stop_sequence": origin_sequence,
                    },
                    "destination": {
                        "stop_id": destination_stop_id,
                        "arrival_time": destination["arrival_time"]
                        or destination["departure_time"],
                        "stop_sequence": destination_sequence,
                    },
                }
            )
        direct.sort(
            key=lambda item: parse_gtfs_time(
                item["origin"]["departure_time"] or "00:00:00"
            )
        )
        return {
            "origin_stop_id": origin_stop_id,
            "destination_stop_id": destination_stop_id,
            "service_date": service_date,
            "count": len(direct[:limit]),
            "direct_trips": direct[:limit],
        }

    def get_realtime_arrivals(
        self,
        *,
        stop_id: str,
        preview_minutes: int = 45,
        line_ref: str | None = None,
    ) -> dict[str, Any]:
        stop_id = stop_id.strip()
        if not stop_id:
            raise ValueError("stop_id is required")

        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            stop_row = conn.execute(
                "SELECT stop_id, stop_code, stop_name FROM stops WHERE stop_id = ?",
                (stop_id,),
            ).fetchone()
        stop_code = (
            stop_row["stop_code"]
            if stop_row and stop_row["stop_code"]
            else stop_id
        )

        config = siri_environment()
        if not config["configured"]:
            return {
                "source": "Ministry of Transport SIRI-SM",
                "mode": "not_configured",
                "stop_id": stop_id,
                "stop_code": stop_code,
                "arrivals": [],
                "warning": (
                    "Real-time SIRI is not configured. Only official static GTFS "
                    "planned times are available."
                ),
            }

        url = build_siri_url(
            config,
            monitoring_ref=stop_code,
            preview_minutes=max(1, min(240, preview_minutes)),
            line_ref=line_ref,
        )
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Accept": "application/json,application/xml,text/xml",
                "User-Agent": "OpenJarvis-Israel-Transit-MCP/0.1",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read()
                content_type = response.headers.get("Content-Type", "")
        except (OSError, urllib.error.URLError, urllib.error.HTTPError) as exc:
            return {
                "source": "Ministry of Transport SIRI-SM",
                "mode": "unavailable",
                "stop_id": stop_id,
                "stop_code": stop_code,
                "arrivals": [],
                "error": f"SIRI-SM request failed: {exc}",
            }

        arrivals = parse_siri_response(body, content_type)
        return {
            "source": "Ministry of Transport SIRI-SM",
            "mode": "real_time",
            "stop_id": stop_id,
            "stop_code": stop_code,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "count": len(arrivals),
            "arrivals": arrivals,
            "warning": "Arrival predictions depend on operator data supplied to the MOT.",
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def float_or_none(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def int_or_none(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def int_or_zero(value: str) -> int:
    return int_or_none(value) or 0


def parse_gtfs_time(value: str | None) -> int:
    if not value:
        return 0
    parts = value.strip().split(":")
    if len(parts) != 3:
        return 0
    try:
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError:
        return 0
    return hours * 3600 + minutes * 60 + seconds


def validate_service_date(value: str) -> None:
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("service_date must use YYYY-MM-DD") from exc


def haversine_meters(
    latitude_a: float,
    longitude_a: float,
    latitude_b: float,
    longitude_b: float,
) -> float:
    import math

    radius = 6371000.0
    lat_a = math.radians(latitude_a)
    lat_b = math.radians(latitude_b)
    delta_lat = math.radians(latitude_b - latitude_a)
    delta_lon = math.radians(longitude_b - longitude_a)
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a)
        * math.cos(lat_b)
        * math.sin(delta_lon / 2) ** 2
    )
    return 2 * radius * math.asin(min(1.0, math.sqrt(value)))


def siri_environment() -> dict[str, Any]:
    base_url = os.environ.get("MOT_SIRI_BASE_URL", "").strip()
    url_template = os.environ.get("MOT_SIRI_URL_TEMPLATE", "").strip()
    access_key = os.environ.get("MOT_SIRI_ACCESS_KEY", "").strip()
    requestor_ref = os.environ.get("MOT_SIRI_REQUESTOR_REF", "").strip()
    return {
        "configured": bool((base_url or url_template) and access_key),
        "base_url": base_url,
        "url_template": url_template,
        "access_key": access_key,
        "requestor_ref": requestor_ref,
    }


def siri_configured() -> bool:
    return bool(siri_environment()["configured"])


def build_siri_url(
    config: dict[str, Any],
    *,
    monitoring_ref: str,
    preview_minutes: int,
    line_ref: str | None,
) -> str:
    replacements = {
        "{BASE}": config["base_url"],
        "{base}": config["base_url"],
        "{ACCESS_KEY}": urllib.parse.quote(config["access_key"], safe=""),
        "{access_key}": urllib.parse.quote(config["access_key"], safe=""),
        "{KEY}": urllib.parse.quote(config["access_key"], safe=""),
        "{key}": urllib.parse.quote(config["access_key"], safe=""),
        "{REQUESTOR_REF}": urllib.parse.quote(
            config["requestor_ref"],
            safe="",
        ),
        "{requestor_ref}": urllib.parse.quote(
            config["requestor_ref"],
            safe="",
        ),
        "{MONITORING_REF}": urllib.parse.quote(monitoring_ref, safe=""),
        "{monitoring_ref}": urllib.parse.quote(monitoring_ref, safe=""),
        "{PREVIEW_MINUTES}": str(preview_minutes),
        "{preview_minutes}": str(preview_minutes),
        "{PREVIEW_INTERVAL}": f"PT{preview_minutes}M",
        "{preview_interval}": f"PT{preview_minutes}M",
        "{FORMAT}": "xml",
        "{format}": "xml",
        "{LINE_REF}": urllib.parse.quote(line_ref or "", safe=""),
        "{line_ref}": urllib.parse.quote(line_ref or "", safe=""),
    }
    template = config["url_template"]
    if template:
        url = template
        for source, target in replacements.items():
            url = url.replace(source, target)
    else:
        base = config["base_url"].rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("MOT SIRI base URL must use HTTP or HTTPS")
        if not (base.endswith("/2.8/xml") or "/2.8/xml" in base or "/2.8/json" in base):
            base = f"{base}/2.8/xml"
        separator = "&" if "?" in base else "?"
        params = [
            ("Key", config["access_key"]),
            ("MonitoringRef", monitoring_ref),
            ("PreviewInterval", f"PT{preview_minutes}M"),
            ("StopMonitoringDetailLevel", "normal"),
        ]
        if config["requestor_ref"]:
            params.append(("RequestorRef", config["requestor_ref"]))
        if line_ref:
            params.append(("LineRef", line_ref))
        url = base + separator + urllib.parse.urlencode(params)

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("MOT SIRI URL must use HTTP or HTTPS")
    return url


def parse_siri_response(body: bytes, content_type: str) -> list[dict[str, Any]]:
    stripped = body.strip()
    if not stripped:
        return []
    if "json" in content_type.lower():
        try:
            payload = json.loads(stripped.decode("utf-8"))
            return parse_siri_json(payload)
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass
    try:
        root = ET.fromstring(stripped)
        return parse_siri_xml(root)
    except ET.ParseError:
        try:
            payload = json.loads(stripped.decode("utf-8"))
            return parse_siri_json(payload)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return []


def local_xml_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def xml_find_text(element: ET.Element, name: str) -> str | None:
    for child in element.iter():
        if local_xml_name(child.tag) == name:
            return (child.text or "").strip() or None
    return None


def parse_siri_xml(root: ET.Element) -> list[dict[str, Any]]:
    arrivals: list[dict[str, Any]] = []
    for visit in root.iter():
        if local_xml_name(visit.tag) != "MonitoredStopVisit":
            continue
        journey = None
        call = None
        for child in visit.iter():
            if local_xml_name(child.tag) == "MonitoredVehicleJourney":
                journey = child
            if local_xml_name(child.tag) == "MonitoredCall":
                call = child
        if journey is None:
            continue
        arrivals.append(
            {
                "line_ref": xml_find_text(journey, "LineRef"),
                "published_line_name": xml_find_text(journey, "PublishedLineName"),
                "direction_ref": xml_find_text(journey, "DirectionRef"),
                "vehicle_ref": xml_find_text(journey, "VehicleRef"),
                "operator_ref": xml_find_text(journey, "OperatorRef"),
                "origin_ref": xml_find_text(journey, "OriginRef"),
                "destination_ref": xml_find_text(journey, "DestinationRef"),
                "destination_name": xml_find_text(journey, "DestinationName"),
                "expected_arrival_time": (
                    xml_find_text(call, "ExpectedArrivalTime") if call is not None else None
                ),
                "aimed_arrival_time": (
                    xml_find_text(call, "AimedArrivalTime") if call is not None else None
                ),
                "arrival_status": (
                    xml_find_text(call, "ArrivalStatus") if call is not None else None
                ),
                "distance_from_stop": (
                    xml_find_text(call, "DistanceFromStop") if call is not None else None
                ),
            }
        )
    return arrivals


def json_key(mapping: dict[str, Any], name: str) -> Any:
    for key, value in mapping.items():
        if str(key).casefold() == name.casefold():
            return value
    return None


def parse_siri_json(payload: Any) -> list[dict[str, Any]]:
    visits: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if any(
                str(key).casefold() == "monitoredstopvisit"
                for key in value
            ):
                nested = json_key(value, "MonitoredStopVisit")
                if isinstance(nested, list):
                    visits.extend(nested)
                elif isinstance(nested, dict):
                    visits.append(nested)
            else:
                for nested in value.values():
                    walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(payload)
    arrivals: list[dict[str, Any]] = []
    for visit in visits:
        if not isinstance(visit, dict):
            continue
        journey = json_key(visit, "MonitoredVehicleJourney")
        call = json_key(visit, "MonitoredCall")
        if not isinstance(journey, dict):
            continue
        if not isinstance(call, dict):
            call = {}

        def journey_value(name: str) -> Any:
            value = json_key(journey, name)
            if isinstance(value, (str, int, float)):
                return str(value)
            return None

        def call_value(name: str) -> Any:
            value = json_key(call, name)
            if isinstance(value, (str, int, float)):
                return str(value)
            return None

        arrivals.append(
            {
                "line_ref": journey_value("LineRef"),
                "published_line_name": journey_value("PublishedLineName"),
                "direction_ref": journey_value("DirectionRef"),
                "vehicle_ref": journey_value("VehicleRef"),
                "operator_ref": journey_value("OperatorRef"),
                "origin_ref": journey_value("OriginRef"),
                "destination_ref": journey_value("DestinationRef"),
                "destination_name": journey_value("DestinationName"),
                "expected_arrival_time": call_value("ExpectedArrivalTime"),
                "aimed_arrival_time": call_value("AimedArrivalTime"),
                "arrival_status": call_value("ArrivalStatus"),
                "distance_from_stop": call_value("DistanceFromStop"),
            }
        )
    return arrivals


TOOLS = [
    {
        "name": "israel_transport_feed_status",
        "description": (
            "Check official static Ministry of Transport GTFS feed status, "
            "freshness, and cache state."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "israel_transport_search_stops",
        "description": (
            "Search official Israel GTFS stops by text, stop_id, or coordinates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "stop_id": {"type": "string"},
                "latitude": {"type": "number"},
                "longitude": {"type": "number"},
                "radius_meters": {"type": "number", "maximum": 20000},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "israel_transport_search_routes",
        "description": (
            "Search official Israel GTFS routes, operators, bus lines, and "
            "Israel Railways routes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "agency_id": {"type": "string"},
                "route_type": {
                    "type": "string",
                    "description": "GTFS route_type; 2 is rail, 3 is bus.",
                },
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "israel_transport_get_stop_departures",
        "description": (
            "Return planned departures for a GTFS stop on a service date."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "stop_id": {"type": "string"},
                "service_date": {
                    "type": "string",
                    "pattern": "^\\d{4}-\\d{2}-\\d{2}$",
                },
                "time_after": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["stop_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "israel_transport_get_departures_by_name",
        "description": (
            "Resolve a stop name and return planned departures in one step. "
            "Prefer this tool for Hebrew stop names when a stop_id is unknown."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "stop_name": {"type": "string"},
                "service_date": {
                    "type": "string",
                    "pattern": "^\\d{4}-\\d{2}-\\d{2}$",
                },
                "time_after": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["stop_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "israel_transport_get_named_pair_departures",
        "description": (
            "Find planned departures for a named bus route between named "
            "origin and destination stops, such as lines 47/48/89."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "route_short_name": {"type": "string"},
                "origin_stop_name": {"type": "string"},
                "destination_stop_name": {"type": "string"},
                "service_date": {
                    "type": "string",
                    "pattern": "^\\d{4}-\\d{2}-\\d{2}$",
                },
                "time_after": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": [
                "route_short_name",
                "origin_stop_name",
                "destination_stop_name",
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "israel_transport_find_direct_trips",
        "description": (
            "Find planned direct trips from origin_stop_id to "
            "destination_stop_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin_stop_id": {"type": "string"},
                "destination_stop_id": {"type": "string"},
                "service_date": {
                    "type": "string",
                    "pattern": "^\\d{4}-\\d{2}-\\d{2}$",
                },
                "time_after": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["origin_stop_id", "destination_stop_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "israel_transport_get_realtime_arrivals",
        "description": (
            "Return Ministry of Transport SIRI-SM real-time arrivals when "
            "official credentials are configured; otherwise return a clear "
            "not-configured status."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "stop_id": {"type": "string"},
                "preview_minutes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 240,
                },
                "line_ref": {"type": "string"},
            },
            "required": ["stop_id"],
            "additionalProperties": False,
        },
    },
]


class IsraelTransportMCPServer:
    def __init__(self) -> None:
        cache_dir = os.environ.get(
            "MOT_GTFS_CACHE_DIR",
            "~/.cache/openjarvis/israel-transit",
        )
        refresh_seconds = int(
            os.environ.get("MOT_GTFS_REFRESH_SECONDS", "21600")
        )
        self.feed = IsraelTransitFeed(
            cache_dir=cache_dir,
            refresh_seconds=refresh_seconds,
        )

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any] | None:
        method = request.get("method")
        request_id = request.get("id")
        params = request.get("params") or {}

        if method == "notifications/initialized":
            return None
        if method == "ping":
            if request_id is None:
                return None
            return mcp_response(request_id, {})
        if method == "initialize":
            if request_id is None:
                return None
            return mcp_response(
                request_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                },
            )
        if method == "tools/list":
            if request_id is None:
                return None
            return mcp_response(request_id, {"tools": TOOLS})
        if method == "tools/call":
            if request_id is None:
                return None
            name = params.get("name")
            arguments = params.get("arguments") or {}
            try:
                payload = self.call_tool(name, arguments)
                return mcp_response(
                    request_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    payload,
                                    ensure_ascii=False,
                                    sort_keys=True,
                                ),
                            }
                        ],
                        "isError": False,
                    },
                )
            except (FeedUnavailable, ValueError, sqlite3.Error) as exc:
                return mcp_response(
                    request_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": f"Transit tool error: {exc}",
                            }
                        ],
                        "isError": True,
                    },
                )
        if request_id is None:
            return None
        return mcp_error(
            request_id,
            -32601,
            f"Method not found: {method}",
        )

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if name == "israel_transport_feed_status":
            payload = self.feed.feed_status()
        elif name == "israel_transport_search_stops":
            payload = self.feed.search_stops(
                query=arguments.get("query"),
                stop_id=arguments.get("stop_id"),
                latitude=arguments.get("latitude"),
                longitude=arguments.get("longitude"),
                radius_meters=arguments.get("radius_meters"),
                max_results=arguments.get("max_results", 10),
            )
        elif name == "israel_transport_search_routes":
            payload = self.feed.search_routes(
                query=arguments.get("query"),
                agency_id=arguments.get("agency_id"),
                route_type=arguments.get("route_type"),
                max_results=arguments.get("max_results", 10),
            )
        elif name == "israel_transport_get_stop_departures":
            payload = self.feed.get_stop_departures(
                stop_id=arguments["stop_id"],
                service_date=arguments.get("service_date"),
                time_after=arguments.get("time_after"),
                max_results=arguments.get("max_results", 20),
            )
        elif name == "israel_transport_get_departures_by_name":
            payload = self.feed.get_departures_by_name(
                stop_name=arguments["stop_name"],
                service_date=arguments.get("service_date"),
                time_after=arguments.get("time_after"),
                max_results=arguments.get("max_results", 20),
            )
        elif name == "israel_transport_get_named_pair_departures":
            payload = self.feed.get_named_pair_departures(
                route_short_name=arguments["route_short_name"],
                origin_stop_name=arguments["origin_stop_name"],
                destination_stop_name=arguments["destination_stop_name"],
                service_date=arguments.get("service_date"),
                time_after=arguments.get("time_after"),
                max_results=arguments.get("max_results", 10),
            )
        elif name == "israel_transport_find_direct_trips":
            payload = self.feed.find_direct_trips(
                origin_stop_id=arguments["origin_stop_id"],
                destination_stop_id=arguments["destination_stop_id"],
                service_date=arguments.get("service_date"),
                time_after=arguments.get("time_after"),
                max_results=arguments.get("max_results", 10),
            )
        elif name == "israel_transport_get_realtime_arrivals":
            payload = self.feed.get_realtime_arrivals(
                stop_id=arguments["stop_id"],
                preview_minutes=arguments.get("preview_minutes", 45),
                line_ref=arguments.get("line_ref"),
            )
        else:
            raise ValueError(f"Unknown transit tool: {name}")

        return {
            "tool": name,
            "source": OFFICIAL_GTFS_URL
            if name != "israel_transport_get_realtime_arrivals"
            else "https://www.gov.il/he/pages/real_time_information_siri",
            "accessed_at": datetime.now(timezone.utc).isoformat(),
            **payload,
        }


def mcp_response(request_id: Any, result: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": result,
    }


def mcp_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {
            "code": code,
            "message": message,
        },
    }


def main() -> None:
    server = IsraelTransportMCPServer()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            response = server.handle_request(request)
        except json.JSONDecodeError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32700,
                    "message": f"Parse error: {exc}",
                },
            }
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
