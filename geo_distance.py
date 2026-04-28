"""Calculate road distance between two geographic coordinates in Norway.

Uses the Statens Vegvesen Routing Service v3 (NVDB):
  https://dataut.vegvesen.no/dataset/ruteplandata-bil

The open (no-auth) endpoint is used:
  https://www.vegvesen.no/ws/no/vegvesen/ruteplan/routingservice_v3_0/
      open/routingservice/api/Route/best

Accepted coordinate formats
----------------------------
- Latitude/longitude (decimal degrees, WGS84 / ETRS89)
  Example: 59.9139, 10.7522
- EUREF89 UTM-33 (EPSG:25833) easting/northing in metres
  Example: 262765, 6648000
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

import httpx
from pyproj import Transformer

# ---------------------------------------------------------------------------
# API constants
# ---------------------------------------------------------------------------
ROUTING_URL = (
    "https://www.vegvesen.no/ws/no/vegvesen/ruteplan"
    "/routingservice_v3_0/open/routingservice/api/Route/best"
)

# Transform from UTM-33N (EPSG:25833) → WGS84 (EPSG:4326).
# always_xy=True keeps the argument order as (easting, northing) → (lon, lat).
_UTM33_TO_WGS84 = Transformer.from_crs("EPSG:25833", "EPSG:4326", always_xy=True)

# Rough bounding box for mainland Norway + Svalbard in UTM-33N (metres)
_UTM33_E_MIN, _UTM33_E_MAX = -150_000, 1_100_000
_UTM33_N_MIN, _UTM33_N_MAX = 6_400_000, 8_900_000



@dataclass(frozen=True)
class WGS84Coord:
    """A coordinate in WGS84 geographic coordinates (EPSG:4326)."""

    lon: float  # longitude, decimal degrees
    lat: float  # latitude, decimal degrees

    def as_stops_token(self) -> str:
        """Format expected by the Vegvesen v3 routing API (lon,lat)."""
        return f"{self.lon},{self.lat}"


# ---------------------------------------------------------------------------
# Coordinate parsing & conversion
# ---------------------------------------------------------------------------
def _looks_like_utm33(a: float, b: float) -> bool:
    """Heuristic: UTM-33N eastings are typically −150 000–1 100 000 m
    and northings are 6 400 000–8 900 000 m for Norway (incl. Svalbard)."""
    return (
        _UTM33_E_MIN <= a <= _UTM33_E_MAX
        and _UTM33_N_MIN <= b <= _UTM33_N_MAX
    )


def _looks_like_latlon(a: float, b: float) -> bool:
    """Heuristic: Norwegian lat/lon is roughly 57–82°N, 4–32°E."""
    return 57.0 <= a <= 82.0 and 4.0 <= b <= 32.0


def parse_coordinate(raw: str) -> WGS84Coord:
    """Parse a coordinate string and return a WGS84 coordinate.

    Accepts two whitespace- or comma-separated numbers interpreted as
    either (latitude, longitude) or (easting, northing) depending on
    magnitude.

    Raises
    ------
    ValueError
        If the input cannot be parsed or does not look like a Norwegian
        coordinate in either supported format.
    """
    parts = raw.replace(",", " ").split()
    if len(parts) != 2:
        raise ValueError(
            f"Expected two numbers separated by comma or space, got: {raw!r}"
        )

    try:
        a, b = float(parts[0]), float(parts[1])
    except ValueError:
        raise ValueError(f"Could not convert to numbers: {raw!r}")

    if _looks_like_latlon(a, b):
        return WGS84Coord(lon=b, lat=a)

    if _looks_like_utm33(a, b):
        lon, lat = _UTM33_TO_WGS84.transform(a, b)  # (easting, northing) → (lon, lat)
        return WGS84Coord(lon=lon, lat=lat)

    raise ValueError(
        f"Could not determine coordinate type for ({a}, {b}).\n"
        "Provide lat/lon (e.g. 59.91, 10.75) or UTM-33N easting/northing "
        "(e.g. 262765, 6648000)."
    )


def prompt_coordinate(label: str) -> WGS84Coord:
    """Interactively prompt the user for a coordinate until valid input is given."""
    while True:
        raw = input(
            f"{label}\n"
            "  Enter as  lat, lon  (e.g. 59.9139, 10.7522)\n"
            "  or as     easting, northing  (UTM-33N, e.g. 262765, 6648000)\n"
            "> "
        ).strip()
        if not raw:
            print("  Input cannot be empty. Please try again.\n")
            continue
        try:
            coord = parse_coordinate(raw)
            print(f"  → lat={coord.lat:.6f}, lon={coord.lon:.6f}\n")
            return coord
        except ValueError as exc:
            print(f"  Error: {exc}\n  Please try again.\n")


# ---------------------------------------------------------------------------
# API call
# ---------------------------------------------------------------------------
def fetch_road_distance_km(start: WGS84Coord, end: WGS84Coord) -> float:
    """Query the Vegvesen v3 routing API and return road distance in kilometres.

    Uses the open (no-auth) endpoint with lon/lat input (EPSG:4326).

    Parameters
    ----------
    start, end:
        Coordinates in WGS84 (lon, lat).

    Returns
    -------
    float
        Road distance in kilometres.

    Raises
    ------
    httpx.HTTPStatusError
        On a non-2xx HTTP response.
    httpx.RequestError
        On network-level errors (timeout, connection refused, etc.).
    KeyError | TypeError | ValueError
        If the API response is missing expected fields or the route
        is obstructed / not found.
    """
    stops = f"{start.as_stops_token()};{end.as_stops_token()}"
    params = {
        "stops": stops,
        "inputSRS": "EPSG_4326",  # pass lon/lat directly, no server-side CRS transform
    }

    with httpx.Client(timeout=httpx.Timeout(30.0)) as client:
        response = client.get(ROUTING_URL, params=params)

    # The API returns 404 with a JSON body {"code": 9005, "message": "Ingen rute funnet."}
    # when no road route exists between the two points.
    if response.status_code == 404:
        try:
            body = response.json()
            api_msg = body.get("message", "")
        except Exception:
            api_msg = ""
        raise ValueError(
            "No road route found between the two coordinates. "
            "Make sure both points are on or near a road in Norway."
            + (f" (API: {api_msg})" if api_msg else "")
        )

    response.raise_for_status()

    data = response.json()

    routes = data.get("routes")
    if not routes:
        raise ValueError("No routes found in API response.")

    route = routes[0]
    if route.get("isObstructed"):
        raise ValueError(
            "The routing service could not find a driveable route between "
            "the two points. Check that both coordinates are on or near a road."
        )

    # totalLength is in metres (integer in v3)
    total_meters: int | float = route["statistic"]["totalLength"]
    return total_meters / 1000.0



# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main() -> None:
    print("=" * 60)
    print("  Vegvesen Road Distance Calculator (Norway)")
    print("=" * 60)
    print()

    start = prompt_coordinate("Point 1 (start):")
    end = prompt_coordinate("Point 2 (destination):")

    print("Querying Statens Vegvesen routing service …")
    try:
        distance_km = fetch_road_distance_km(start, end)
    except httpx.HTTPStatusError as exc:
        print(
            f"\nAPI error: HTTP {exc.response.status_code} — {exc.response.text}",
            file=sys.stderr,
        )
        sys.exit(1)
    except httpx.RequestError as exc:
        print(f"\nNetwork error: {exc}", file=sys.stderr)
        sys.exit(1)
    except (KeyError, TypeError, ValueError) as exc:
        print(f"\nRouting error: {exc}", file=sys.stderr)
        sys.exit(1)

    print()
    print(f"  Road distance: {distance_km:.2f} km")
    print()


if __name__ == "__main__":
    main()
