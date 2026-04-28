# geo-scripts

Scripts for working with geographic data in Norway.

## geo_distance.py

Calculate road distance between two geographic coordinates in Norway.

### Usage

```bash
uv run python geo_distance.py
```

### Input

The script will prompt the user for the start and end coordinates.

The coordinates can be entered in either of the following formats:
- **Latitude/longitude (decimal degrees, WGS84 / ETRS89)**
  - Example: `59.9139, 10.7522`
- **EUREF89 UTM-33 (EPSG:25833) easting/northing in metres**
  - Example: `262765, 6648000`