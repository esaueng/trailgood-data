# TrailGood Data

Open, checkable hike data. It starts with Northeast Michigan: Alpena, Alcona, Montmorency and Presque Isle counties.

Official trail data and OpenStreetMap often disagree about where a trail goes, how long it is and what it is called.
This project combines them, compares them, and says plainly how far each hike can be trusted. It also builds one file
with everything an app needs offline.

> Not a substitute for posted signs or official notices. Trails change and close.

## Run it

Needs Python 3.12 and the [`pmtiles`](https://github.com/protomaps/go-pmtiles/releases) command, on your `PATH` or in
`.tools/`.

```sh
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m trailgood all      # download, check claims, build
.venv/bin/python -m pytest
```

The first download is about 400 MB, nearly all of it the Michigan OpenStreetMap extract, which is reused for six days.

| Step | What it does |
|---|---|
| `fetch` | Downloads the sources. Stops if a source sends less than it says it has. |
| `claims` | Checks that every published length we test against is still quoted on its page. |
| `build` | Writes `out/`: the data, `report.md` and the offline pack. Fails if an official trail is not accounted for. |

`fetch --quick` reads only the agencies' trails and closures, in a few seconds.

## Daily check

Twice a day GitHub reads the closures again, runs the tests on the real data, and replaces the files in the
`northeast-michigan` release. The base map, elevation and OpenStreetMap are refreshed once a week.

- An issue labelled `data-change` says what changed. A changed route or closure cancels its review.
- Nothing is published when a test fails, a source sends too little, or the DNR suddenly lists less than half as many
  closures. When that drop is real, run the workflow by hand with `publish_anyway`.
- A closure without a usable place still goes out: the hike is `partly_closed` and `sections_placed` is `false`.
- An official trail that no hike uses is named in the issue. It fails `build` on your computer, but not here.
- An issue labelled `check-failing` stays open while the check does not work, as closures may then be out of date. It cannot open when GitHub starts no
  run at all, so an app should also say how old its data is.

## Confidence

| Label | Meaning |
|---|---|
| `checked` | A person reviewed this exact route and access status. Any change to either cancels the review. |
| `sources_agree` | An agency and OpenStreetMap show at least 90% of the same route, and nothing disagrees. |
| `unverified` | Nothing disagrees, but no second source confirms it. |
| `needs_review` | Something disagrees. `issues` says what. |

`sources_agree` is not proof. OpenStreetMap volunteers sometimes trace agency maps, so the two can share a mistake.

## Fields worth knowing

- `trail_miles`: every mile of trail, counted once. For a network this is **not** the length of a hike.
- `walk_miles`: the full walk for a `loop`, `near_loop` or `lollipop`; one direction only for `one_way`.
- `circuit_miles`: for a `network`, one walk around the outside of its loops, taking links between loops twice.
- `climb_ft`: estimated from elevation data, in the direction the line is drawn.
- `access.status`: `no_closure_listed` means the DNR lists no closure. It does not promise the trail is open.
  `unknown` means no source reports closures for this trail. A status we don't recognise counts as closed.
- `access.sections_placed`: `true` when every listed closure and reroute was found on the route, `false` when one was
  not, and `null` when none is listed. When it is `false`, treat any part of the trail as possibly closed.
- `dogs`: `unknown` until there is a source to cite.
- `links`: small gaps in the trail that were closed along another mapped path, at most 100 m each, and whose path it was.
- `remarks`: what a source says that is left out on purpose.

### Closed and rerouted sections

`closures.geojson`, also in the pack, has one line for each section the DNR lists.

- `hike`: the hike's `id`. `kind`: `closed` or `reroute`. Anything else must be read as `closed`.
- `status` and `note`: the DNR's own words.
- `on_route`: `true` when the line is part of the hike's own route. When `false` it is the DNR's line as it is.

## Layout

| Path | What's there |
|---|---|
| `regions/` | Counties and map area |
| `hikes/` | Which source trails make up each hike, and trails skipped on purpose, with the reason. `draw` says to follow OpenStreetMap where the agency draws only a part, and `leave_out` names a stray line |
| `claims/` | Published lengths used only as a test, each with a link and exact quote |
| `reviews/` | Approvals: `{"hike", "digest", "by", "date"}`, using the digest from `out/report.md` |
| `trailgood/` | The code |
| `.github/workflows/` | Tests, and the daily check |
| `out/`, `.cache/` | Built files and downloads (not in git) |

## Sources

| Source | Used for | Terms |
|---|---|---|
| [Michigan DNR open trail data](https://gisagoegle.state.mi.us/arcgis/rest/services/DNR/DNRTrailsOPENDATA/MapServer) | Routes, surfaces, closures, reroutes | Public record, no restriction on use or redistribution; provided as is, and users agree to cover the State against claims from their use |
| [USDA Forest Service trails](https://data.fs.usda.gov/geodata/edw/datasets.php) | Routes and seasons in Huron National Forest | US government data |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) via [Geofabrik](https://download.geofabrik.de/) | Comparison, other trails, parking, county lines | ODbL |
| [Protomaps](https://protomaps.com/) | Offline base map | ODbL |
| [Mapterhorn](https://mapterhorn.com/attribution) | Elevation | See its attribution page |

## License

Code: [Apache 2.0](LICENSE). Data: [ODbL 1.0](LICENSE-DATA.md).
