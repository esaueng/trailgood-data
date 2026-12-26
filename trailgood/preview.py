"""python -m trailgood.preview: draw out/hikes.geojson as out/map.png, to check the result by eye."""

import json

import matplotlib
import shapely
from shapely.geometry import shape

from .__main__ import ROOT

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

COLORS = {"checked": "#1b6b43", "sources_agree": "#3f9b66", "unverified": "#c98a1b", "needs_review": "#d9552b"}


def main() -> None:
    data = json.loads((ROOT / "out" / "hikes.geojson").read_text())
    counties = json.loads((ROOT / ".cache" / "osm.json").read_text())["counties"]
    figure, axis = plt.subplots(figsize=(10, 10.5))
    for name, outline in counties.items():
        area = shapely.from_wkt(outline)
        for part in shapely.get_parts(area):
            axis.fill(*part.exterior.xy, facecolor="#f3f5f1", edgecolor="#b9c2ba", lw=1)
        axis.text(area.centroid.x, area.centroid.y, name, color="#8b968d", ha="center", fontsize=11)
    for feature in data["features"]:
        p = feature["properties"]
        closed = p["access"]["status"] == "closed"
        for line in shapely.get_parts(shape(feature["geometry"])):
            axis.plot(*line.xy, color="#222" if closed else COLORS[p["confidence"]], lw=2.4)
    for label, color in [*COLORS.items(), ("closed", "#222")]:
        axis.plot([], [], color=color, lw=3, label=label.replace("_", " ").capitalize())
    axis.plot(-83.4327, 45.0617, "o", color="#111", ms=5)
    axis.text(-83.42, 45.05, "Alpena", fontsize=10, weight="bold")
    axis.set_aspect(1 / 0.707)
    axis.axis("off")
    axis.legend(loc="lower left", frameon=False)
    axis.set_title("© OpenStreetMap contributors, Michigan DNR, USDA Forest Service", fontsize=8, color="#777", y=-0.02)
    figure.savefig(ROOT / "out" / "map.png", dpi=110, bbox_inches="tight", facecolor="white")


if __name__ == "__main__":
    main()
