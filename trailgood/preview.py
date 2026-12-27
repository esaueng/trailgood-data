"""python -m trailgood.preview [REGION ...]: draw the built hikes as out/map.png, to check the result by eye."""

import json
import math
import sys

import matplotlib
import shapely
from shapely.geometry import shape

from .steps import CACHE, OUT, REGIONS, region

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

COLORS = {"checked": "#1b6b43", "sources_agree": "#3f9b66", "unverified": "#c98a1b", "needs_review": "#d9552b"}


def main() -> None:
    names = sys.argv[1:] or REGIONS
    figure, axis = plt.subplots(figsize=(10, 10.5) if len(names) == 1 else (16, 16))
    width = 2.4 if len(names) == 1 else 0.9
    shown = []
    for name in names:
        box = shapely.box(*region(name)["bbox"])
        for county, outline in json.loads((CACHE / name / "osm.json").read_text())["counties"].items():
            area = shapely.intersection(shapely.simplify(shapely.from_wkt(outline), 0.001), box)
            shown.append(area)
            for part in shapely.get_parts(area):
                axis.fill(*part.exterior.xy, facecolor="#f3f5f1", edgecolor="#b9c2ba", lw=1)
            axis.text(area.centroid.x, area.centroid.y, county, color="#8b968d", ha="center", fontsize=11 if width > 1 else 6)
        for feature in json.loads((OUT / name / "hikes.geojson").read_text())["features"]:
            p = feature["properties"]
            closed = p["access"]["status"] == "closed"
            for line in shapely.get_parts(shape(feature["geometry"])):
                axis.plot(*line.xy, color="#222" if closed else COLORS[p["confidence"]], lw=width)
    west, south, east, north = shapely.total_bounds(shown)
    axis.set_xlim(west, east), axis.set_ylim(south, north)
    for label, color in [*COLORS.items(), ("closed", "#222")]:
        axis.plot([], [], color=color, lw=3, label=label.replace("_", " ").capitalize())
    axis.set_aspect(1 / math.cos(math.radians((south + north) / 2)))
    axis.axis("off")
    axis.legend(loc="lower left", frameon=False)
    axis.set_title("© OpenStreetMap contributors, Michigan DNR, USDA Forest Service", fontsize=8, color="#777", y=-0.02)
    figure.savefig(OUT / "map.png", dpi=110, bbox_inches="tight", facecolor="white")


if __name__ == "__main__":
    main()
