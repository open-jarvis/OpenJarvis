from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from openjarvis.mcp.israel_transport import (
    OFFICIAL_GTFS_URL,
    IsraelTransitFeed,
    IsraelTransportMCPServer,
    parse_gtfs_time,
    parse_siri_xml,
)
from openjarvis.server.routes import _format_gtfs_clock


def write_tiny_feed(path: Path) -> None:
    files = {
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "2,Israel Railways,http://rail.co.il,Asia/Jerusalem\n"
            "6,Dan,https://dan.co.il,Asia/Jerusalem\n"
        ),
        "stops.txt": (
            "stop_id,stop_code,stop_name,stop_desc,stop_lat,stop_lon,"
            "location_type,parent_station\n"
            "100,1000,Tel Aviv HaHagana,Central station,32.0696,34.7832,,\n"
            "200,2000,Tel Aviv Savidor,North station,32.0843,34.7972,,\n"
            "300,3000,Allenby/Jerusalem,Bus stop,32.0648,34.7714,,\n"
        ),
        "routes.txt": (
            "route_id,agency_id,route_short_name,route_long_name,route_desc,"
            "route_type,route_color,route_text_color\n"
            "500,2,IL1,Tel Aviv - Haifa,Intercity rail,2,000000,FFFFFF\n"
            "600,6,600,Tel Aviv bus,Local bus,3,000000,FFFFFF\n"
        ),
        "trips.txt": (
            "route_id,service_id,trip_id,trip_headsign,direction_id,shape_id\n"
            "500,weekday,501,Haifa,0,\n"
            "600,weekday,601,Jaffa,0,\n"
        ),
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,"
            "stop_sequence,pickup_type,drop_off_type\n"
            "501,08:05:00,08:05:00,100,1,0,0\n"
            "501,09:15:00,09:15:00,200,2,0,0\n"
            "601,25:10:00,25:10:00,300,1,0,0\n"
            "601,25:20:00,25:20:00,200,2,0,0\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,"
            "sunday,start_date,end_date\n"
            "weekday,1,1,1,1,1,1,1,20260101,20261231\n"
        ),
        "calendar_dates.txt": (
            "service_id,date,exception_type\n"
            "weekday,20261206,2\n"
        ),
        "feed_info.txt": (
            "feed_publisher_name,feed_publisher_url,feed_lang,"
            "feed_start_date,feed_end_date,feed_version\n"
            "MOT,https://www.gov.il,he,20260101,20261231,test-20261205\n"
        ),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for filename, content in files.items():
            archive.writestr(filename, content)


@pytest.fixture
def tiny_feed(tmp_path: Path) -> IsraelTransitFeed:
    zip_path = tmp_path / "israel-public-transportation.zip"
    write_tiny_feed(zip_path)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    feed = IsraelTransitFeed(
        cache_dir=cache_dir,
        refresh_seconds=21600,
    )
    feed.zip_path = zip_path
    feed._build_database()
    return feed


def test_search_stops_and_routes(tiny_feed: IsraelTransitFeed) -> None:
    stops = tiny_feed.search_stops(query="Hagana", max_results=5)
    assert stops["count"] == 1
    assert stops["stops"][0]["stop_id"] == "100"

    reversed_stops = tiny_feed.search_stops(query="Hagana Tel Aviv", max_results=5)
    assert reversed_stops["count"] == 1
    assert reversed_stops["stops"][0]["stop_id"] == "100"

    rail = tiny_feed.search_routes(query="Railways", route_type="2", max_results=5)
    assert rail["count"] == 1
    assert rail["routes"][0]["route_short_name"] == "IL1"


def test_departures_and_direct_trip(tiny_feed: IsraelTransitFeed) -> None:
    departures = tiny_feed.get_stop_departures(
        stop_id="100",
        service_date="2026-12-05",
        time_after="08:00:00",
        max_results=10,
    )
    assert departures["count"] == 1
    assert departures["departures"][0]["departure_time"] == "08:05:00"

    direct = tiny_feed.find_direct_trips(
        origin_stop_id="100",
        destination_stop_id="200",
        service_date="2026-12-05",
        time_after="08:00:00",
        max_results=5,
    )
    assert direct["count"] == 1
    assert direct["direct_trips"][0]["origin"]["departure_time"] == "08:05:00"


