import gzip
import json
import os
import re
import sys
from datetime import datetime, timezone
import osmium

REGIONS = [
    ("south_east", "South East England", 50.55, 51.85, -1.95, 1.85),
    ("london", "Greater London", 51.25, 51.72, -0.55, 0.38),
    ("south_west", "South West England", 49.85, 52.10, -6.45, -1.65),
    ("east_england", "East of England", 51.45, 53.05, -0.75, 1.85),
    ("midlands", "Midlands", 51.80, 53.55, -3.25, 0.35),
    ("north_west", "North West England", 52.95, 55.25, -3.70, -1.80),
    ("yorkshire_north_east", "Yorkshire & North East", 53.25, 55.85, -2.60, 0.25),
    ("wales", "Wales", 51.30, 53.50, -5.40, -2.60),
    ("scotland", "Scotland", 54.60, 60.90, -7.80, -0.60),
    ("northern_ireland", "Northern Ireland", 54.00, 55.35, -8.25, -5.35),
]

ALLOWED_HIGHWAYS = {
    "motorway", "trunk", "primary", "secondary", "tertiary",
    "unclassified", "residential", "living_street",
    "motorway_link", "trunk_link", "primary_link",
    "secondary_link", "tertiary_link", "road",
}

NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")


def clean_field(val: str) -> str:
    return val.replace("\t", " ").replace("\n", " ").replace("\r", " ").strip()


def extract_maxspeed_tag(tags) -> str:
    direct = tags.get("maxspeed", "").strip()
    if direct and direct.lower() not in ("none", "signals"):
        return direct
    for key in ("maxspeed:type", "source:maxspeed", "zone:maxspeed"):
        val = tags.get(key, "").strip()
        if val:
            return val
    return direct


def parse_uk_limit_mph(raw_tag: str, highway: str) -> float:
    if not raw_tag:
        return 0.0
    low = raw_tag.strip().lower()
    if "nsl_dual" in low or "gb:motorway" in low or "uk:motorway" in low:
        return 70.0
    if "nsl_single" in low or "gb:rural" in low or "uk:rural" in low:
        return 60.0
    if "gb:urban" in low or "uk:urban" in low:
        return 30.0
    if "national" in low:
        return 70.0 if highway in ("motorway", "trunk", "motorway_link", "trunk_link") else 60.0
    m = NUM_RE.search(low)
    if not m:
        return 0.0
    val = float(m.group(1))
    if "km" in low or "kph" in low:
        return round(val * 0.621371, 1)
    if "mph" in low:
        return val
    # Standard UK numeric tags
    if val in (10, 15, 20, 30, 40, 50, 60, 70):
        return val
    return round(val * 0.621371, 1)


class UkPackHandler(osmium.SimpleHandler):
    def __init__(self, out_dir: str):
        super().__init__()
        self.files = {}
        self.road_counts = {}
        self.cam_counts = {}
        for region_id, *_ in REGIONS:
            path = os.path.join(out_dir, f"{region_id}.tsv.gz")
            self.files[region_id] = gzip.open(path, "wt", encoding="utf-8", compresslevel=6)
            self.road_counts[region_id] = 0
            self.cam_counts[region_id] = 0

    def close(self):
        for f in self.files.values():
            f.close()

    def node(self, n):
        if not n.location.valid():
            return
        h = n.tags.get("highway", "")
        enf = n.tags.get("enforcement", "")
        if h != "speed_camera" and enf not in ("speed_camera", "average_speed"):
            return
        lat = n.location.lat
        lon = n.location.lon
        raw_speed = extract_maxspeed_tag(n.tags)
        limit_mph = int(round(parse_uk_limit_mph(raw_speed, "")))
        line = f"C\t{lat:.5f}\t{lon:.5f}\t{limit_mph}\n"
        for region_id, _, min_lat, max_lat, min_lon, max_lon in REGIONS:
            if min_lat <= lat <= max_lat and min_lon <= lon <= max_lon:
                self.files[region_id].write(line)
                self.cam_counts[region_id] += 1

    def way(self, w):
        highway = w.tags.get("highway", "")
        if highway not in ALLOWED_HIGHWAYS:
            return
        pts = []
        min_lat = 90.0
        max_lat = -90.0
        min_lon = 180.0
        max_lon = -180.0
        for n in w.nodes:
            if n.location.valid():
                lat = n.location.lat
                lon = n.location.lon
                pts.append(f"{lat:.5f},{lon:.5f}")
                if lat < min_lat: min_lat = lat
                if lat > max_lat: max_lat = lat
                if lon < min_lon: min_lon = lon
                if lon > max_lon: max_lon = lon
        if len(pts) < 2:
            return

        name = clean_field(w.tags.get("name", ""))
        ref = clean_field(w.tags.get("ref", ""))
        raw_speed = clean_field(extract_maxspeed_tag(w.tags))
        limit_mph = parse_uk_limit_mph(raw_speed, highway)
        junction = w.tags.get("junction", "").lower()
        is_roundabout = 1 if (
            junction in ("roundabout", "circular")
            or highway == "roundabout"
            or "roundabout" in name.lower()
        ) else 0
        waypoints_str = ";".join(pts)
        line = (
            f"R\t{w.id}\t{name}\t{ref}\t{highway}\t{raw_speed}\t"
            f"{limit_mph:.1f}\t{is_roundabout}\t"
            f"{min_lat:.5f}\t{max_lat:.5f}\t{min_lon:.5f}\t{max_lon:.5f}\t"
            f"{waypoints_str}\n"
        )

        for region_id, _, r_min_lat, r_max_lat, r_min_lon, r_max_lon in REGIONS:
            if max_lat >= r_min_lat and min_lat <= r_max_lat and max_lon >= r_min_lon and min_lon <= r_max_lon:
                self.files[region_id].write(line)
                self.road_counts[region_id] += 1


def main():
    pbf_path = sys.argv[1]
    out_dir = sys.argv[2]
    os.makedirs(out_dir, exist_ok=True)

    handler = UkPackHandler(out_dir)
    handler.apply_file(pbf_path, locations=True, idx="flex_mem")
    handler.close()

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    base_url = f"https://github.com/{repo}/releases/download/latest" if repo else ""
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    manifest_regions = []
    for region_id, title, min_lat, max_lat, min_lon, max_lon in REGIONS:
        filename = f"{region_id}.tsv.gz"
        full_path = os.path.join(out_dir, filename)
        size_bytes = os.path.getsize(full_path)
        manifest_regions.append({
            "id": region_id,
            "name": title,
            "file": filename,
            "url": f"{base_url}/{filename}" if base_url else filename,
            "sizeBytes": size_bytes,
            "roadCount": handler.road_counts[region_id],
            "cameraCount": handler.cam_counts[region_id],
            "bounds": [min_lat, max_lat, min_lon, max_lon],
        })

    manifest = {
        "schemaVersion": 1,
        "generatedAtUtc": now_iso,
        "attribution": "Map data (c) OpenStreetMap contributors (ODbL), extracts by Geofabrik",
        "regions": manifest_regions,
    }
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as mf:
        json.dump(manifest, mf, indent=2)

    print("Build complete:")
    for r in manifest_regions:
        mb = r["sizeBytes"] / (1024 * 1024)
        print(f"  {r['name']}: {r['roadCount']} roads, {r['cameraCount']} cameras ({mb:.2f} MB)")


if __name__ == "__main__":
    main()