def test_departures_by_name(tiny_feed: IsraelTransitFeed) -> None:
    result = tiny_feed.get_departures_by_name(
        stop_name="Hagana Tel Aviv",
        service_date="2026-12-05",
        time_after="08:00:00",
        max_results=5,
    )
    assert result["matched_stop"]["stop_id"] == "100"
    assert result["count"] == 1


def test_route_departures_by_location(tiny_feed: IsraelTransitFeed) -> None:
    result = tiny_feed.get_route_departures(
        route_id="600",
        location_query="Jerusalem",
        service_date="2026-12-05",
        time_after="25:00:00",
        max_results=5,
    )
    assert result["count"] == 1
    assert result["departures"][0]["stop_id"] == "300"


def test_named_pair_departures(tiny_feed: IsraelTransitFeed) -> None:
    result = tiny_feed.get_named_pair_departures(
        route_short_name="600",
        origin_stop_name="Jerusalem",
        destination_stop_name="Savid",
        service_date="2026-12-05",
        time_after="25:00:00",
        max_results=5,
    )
    assert result["count"] == 1


def test_service_date_exception_and_gtfs_over_midnight(
    tiny_feed: IsraelTransitFeed,
) -> None:
    departures = tiny_feed.get_stop_departures(
        stop_id="100",
        service_date="2026-12-06",
        max_results=10,
    )
    assert departures["count"] == 0
    assert parse_gtfs_time("25:10:00") == 25 * 3600 + 10 * 60


def test_realtime_not_configured(tiny_feed: IsraelTransitFeed, monkeypatch) -> None:
    monkeypatch.delenv("MOT_SIRI_BASE_URL", raising=False)
    monkeypatch.delenv("MOT_SIRI_URL_TEMPLATE", raising=False)
    monkeypatch.delenv("MOT_SIRI_ACCESS_KEY", raising=False)
    monkeypatch.delenv("MOT_SIRI_REQUESTOR_REF", raising=False)
    response = tiny_feed.get_realtime_arrivals(stop_id="100")
    assert response["mode"] == "not_configured"
    assert response["arrivals"] == []


def test_format_gtfs_clock() -> None:
    assert _format_gtfs_clock("23:38:59") == "23:38"
    assert _format_gtfs_clock("24:03:59") == "00:03 (למחרת)"


def test_parse_siri_xml() -> None:
    xml = """\
<Siri xmlns="http://www.siri.org.uk/siri">
  <ServiceDelivery>
    <StopMonitoringDelivery>
      <MonitoredStopVisit>
        <MonitoredVehicleJourney>
          <LineRef>5</LineRef>
          <PublishedLineName>5</PublishedLineName>
          <OperatorRef>6</OperatorRef>
          <VehicleRef>12345</VehicleRef>
          <MonitoredCall>
            <ExpectedArrivalTime>2026-12-05T22:10:00+02:00</ExpectedArrivalTime>
          </MonitoredCall>
        </MonitoredVehicleJourney>
        <MonitoredCall>
          <ExpectedArrivalTime>2026-12-05T22:10:00+02:00</ExpectedArrivalTime>
          <DistanceFromStop>450</DistanceFromStop>
        </MonitoredCall>
      </MonitoredStopVisit>
    </StopMonitoringDelivery>
  </ServiceDelivery>
</Siri>
"""
    import xml.etree.ElementTree as ET

    arrivals = parse_siri_xml(ET.fromstring(xml))
    assert arrivals[0]["line_ref"] == "5"
    assert arrivals[0]["vehicle_ref"] == "12345"
    assert arrivals[0]["expected_arrival_time"] == "2026-12-05T22:10:00+02:00"


def test_mcp_protocol_and_official_source(tmp_path: Path, monkeypatch) -> None:
    zip_path = tmp_path / "israel-public-transportation.zip"
    write_tiny_feed(zip_path)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setenv("MOT_GTFS_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("MOT_GTFS_REFRESH_SECONDS", "21600")

    server = IsraelTransportMCPServer()
    server.feed.zip_path = zip_path
    server.feed._build_database()

    initialized = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {},
        }
    )
    assert initialized["result"]["serverInfo"]["name"] == "israel-transport"

    listed = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        }
    )
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert "israel_transport_search_stops" in names
    assert "israel_transport_get_departures_by_name" in names
    assert "israel_transport_get_realtime_arrivals" in names

    response = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "israel_transport_search_stops",
                "arguments": {"query": "Hagana", "max_results": 5},
            },
        }
    )
    assert response["result"]["isError"] is False
    assert OFFICIAL_GTFS_URL in response["result"]["content"][0]["text"]
