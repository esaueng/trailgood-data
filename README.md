# TrailGood Data

Open, checkable hike data for all of Michigan, in 13 regions.

Official trail data and OpenStreetMap often disagree about where a trail goes, how long it is and what it is called.
This project combines them, compares them, and says plainly how far each hike can be trusted. It also builds one file
per region with everything an app needs offline.

Every trail the Michigan DNR and the Forest Service list for people on foot is a hike, or is skipped with a reason. So is a
[trail that people share with riders](#trails-shared-with-riders).
Trails and parks that only OpenStreetMap has are added when they are long enough to walk for their own sake, without
those it marks as private or informal, or as made for motors or golf. Paths that have no name there are added where a
mile or more of them hangs together on public land or in open nature preserves. They are named after what they are in
or near, like a lake or village, and a stretch of 200 m or more beside a route for motor vehicles is left out. The part of a path that lies in a
private park counts as private. Being listed does not mean being right: most of those are `unverified`, and the label
says so.

Where no record shows whose land it is, such paths are added too, and marked: [`may_be_private`](#fields-worth-knowing). There
at least half of them have to be trails, not paved or mapped as a footway, which would mostly be walks around homes and shops.
Golf courses, camps, schools and other land that is closed to most people are left out.

> Not a substitute for posted signs or official notices. Trails change and close.

What is missing, and what comes next, is in the [roadmap](ROADMAP.md).

Found a mistake in a trail? [Open an issue](https://github.com/esaueng/trailgood-data/issues/new). Anyone can read an issue, so
leave out personal details. Pull requests are only open to collaborators.

## Run it

Needs Python 3.12 and the [`pmtiles`](https://github.com/protomaps/go-pmtiles/releases) command, on your `PATH` or in
`.tools/`.

```sh
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m trailgood.appfiles overview    # the map of all Michigan, only for an app
.venv/bin/python -m trailgood all      # download, check claims, build
.venv/bin/python -m pytest
```

The first download is about 1.6 GB: the Michigan OpenStreetMap extract, which is reused for six days, and maps and elevation
for every region. `--region northeast-michigan` limits a step to one region and can be repeated.

| Step | What it does |
|---|---|
| `fetch` | Downloads the sources. Stops if a source sends less than it says it has. |
| `propose` | Adds trails that no hike uses yet to `hikes/`, and changes nothing else there. Says where the records of land do not bear out the `public_land` of a hike. Read the difference before you commit it. Downloads the outlines of public land when they are missing or a month old. |
| `claims` | Checks that every published length we test against is still quoted on its page. |
| `build` | Writes `out/<region>/`: the data, `report.md` and the offline pack, and `out/app/`: the [files for an app](#files-for-an-app). Fails if two hikes have one id, if an official trail is not accounted for, if a hike has lost its source, or if a result contradicts itself. |

`fetch --quick` reads only the agencies' trails, closures and descriptions, and the alerts of the national parks, in a few seconds.

## Daily check

Twice a day, [on time](#starting-on-time), GitHub reads the closures, descriptions and alerts of the national parks again, runs the tests on the real data, and replaces the files in the
release of each region, such as `northeast-michigan`, and those [for an app](#files-for-an-app). The base map, elevation and OpenStreetMap are refreshed once a week.

- An issue labelled `data-change` says what changed. A changed route or closure cancels its review.
- Nothing is published when a test fails, a source sends too little, or the DNR suddenly lists less than half as many
  closures. When that drop is real, run the workflow by hand with `publish_anyway`.
- When the server with the descriptions does not answer, or suddenly has less than half as many, their last copy is used, and `access.as_of` of a closure that only a
  description tells is the date of that copy. The last copy of the Forest Service's trails is
  used too when their server is down. When any copy gets 10 days old, the issue about changes says so.
- When a national park does not answer within a minute, or sends something else than its list of alerts, its own last copy is used, with its own date. Without a copy
  the check goes on without that park, and the issue about changes says that its closures are missing. The DNR's closures never wait for it.
- A closure in a national park goes away by itself when its alert is gone or has ended. The issue shows that like any other change.
- A closure without a usable place still goes out: the hike is `partly_closed` and `sections_placed` is `false`.
- An issue labelled `notes-ending` names the remarks written by hand, in `claims/`, that end within two weeks, or that ended before anybody was
  asked. After its `until` a remark goes away, also when what it tells of lasts longer, so a person looks again. Each is asked about once for each
  day it is given.
- An official trail that no hike uses is named in the issue: run `propose`. It fails `build` on your computer, but not here.
- What is only for the app can fail without holding up the regions. Then an issue labelled `app-files-failing` is open, and the app keeps its
  last edition.
- An issue labelled `check-failing` stays open while the check does not work, as closures may then be out of date. It cannot open when GitHub starts no
  run at all, so an app should also say how old its data is.

## Files for an app

The release `app-files` has the same data in the form an app needs: it can list every hike of the state before any map is
there, then download and update one region at a time. All of it comes from one build. The releases of the regions stay as they are.

[`index-1.json`](https://github.com/esaueng/trailgood-data/releases/download/app-files/index-1.json) names everything else, and
is the only file that is ever replaced. The name of every other file has the first 16 digits of its SHA-256, so a file with
that name never changes. `.gz` files are gzip.

| File | What's in it | Changes |
|---|---|---|
| `index-1.json` | `payload`, the base64 of a JSON text, and `signatures` over exactly the bytes of that text | with every run |
| `catalog-*.json.gz` | Every hike of the state, with a simplified line | with a hike |
| `closures-*.json.gz` | What is known about closures, for the whole state | twice a day |
| `trails-<region>-*.json.gz` | `hikes.geojson` of the region without `access`, `digest` and dates, and [heights](#heights-along-the-trails) along its trails | with a hike of that region, or the height model |
| `basemap-<region>-*.pmtiles`, `terrain-<region>-*.pmtiles` | The maps of the pack | once a week |
| `contours-<region>-*.pmtiles` | [Height lines](#height-lines) of the region, for a mountain map | seldom, with the elevation |
| `overview-*.pmtiles` | One base map of all Michigan, zoom 0 to 9 | once a week |
| `watch-*.pmtiles`, `watch-<region>-*.pmtiles` | [Small maps for a watch](#maps-for-a-watch): all Michigan from far away, and the region from close up | once a quarter |
| `attribution-*.txt` | Who to credit. An app has to show it | seldom |

**The payload** has `format` (1), `edition` (when the data was built, as Unix seconds: never
go back to a lower one), `published` (when it went out, which can be later), the files
`catalog`, `closures`, `attribution` and `overview`, and `regions`, each with `id`, `name`, `counties`, `bbox`, the number of
`hikes` and the files `trails`, `basemap` and `terrain`, and `contours` where there are any. The payload and each region can
also have `watch`, a [map for a watch](#maps-for-a-watch). More kinds of files can come: pass over the ones you don't know. A file is `{"name", "bytes", "sha256"}`, of the file as downloaded.
Check the signature before reading the payload, and the size and SHA-256 of every file before using it. The signature is
Ed25519, with a key whose public half is in `keys/<key>.pub`: 32 bytes as base64. Ignore signatures with a key you don't know.

**An update** never breaks one that is under way: new files go up first, then the index is replaced, and a file is deleted only
when no index of the last 14 days names it. Replaced indexes stay that long too, as `index-1-*.json`. `index-1-next.json` is an index that is not in use yet: never read it. While the names change,
`index-1.json` can be missing for a moment: keep what you have and try again. A run that is started again never replaces the data of a
newer one: publishing refuses anything built before what is out.

**The catalog** is `{"hikes": [...]}`. Its fields mean the same as [below](#fields-worth-knowing). In addition:

- `climb_back_ft`: for `one_way`, the climb of the same way back, estimated like `climb_ft`. There and back climbs the sum of both. `null` when it is
  not known, and for every other shape. The trails of a region have it too.
- `point`: `[lon, lat]` of a point of the trail itself: the one nearest to the nearest mapped parking, or without parking within
  200 m, nearest to the middle of the trail's `bbox`. It can lie between two corners of the line. It is not a trailhead, and nobody says that one may enter there.
- `bbox`: `[west, south, east, north]` of the full route.
- `loop_miles`: how long the trail is as a loop with its [`way_back`](#fields-worth-knowing), or `null`. The way back itself is in the region's trails.
- `line`: the route with fewer points, for a small drawing or a map of the state. No part of it is more than about 10 m from the full
  route, and pieces shorter than about a metre are left out. Never measure, navigate or place a closure with it. The parts come in no particular order or direction.
- It has nothing about closures, so an app must show them from the closures file, or say that it does not know.

Each part of `line` is a text in the [Encoded Polyline Algorithm Format](https://developers.google.com/maps/documentation/utilities/polylinealgorithm)
with 5 decimals. **The latitude comes first there**, unlike everywhere else in this data. For example, `"line": ["_atqGnb~{Ng^n}@f^nK"]` is one line through
`[[-83.39, 45.0], [-83.4, 45.005], [-83.402, 45.0]]` as `[lon, lat]`:

1. Take 63 from the code of each character: `_atqG` becomes 32, 34, 53, 50, 8.
2. A value of 32 or more says that the number goes on. Without that bit, each value holds 5 bits, the lowest first:
   0 + 2·32 + 21·32² + 18·32³ + 8·32⁴ = 9,000,000.
3. Halve it. If it was odd, the result is −(half, rounded down) − 1. Here: 4,500,000, so the latitude is 45.00000.
4. `nb~{N` is the longitude, −8,339,000 or −83.39000. Every later pair is the difference to the point before:
   `g^` and `n}@` are +500 and −1,000, `f^` and `nK` are −500 and −200.

**The closures** are `{"read", "hikes"}`. `read` says when each source was last read: show how old that is. `hikes` has, by the id of a
hike, `access` as [below](#fields-worth-knowing), and `sections` with `kind`, `status`, `note`, `on_route` and `lines`, which are
lists of `[lon, lat]`, like [`closures.geojson`](#closed-and-rerouted-sections). Every hike is in it. One that is missing all the same is
`unknown`. **`unknown` never means open**, and neither does `no_closure_listed`.

**The overview** has tiles inside the outline around all regions, and none in the corners outside it.

**A region's trails** change only with a route, a fact, a height or a way back. One label can still change with a closure: `checked` ends, as the review was
also about closures.

### Height lines

`python -m trailgood.contours` draws them from the elevation of the regions, and `build` does it too. They are only as good as that
elevation, which is a model with a height about every 14 m: say "about" with every height, and never lead anyone by them.

- One file per region, 2 to 22 MB, together 128 MB for the state. It covers the same tiles as the region's elevation.
- The layer `ft` has a line every 20 ft, the layer `m` one every 10 m. `e` is the height in that unit. Every fifth line is a strong one:
  `e` divides by 100 in `ft`, by 50 in `m`.
- Zooms 11 and 12 have only the strong lines, zoom 13 has all of them.
- `also` is there when other regions have the same line. It holds the ids of those that are to draw it instead, like `|au-sable|straits|`.
  Whoever has the lines of several regions leaves out a line when `also` names one of them, bars included, and so draws every line once.
- There are none over the Great Lakes, but for a few metres at the edge. `lakes/great-lakes.geojson` says where these are, up to 30 m from the shore. It was made with
  `python -m trailgood.contours lakes` and is kept here, so that a new base map does not change every line. Other lakes can have
  lines where the model is rough: draw water over them.

Lines are drawn again only when the elevation around them, the lakes or `VERSION` in `trailgood/contours.py` changed. The daily check finds
that out in a second, and gets the lines from its cache otherwise. All of them take about 3 minutes there, at most 8. When that fails, the
index goes out without `contours` for the regions that are not done, until the next run. Keep the lines that you have then.

### Maps for a watch

`python -m trailgood.watch` makes them from the base maps of the regions and the overview, and `build` does it too. They have only
what a hiker looks for on a small screen, with fewer points and short tags. The one of all Michigan has zooms 5 to 10 and 10 MB. That of
a region has zooms 11 to 13 and 1 to 18 MB, together 104 MB, with every tile that its base map has there, also those that a neighbor has too.
They are made from [OpenStreetMap](https://www.openstreetmap.org/copyright): show the credit "© OpenStreetMap contributors" with them.

`watch` can be missing in the payload or in a region, when something went wrong with it. Keep the map that you have then.

**A file** is PMTiles 3 with vector tiles (MVT 2), and gzip for both tiles and directories. Its metadata is
`{"attribution": "© OpenStreetMap contributors", "format": "trailgood-watch-map-1"}`: refuse a format that you don't know.

- Tiles have 2,048 steps along each side. One with nothing in it is left out.
- A line is at most one step from that of the base map, rounded to whole steps. Areas that come to less than a triangle are left out.
- An area is not always a valid polygon. Leaving out points and rounding make about 2 in 100 rings touch or cross themselves, by less than
  two steps, which is half a pixel when a tile is 512 wide. So fill them as they are. A program that needs valid polygons has to repair them.
- All parts in a layer with the same shape and tags are one feature. The first feature belongs at the bottom.
- The tags are `k`, the kind, `n`, a name, and `r`, how large a place is.

| Layer | Shapes | `k` | `n` |
|---|---|---|---|
| `land` | areas | `wood`, `wetland`, `field`, `sand`, `park`, `town` | never |
| `water` | areas, lines, points | `water`, `river`, `stream` | at points and along rivers, and along streams from zoom 12 |
| `roads` | lines | `highway`, `major`, `minor`, `service`, `track`, `path`, `rail` | the number of a highway or major road, or else its name, and that of a minor road at zoom 13 |
| `places` | points | as in the base map, such as `city`, `town`, `village` | always. `r` is a whole number, higher for larger places, and can be missing |
| `pois` | points | `lake`, `park`, `camp`, `peak`, `parking`, `ranger`, `toilet`, `water_tap` | where there is one, and always for lakes and parks |

Which kinds of the [base map](https://docs.protomaps.com/basemaps/layers) become which `k` is at the top of
[`trailgood/watch.py`](trailgood/watch.py). Driveways, sidewalks and crossings are left out. No tile has more than 500 KB, packed or
not, 150,000 points, 30,000 parts, or 2,500 features or values. A file with a larger one is not made.

**They change seldom**, as it takes long to get them from a phone to a watch. One that is out stays out, whatever the base map does. A new
one is made when there is none, when the region has another box, when `VERSION` in `trailgood/staying.py` changed, and once in each quarter
of the year. One made in the last 30 days of a quarter counts for the next one.

What is in the release counts for that, and no cache. Next to each map there is a note, such as
`watch-au-sable-<16 digits>.<16 digits>.json`, that says for which rules, box and quarter it was made. Its name has a digest of that. No
index names the notes, and an app doesn't need them.

Three jobs of the daily check begin when everything else is out. `small_maps_due` looks for these notes, `small_maps` makes the maps that
have no good one, in a minute or two, and `upload_small_maps` puts them into the release. An index names only maps that are there
already, with the right digest. So the next run names the new ones, 8 to 16 hours later, no closure waits until a map is made or
uploaded, and when anything fails there, the old maps stay. Before an edition the check only gets the last maps from a cache, which
takes a second or two and is given up after a minute.

### Heights along the trails

`heights` in a region's trails file, next to `features`, has **estimated** heights along every line of a hike, by its `id`. They come
from a height model, and nobody has measured them on the trail. For example, `"heights": {"pine": "cXAE@  iXp@"}` is a hike of three lines, in
metres above sea level (NAVD 88): `[[201, 201.5, 203, 202.5], [], [202.5, 190]]`.

1. There is one text for each line of the hike, in the order of `geometry.coordinates`, with a single space between two. An empty one
   means that the heights of that line are **not known**. It never means zero. The same goes for a hike that is not in `heights`, and for a file without `heights`: an app has to say so, or say nothing.
2. A text has numbers as in the [Encoded Polyline Algorithm Format](#files-for-an-app) above, but one for each place instead of a pair: the difference to the place
   before in steps of half a metre, and the first the difference to zero. `cXAE@` is 402, 1, 3, −1.
3. The places are evenly spaced along the line. The first is its first point and the last its last, so a line with `n`
   heights has them every 1/(n−1) of its length. That is 20 m or less. Between two of them the height goes straight.

How good they are, against 365 surveyed benchmarks of the National Geodetic Survey and 24,000 places along 20 trails in the 1 m model of the USGS: half are within 0.2 m
and 95 % within 1.1 m. The rest is on cliffs, gorges and dune faces, where a few metres to the side are a different height, up to 8 m. The
line of a trail can be that far out itself.

- **Climb is a matter of the rule.** Adding up every difference counts noise. `climb_ft` takes a height every 20 m, averages
  five, and ignores ups and downs under 2 m. Do the same along a whole walk, not for each line. Of the walks with 200 ft or more, nine in ten come out within 5 % of the `climb_ft` of a region.
- On a bridge the heights go straight from one end to the other, or along the ground where that is higher, and in a tunnel the
  same the other way round. The model only has the ground, so a railway bridge over a gorge would look like a climb. Only bridges and tunnels in OpenStreetMap are known.
  A trail counts as on a bridge only where its line runs within 1 m of it, or within 10 m when the bridge has the name that `hikes/` gives for the
  trail in OpenStreetMap. Beside any other bridge the heights are those of the ground, so a trail that an agency drew a few metres beside its bridge can still seem to dip there.
  `climb_ft` in the files for an app is worked out from these heights, so it goes over bridges in the same way. In the files of a region it counts the ground
  under them, which on a rail trail with high bridges is up to 210 ft too much. Elsewhere the two are at most 20 ft apart. A walk that leaves its region has one only here. `low_ft` and `high_ft` are of the ground in both.
- For a `network` there is no walk to add up. Its lowest and highest place can be told, and never the climb of all its lines as that of a hike.

When the downloads for them are broken, the files are made without heights.

### The app's own server

The TrailGood app gets all of this from `https://data.trailgood.app/`, and not from here: `app-files/index-1.json` and
[`weather/weather-1.json`](#weather-for-an-app), with the files they name next to them. They are the same files as in the releases. Other apps should use the
releases, or their own copy, as that address can change with the app.

It is storage at Cloudflare (R2, the bucket `trailgood-data`) that anyone can read, and only one job writes to: the Worker `trailgood-mirror`, in
[`cloudflare/`](cloudflare/mirror.js). Every five minutes it reads both indexes here. When one is newer, it checks the signature, copies the files that are missing, each checked against
its size and SHA-256, and then replaces the index in one step. So when GitHub, or a source like OpenStreetMap, is down or gone, phones still get everything up to
the last edition. A file is deleted 14 days after the last index that named it was replaced, or a day for the weather. The job has no address and no secret.

An issue labelled `server-failing` is opened when phones have not got an edition an hour after it came out, or a file is missing there, and closed when all is well again.

It is deployed by hand, by someone who is signed in to the Cloudflare account, with `npx wrangler@4 deploy` in `cloudflare/`. That is needed when `cloudflare/` changes, or when `keys/` gets
another key. `node --test tests/mirror.test.mjs` tests it. The domain is attached to the bucket in Cloudflare, with TLS 1.2 or newer. Keep Bot Fight Mode off
for it, which would lock phones out.

### Starting on time

GitHub starts scheduled runs when it has room for them: those of this account came 4 to 9 hours late in December 2026, and some not at all. So the Worker `trailgood-starter`,
in [`cloudflare/starter.js`](cloudflare/starter.js), starts both workflows: the daily check at 9:20 and 17:20 UTC, and the weather at 7 and 37 minutes past every hour. Each workflow
keeps a schedule of its own for when that doesn't work.

Its secret `GITHUB_KEY` is only at Cloudflare. It is a fine-grained token for this repository alone, with "Actions: read and write" and nothing else. With it one can start
runs, also with `publish_anyway`, stop them, switch workflows off and delete what they left behind, but not change what they do, write to the repository or its
releases, or read secrets. It runs out on December 27, 2027, and GitHub
sends a mail before that. Then make a new one with the same permission, and in `cloudflare/`:

```sh
npx wrangler@4 secret put GITHUB_KEY -c starter.jsonc    # asks for the token
npx wrangler@4 deploy -c starter.jsonc                   # only when starter.js or starter.jsonc changed
```

`node --test tests/starter.test.mjs` tests it.

### Trying it, and putting an edition into an app

`python -m trailgood build` of all regions also makes these files, in `out/app`. Then:

```sh
.venv/bin/python -m trailgood.appfiles lay-out out/edition    # a complete edition, as in the release
python3 -m http.server --directory out/edition                 # the same names, under http://localhost:8000/
.venv/bin/python -m trailgood.appfiles bundle out/app-data     # what an app is delivered with, from the release
.venv/bin/python -m trailgood.appfiles bundle out/app-data --from out/edition
```

`lay-out` signs with a key that it makes once and keeps in `.cache/`, and puts the public half next to the index as `throwaway.pub`. Run
it again after another build to try an update. An app that others get must never trust that key. `bundle` takes everything but the
maps of the regions, and checks the signature and every file. The watch map of all Michigan is in it when there is one, and those of the
regions are not. Without `--from` it needs the `gh` command.

### The key

The job that publishes the files for the app runs in the GitHub environment `publish` and reads the secret `INDEX_SIGNING_KEY`, the 32 bytes of the private key as
base64, and the variable `INDEX_SIGNING_KEY_ID`, such as `app-1`. Without the secret it publishes everything but the index, and fails. A
key that does not belong to `keys/<id>.pub` stops it. To make one, outside of this folder:

```sh
(umask 077; openssl rand -base64 32 > ~/index-signing-key)
python3 -m trailgood.ed25519 < ~/index-signing-key > keys/app-1.pub
gh secret set INDEX_SIGNING_KEY --env publish < ~/index-signing-key
gh variable set INDEX_SIGNING_KEY_ID --env publish --body app-1
```

Keep the private key somewhere safe and delete the file. An app trusts only the keys it was delivered with.

## Weather for an app

The release `weather` has the weather for all of Michigan in three small files, made about every hour by
[`weather.yml`](.github/workflows/weather.yml): a forecast for a week, a rain map, and the alerts. Every phone gets the same files for
the whole state and looks up its place in them by itself. So nobody can tell from a download which trail someone looks at, and the
forecast stays useful without a signal. It has nothing to do with the daily check, and nothing that goes wrong with it can hold up the closures.

> It is made from forecasts, and is as old as it says. It is no warning system: an alert can be out for hours before
> it is in here, and a storm is often over by then. Look at [weather.gov](https://www.weather.gov) and at the sky.

It is made from data of the National Weather Service and changed on the way, so an app must not call it an official forecast. Say "Made
from NOAA data", and when. The texts of alerts are unchanged.

```sh
.venv/bin/python -m trailgood.weather build                 # about 1.5 GB of downloads, and 0.7 MB in out/weather
.venv/bin/python -m trailgood.weather lay-out out/weather-edition   # as in the release, signed with a throwaway key
.venv/bin/python -m trailgood.areas                         # the outlines of zones and counties once more, about once a year
```

**The index** is `weather-1.json`, signed like [that of the trails](#files-for-an-app), with the same key. Its payload has `format` (1),
`kind` (`weather`: refuse anything else), `edition` (Unix seconds: never go back to a lower one), `published` (when something new last came out), and `forecast`,
`rain` and `alerts`. Each of these is `null` or has `file` with `name`, `bytes` and `sha256`, and `made`: when the model ran or the alerts were
read, as Unix seconds. **Show the age by `made`, not by `published`.** `rain` also has `radar`, when the radar saw its picture, or `null`. When a part cannot
be made anew, the last one goes out again, a forecast for up to 24 hours after `made` and the others for up to 6, and then it is `null`. A part never goes back to an older `made`. Files are deleted 6 hours or more after they were made, once neither the index nor
the one before it names them. The index can be missing for a moment: keep what you have.

**A `.grid` file** is `TGWX`, the length of the head in 4 bytes with the lowest first, the head as gzipped JSON, and parts, each gzip.
The head gives a part as `[offset, length]`, counted from the end of the head.

**The forecast** has values at points `d_lat` and `d_lon` degrees apart, `nx` in a row from `west` to the east, and `ny` rows from `south` to
the north. Interpolate between the four around a place, but take `kind` and `fog` from the nearest. `tiles` are the parts, in rows of 16 by 16 points from the southwest, or `null` where there
is nothing. A tile begins with a byte for each of its points: 1 if it has values. Then come the `fields` in the order of the head, each with its
times, each of those with a byte for each point that has values. The bytes are differences. Undo `delta` from its last word to its first, modulo
256: `place` adds the point before in the tile, `time` the time before, `temperature` the number of the temperature at that time and point. A number `n` then stands for
`zero + n * step`, for `levels[n]`, or for `names[n]`. `from` and `to` are hours after `run`: the same for a moment, different for a time.

| Field | Meaning | Rounded to |
|---|---|---|
| `temperature`, `feels` | At 2 m, and with wind or humidity, °C. `feels` is the temperature itself when neither matters | 0.5 |
| `high` | The highest from 7 AM to 7 PM EST, °C | 0.5 |
| `wind`, `gust` | At 10 m above open ground, m/s. In a forest it is less | 0.5 |
| `clouds` | How much of the sky is covered, % | 10 |
| `chance` | That at least 0.25 mm of rain or melted snow falls between `from` and `to`, % | 5 |
| `water` | How much falls in that time, mm. Snow counts as the water in it | the nearest of `levels`: 0, 0.1, 0.25, 0.5, 1, 1.5, 2, 3 ... |
| `snow` | How much new snow falls in that time, cm | the nearest of `levels` |
| `kind` | What falls if anything does: `rain`, `snow`, `mix` (both, or not known which), or `ice` (freezing rain or sleet, from a quarter of the chance on) | |
| `thunder` | The chance of thunder between `from` and `to`, % | 5 |
| `fog` | Whether one sees less than 1 km. Only for the hours that the source has | |

It is for every hour for two days and for every 3 hours after that. `chance`, `water`, `snow` and `kind` are for every hour, and for every 6 hours later on. **A chance for 6 hours
is not one for each of them**, so say for which time it is, and never add up chances.

**The rain map** has `frames` in Web Mercator (`EPSG:3857`) from `west`, `south`, `east` and `north`, in degrees, to lay on a map as they are. A frame
has `at`, when it is for, `width`, `height` and its `part`: a byte for each point, row by row from the northwest, as in `names`. 255 is where nothing is known: no radar reaches there, or the source has no value. The first is
of `kind` `radar` when there is one: what fell then, not now. **It is old when a phone has it, by 10 minutes at best and by hours at times, so
write its time next to it.** The others are `forecast`, one for each hour. Light is from 0.1 mm of water an hour, moderate from
2.5 and heavy from 7.6. For snow it is 0.1, 1 and 2.5. `mix` is rain with snow, freezing rain or sleet. The radar knows only rain and snow, and misses some of the low snow
clouds from the lakes far from its stations.

**The alerts** are `{"format", "read", "alerts", "zones"}`: everything in effect or announced for Michigan's land when it was read. What was cancelled
or replaced by then isn't there. When that was so for some of its zones, an alert has only the others, though its `area` and `text` still name all of them. `text`, `advice`, `headline` and `short` are the
words of the Weather Service, all of them. Never shorten them so that they say something else. `severity`, `certainty` and `urgency` are the words of the [Common Alerting
Protocol](https://docs.oasis-open.org/emergency/cap/v1.2/CAP-v1.2-os.html). An alert holds from `from` to `to`. When `to` is `null`, no end is given: then only `expires` is known, when
a newer text was due. The place is `outline`, or without one the `zones`, whose lines are in `zones` of the file: encoded polylines as in the
[catalog](#files-for-an-app), a few hundred metres outside the real border and with lakes and small bays filled. When `placed` is `false`, a place is not known: treat it as in effect everywhere.

An issue labelled `weather-failing` is opened once when something that phones get is hours out of date, and closed when it is well again.

**How old the files may get.** When all goes well, a new edition comes about once an hour, give or take 15 minutes. Its forecast is then 1 to 2 hours old, its rain map up to 3, its radar picture
a few minutes to half an hour, and its alerts a few minutes, and each gets older until the next one is out. The workflow is [started on time](#starting-on-time). When that
fails, GitHub's own schedule is left, which was hours late in December 2026. There is no upper limit: while nothing runs
at all, what is out stays out, and only its `made` tells. So an app always shows the age, and warns or leaves a part out when it is too old for its use.

## Confidence

| Label | Meaning |
|---|---|
| `checked` | A person reviewed this exact route and access status. Any change to either cancels the review. |
| `sources_agree` | OpenStreetMap and an agency or county show the same route, and nothing disagrees, except perhaps the length in the DNR's description, or a stretch where [the agency's map](#maps-that-are-only-a-picture) or a county's own map shows which of them is right. One of them alone must show at least 90% of what the other draws. |
| `unverified` | Nothing disagrees, but no second source confirms it. |
| `needs_review` | Something disagrees, or [a map that is only a picture](#maps-that-are-only-a-picture) filled a hole, or a part is a [line that hikers helped to draw](#lines-that-hikers-sent). `issues` says what. |

A printed map counts like any other source, within the same 25 m. One too coarse for that can only add a remark that it
shows a trail there.

The state's line of a trail can be rougher than that of the county it runs through. A county's own map settles such a
disagreement in favour of OpenStreetMap when it shows at least 90% of OpenStreetMap's line, and no more than small bits of what
only the agency has. All that only the agency has must be within 200 m of what the county shows, or it may be another part of the
trail, or outside of the county. And it must be there instead of the trail: a branch beside the agency's own line of the trail is
not settled.

`sources_agree` is not proof. OpenStreetMap volunteers sometimes trace agency maps, so the two can share a mistake.

### Trails shared with riders

The DNR's map has some trails for bikes or horses only, though the DNR's own page about the trail lists hiking, and may even
say which way hikers should go. The page decides: the trail counts as one for people on foot, and `remarks` says how much of it
the map has for riders only. The line has to name that page. It stays out when

- the DNR's map says that motor vehicles use it too,
- it has a restriction of its own, such as "Single track mountain bike in summer",
- or a sentence on the page says that hiking is not allowed, or that the trail is for riders only.

Such a line is held to the same checks as any other, and its closures count.

## Fields worth knowing

- `shape`: every shape except `disconnected` can be walked from a single start. `disconnected` is an issue, except where it is
  only a remark:
  - The paths of a park or of a place on a map sheet, and several trails with one name, need not meet.
  - The parts of any other trail may be joined by open paths and roads that are not part of it, at most 3 km at a time. The
    remark says how far it is and along what. A path or road with a listed closure does not count.
  - Where no such way is known, the remark says so for a gap of up to 100 m, and for a longer one that is in both maps: the
    agency and OpenStreetMap each show at least 90% of every part under the trail's own name, and neither joins the parts, not
    even with a stretch for riders or snowmobiles. Nothing is drawn across, so an app should tell people. It stays an issue
    where a closure is listed that could be on a way between the parts, up to 3 km long or twice as long as the gap.
  - The Iron Belle Trail is not finished, and its parts may be any distance apart. The DNR's own map of the whole route has to
    join them. The remark says how much of it here is hiking route, bike route or only proposed.
- `trail_miles`: every mile of trail, counted once. For a network this is **not** the length of a hike.
- `walk_miles`: the full walk for a `loop`, `near_loop` or `lollipop`; one direction only for `one_way`.
- `circuit_miles`: for a `network`, one walk around the outside of its loops, taking links between loops twice.
- `road_miles`: how much of `trail_miles` follows a road, as the DNR or OpenStreetMap says. `null` when that is not known for
  the whole trail: the Forest Service does not say where its trails follow a road.
- `climb_ft`: estimated from elevation data, in the direction the line is drawn. A bridge counts as the ground under it, except in the [files for an app](#heights-along-the-trails).
- `access.status`: `no_closure_listed` means the DNR lists no closure. It does not promise the trail is open.
  `unknown` means no source reports closures for this trail. A status we don't recognise counts as closed. So does a
  closure listed for another trail that runs along this one, also where the DNR lists this one as open. Where the two only share
  a path for 30 to 200 m, drawn at most 5 m apart, that stretch alone is closed here. Less is a junction. A detour of another trail does not
  count. When only the DNR's
  description says that a trail is closed, the hike is `partly_closed`, `access.notes` has the sentence, and nobody knows where.
  In a national park, [its alerts](#closures-in-national-parks) count too. Without one that closes a trail, it stays `unknown`.
- `access.sections_placed`: `true` when every listed closure and reroute was found on the route, `false` when one was
  not, and `null` when none is listed. When it is `false`, treat any part of the trail as possibly closed.
- `access.notes`: what an agency says about the closures, in its own words. A closure that comes back every year without
  dates, such as one for hunting in a wildlife refuge or "this trail closes each winter", stands only here and does not change
  `access.status`. A note that begins with "National Park Service:" has the whole text of an alert, also of one that is only about a road.
- `access.as_of`: when the oldest of the sources that this hike's `access` rests on was read, or `null` when it rests on none.
- `access.barred`: `true` when the route is an agency's and OpenStreetMap says that more than a tenth of it is not
  open to everyone. A route drawn from OpenStreetMap leaves such paths out.
- `may_be_private`: why the land may be private, as a sentence, or `null`. An app should draw such a trail in another way than the
  rest and show the sentence. `null` does not promise that the land is public. Only paths without a name, and
  [lines that hikers helped to draw](#lines-that-hikers-sent), were compared with the records of public land.
- `about`: the DNR's own description of the trail, or `null`.
- `published`: lengths other people state, or what the stretches on their map add up to, and whether ours agrees. A length in
  the DNR's own description may count stretches that the DNR lists for bikes or horses only. When it fits only with them,
  `agrees` is `true` and `remarks` tells how long they are. When two maps agree on the route and only that description gives
  another length, `agrees` is `false`, but it is a remark and no issue. It stays an issue when even a walk there and back is
  shorter than the description says, as the maps then show only a scrap of the trail.
- `dogs`: `unknown` until there is a source to cite. What the [page of a park](#rules-of-parks) says is in `remarks`.
- `links`: small gaps in the trail that were closed along another mapped path, at most 100 m each, and whose path it was.
  `road` is `true` where only a road, or the sidewalk beside one, leads across. Such a road counts towards `road_miles`, unless that is `null`.
  `own` is `true` where the path across carries the trail's own name in OpenStreetMap and only the agency's line has a
  hole. Such a link can be longer. If it adds much, the hike needs review like any other that the sources draw
  differently. `map` is `true` where a map that is only a picture told which path the trail takes over a longer hole.
- `from_map`: stretches that no open data has as a trail and that were drawn from a picture of the agency's map, or from a survey
  of the ground, such as a laser scan. They are part of the route, of `trail_miles` and of `walk_miles`. `line` is such a stretch,
  as `[lon, lat]`, `map` and `url` say which map or survey it is from, and `accuracy_m` how good that is. **The real path can be that
  far from the line, or a little more**, so an app should draw it differently, and not tell people there that they have left the trail.
  It stays here after a person approved the hike. More kinds can come, and `kind` says which one it is where it is there: `field_report` is a
  [line that hikers helped to draw](#lines-that-hikers-sent), which is no agency's and not OpenStreetMap's. Without `kind` it is a map or a survey, as before.
- `way_back`: for a `one_way` or `near_loop` trail, another way back to where it starts, which makes a loop of it, or `null`.
  **It is no part of the trail**: `trail_miles` and `walk_miles` leave it out. An app should offer it as a choice and draw it in another way.
  - It follows public roads and other trails of this data, as OpenStreetMap has them, and avoids freeways and other trunk highways, what
    is not open to walkers, trails that may be private, and listed closures. Of two ways it takes the one with less traffic, unless that is
    more than twice as long. It is never longer than the trail, as going back the same way is better then, nor than 5 miles.
  - `loop_miles` is how long the walk is with it: the trail and the way back together. Show that as the length, and count all of it as walked.
  - `miles` is how long the way back is, `road_miles` how much of that is along roads, and `main_road_miles` how much of that is along main
    roads, which can have much traffic and no sidewalk. Nobody has checked how good it is to walk there: say so.
  - `climb_ft` is the climb of the way back alone, estimated like that of the trail, or `null`.
  - `parts` has the way back in the order of walking, from the end of the trail to its start. So the trail is walked from where the last part
    ends, which is also the direction of its own `climb_ft`. Each part has `kind`, `name` (or `null`), `miles` and `line`, as `[lon, lat]`.
    `kind` is `road`, `main road`, `trail` for a stretch of another hike, or `path` for an open path or drive that leads there, at most
    100 m at each end.
  - It is not in the `digest`, so a review of the trail says nothing about it.
- `remarks`: what a source says that is left out on purpose, what the owner of the land asks of walkers, what only OpenStreetMap
  shows of an agency's trail, and how the separate parts of a trail lie. For a trail that a map tells from others, or where a map
  settles a disagreement, which map that was, and of when if it is a picture. Also [where logging is allowed](#logging) along the trail, and
  the [rules of the park](#rules-of-parks) that it is in.

### Logging

The DNR sells timber along many trails. A remark tells of every sale on the DNR's map of timber sales that a trail crosses or passes
within 30 m: how many there are, along how many miles, until when their terms allow logging, and on how many nobody had bid yet. It does
not change `access.status`, as none of these sources says whether logging has begun. Where the DNR has closed a trail for it, its list of
closures says so.

- The day is from the paper that bidders get, one for each sale. `report.md` has its words and its address.
- A sale that was withdrawn before the bidding is left out. The results of that day do not have it.
- The DNR's map drops a sale when its contract is closed. One past its day that is still there may go on, as the DNR can extend a contract.
  The remark says so for a year. A sale that nobody bid on goes away with its day.
- The map covers state forests, state game areas, and the sales that the DNR runs in national forests. For other land nothing is known.
- A remark written by hand, in `claims/`, takes the place of this one for its `sales`, `until` its day, or until the DNR's map drops one of them.
- Names of bidders are never kept.

#### What an AI reads

The papers also say in which months nothing may be cut, and whether signs on a trail have to warn of the logging, each in words of its own. After every
build on `main`, the job `read` of the daily check gives those that are new or have changed to GPT-6.2 Sol
([`trailgood/reader.py`](trailgood/reader.py)). The next build adds what it finds to the remark. Nothing an AI says counts by itself:

- It fills in a form with days, numbers of payment units and words from a list, and gives a quote for each. Code looks for the quote in the paper, letter for letter,
  and writes the remark.
- Every paper is read twice, apart. What the two do not agree on is left out of the remark, and an issue labelled `timber-papers` asks a person. So does a period that
  code finds in the paper and neither reading speaks of, another end date, and every word about closing a trail.
- A rule counts when it is for a whole payment unit and for every year. "In 7 of its 8 parts" means 7 of 8 payment units. A rule for fewer than two of three is not told, and
  with several sales, months are only told when all their papers were read. "Unless the DNR agrees to it" is there when the paper lets the DNR change the rule.
- A paper that has changed is read again. Until then its old reading does not count.
- `readings.json` in the release `readings` has all of it, with the quotes. It is not a part of the hiking data.
- The part of a paper that names people to call is not sent, and telephone numbers are taken out. A quote that speaks of calling or contacting somebody is not published.
- It stops before a month costs more than $20 (`LIMIT`) or a run more than $10 (`RUN`), and writes down what a run and each request can cost before it begins. A paper costs
  about 3 cents, and only new ones are read.
- Closures, dates and the app never wait for it. While it does not work, an issue labelled `papers-failing` is open.

The job runs in the GitHub environment `ai`, which only `main` can use, and its secret `OPENAI_API_KEY` is there for one step that runs nothing but Python's
standard library. The same goes for the job `read_places` [below](#rules-of-parks). Neither of the two can write to the repository. Others, without the key, publish.
After a change to what the AI is asked, raise `VERSION` in [`trailgood/papers.py`](trailgood/papers.py): every paper is read again.

### Rules of parks

Most hikes lie in a park or preserve of a county, a town, a land trust or a national agency, whose web pages say who may walk there, whether dogs are allowed, what it
costs and when it is open. A remark tells each of these in our own words, with the address of the page and the day it was read. `access.status` and `dogs` stay as they are.

A hike gets the remarks of the smallest park in OpenStreetMap that at least half of it is in, so each remark names the park. Land of the state and the
national forests is left out, as the websites of both refuse automated requests.

Each daily check on `main` does the next part of this, after everything else is built ([`trailgood/pages.py`](trailgood/pages.py) and
[`trailgood/page_reader.py`](trailgood/page_reader.py)):

- GPT-6.2 Sol searches for the pages of a park that is new, and gives nothing but their addresses. Trail apps, map sites, travel sites and social networks are never taken.
- The job `load_places` loads these pages, one a second from each server, as its robots.txt allows. It opens files from anywhere, so it has no key and cannot write.
- The model reads them twice, apart, and fills in a form with words from a list, page numbers and quotes. Code looks for each quote on its page, letter for letter, and
  whether it speaks of dogs, of money or of hours at all. Code writes the remark.
- Only a rule for the whole park that both readings give is told. That other rules may hold in a part of it, or for some visitors, is only hinted at. But when both
  took the same words for a part where dogs are not allowed, the remark says so.
- The words of a page belong to those who wrote it, so no remark has its quote. Code takes hours, the price of a day for a car, and the parts where dogs are not allowed
  out of the quote, when it knows every word of it. Else the remark only says that the page has them. Hours are left out when they are only for now, or when two pages differ.
- An old notice of a closure can stay on a page for years. So a closure is never told, nor that a park is not open at all. An issue labelled
  `official-pages` asks a person about both, and about a park for members or by permission. This is no watch for closures: the pages are only read again as below.
- Every month or so code looks whether the quotes are still on their pages. When one is gone, its remark is gone too, and the pages are read again. All are searched for and read
  anew after a year. What nobody could look at for 90 days is left out.
- `pages.json` in the release `readings` has all of it, with the quotes. It is not a part of the hiking data.
- It stops before a month costs more than $80 (`LIMIT`), which makes $100 with the papers above. A park costs about 8 cents, and one whose quotes are still there nothing.
  While it does not work, an issue labelled `pages-failing` is open, and nothing else waits for it.

After a change to what the AI is asked, raise `VERSION` in [`trailgood/pages.py`](trailgood/pages.py): the pages of every park are read again.

### Closures in national parks

Isle Royale, Pictured Rocks, Sleeping Bear Dunes, Keweenaw and River Raisin publish alerts on their pages. One counts while it is in
force: from its start to its end, in Michigan's time. When its text gives the days of a closure, such as "from November 1 - April 15",
only these count. `trailgood/parks.py` has the rules:

- An alert says that the whole park is closed to visitors: every hike is closed as far as it is in the park. A closed visitor center, road or
  campground is not that. A path along the edge of a park does not count as in it.
- It says that a trail is closed, by its full name: the hike with that name, or along paths with that name, is closed there. When only
  a part is closed, or the map does not tell where, it is `partly_closed` and `sections_placed` is `false`. So it is when the sentence says
  more than the few things that we know to mean a closure of all of it, or names a time in a way that is not read here. A closure that has
  not begun, or that lasted until a day that is over, is only a note.
- It is about another closure, or says that one is over: only a note, on the hikes that touch the road or have the trail that it names.
  When it names nothing like that, such as "all trails east of the river are closed", every hike in the park has the note.
- What no hike shows, such as a closed visitor center or a trail that we do not have, is in `report.md`.

Where a park is comes from its outline in OpenStreetMap.

### Closed and rerouted sections

`closures.geojson`, also in the pack, has one line for each section the DNR lists, and one for what an alert of a national park closes of a hike.

- `hike`: the hike's `id`. `kind`: `closed` or `reroute`. Anything else must be read as `closed`.
- `status` and `note`: the agency's own words. In a national park, `status` is `Park Closure`, the kind of alert, or `Closed` for an alert of another kind.
- `on_route`: `true` when the line is part of the hike's own route. When `false` it is the DNR's line as it is.

## Layout

| Path | What's there |
|---|---|
| `regions/` | Counties and map area |
| `hikes/` | Which source trails make up each hike, and trails skipped on purpose, with the reason. `draw` says to follow `OpenStreetMap` where the agency draws only a part, or `both` where each has a part that the other lacks, and `leave_out` names stray lines, or lines with the right name that are a part `of` another trail only. Any trail may still have a link along those. A closure of one is on that other trail, and on this one only where it follows the line. A reroute is on both. `near` picks one of several trails with the same name, `park` stands for all paths of a park, `paths` for the paths without a name in this outline that hang together, `through` for the shortest way along open paths from each of these points to the next, as for a day hike in a large park, which goes along roads only with `on_roads`, or where `also_on` has the number of the road or path in OpenStreetMap, may take the paths of the file `drawn` in `surveys/`, and needs review when it is not as long as its `miles` any more. A closure or reroute of a trail that it follows counts for it within 25 m. `may_be_private` says why the land may be private, `public_land` which record shows that it is open to all, for a [line that hikers helped to draw](#lines-that-hikers-sent), `several` says that the owner gives one name to several trails of a place, which need not meet, `sheet` for the paths around `near` that an official map in `maps/` shows, `within_region` keeps only this region's part of a long trail, with no link outside it, `whole_route` names the agency's own map of a trail that is not finished, and `picture` and `trail` say which trail on a map in `pictures/` tells the lines of this one from others with the same name, or, with `draw`, whether `OpenStreetMap` or the `agency` has it in the right place. `fill` names the lines on that map that lead over a hole in the trail. It can stand without `trail`, when nobody has followed the rest of the trail on the map. The map settles nothing else then |
| `maps/` | Trails taken from official map sheets by `python -m trailgood.maps`, each file with its source and terms |
| `pictures/` | Maps that are only a picture. The `.json` says what a person or an AI saw on it, and `python -m trailgood.trace` makes the `.geojson` of it. See [below](#maps-that-are-only-a-picture) |
| `surveys/` | Paths that OpenStreetMap lacks, followed in a survey of the ground such as a laser scan from the air, each file with its source, terms, method and accuracy. Also [lines that hikers helped to draw](#lines-that-hikers-sent), with the `kind` `field_report`. A hike that takes one of either needs a person's review |
| `claims/` | Published lengths used only as a test, each with a link, the number of a DNR record or a map in `pictures/`, and the exact quote. Where a map prints a length at each stretch of a trail, the quote has all of them and `miles` is their `sum`. `left_out` says which were not used, and why, and may have a `remark` for the hike, which counts `until` a day if it has one. `sales` are the timber sales that it is about |
| `lakes/` | Where the [height lines](#height-lines) stop at the Great Lakes |
| `keys/` | The public keys that the indexes for the app can be signed with |
| `cloudflare/` | The job that copies every edition to [the app's own server](#the-apps-own-server) |
| `weather/` | The outlines of the zones and counties that weather alerts name, made by `python -m trailgood.areas` |
| `reviews/` | Approvals: `{"hike", "digest", "by", "date"}`, using the digest from `out/report.md`. It changes with the route, its closures, and what of it only a file in `surveys/` shows |
| `trailgood/` | The code |
| `tools/commit_privacy.py` | Looks through every commit for private email addresses, key files and tokens |
| `.github/workflows/` | Tests, the daily check, and the commit privacy check |
| `SOURCES.md` | Every source looked at, and whether its terms allow using it |
| `out/`, `.cache/` | Built files and downloads (not in git) |

### Maps that are only a picture

An agency's map can name trails that the open data has only as many lines with one name, or show where a trail really goes. An
AI, or a person, says what is on such a map: which roads cross where, what colour the trails are, and roughly how each one
goes. The rest is measured:

1. The road crossings are looked up in OpenStreetMap, by the names of the roads or by their numbers there, and place the map.
   Each one is left out in turn, and the worst result is the map's `accuracy`. When a map goes on over several `pages`, each
   page is placed by its own crossings and has its own accuracy. Above 50 m the map is refused. So is one that is squeezed in
   one direction by more than a tenth, or by more than a fifth with 12 crossings or more. At most one crossing in ten can be
   `misplaced`: drawn somewhere else on the map, which is measured and reported.
2. A trail follows its colour from one given point to the next, and is refused where it leaves it.
3. The build uses the drawing in one of three ways:
   - It looks for the agency's lines that go the way the trail is drawn, out of all those with one name.
   - Where the agency's lines and OpenStreetMap disagree, it tells which of the two the map shows. That settles it only if
     almost nothing of the other one is on the map, and almost nothing of this one is missing there: a tenth of the shorter
     one, or 0.2 miles, within the map's `accuracy` or 25 m, whichever is larger. If the map shows more than 0.2 miles of the
     other one in one place, forks and breaks of up to 100 m included, nothing is settled. A disagreement that is settled
     stays as a remark. Any other needs review.
   - Where the trail has a hole and somebody marked the way over it, that fills the hole. The way can go on from page to page,
     where the two pages show the same stretch. A mapped path for walkers that leads
     all the way within the map's `accuracy` goes first, also while the DNR lists it as closed, which the hike then shows. Only
     where there is none, the drawing itself becomes a part of the route. Both its ends have to be that close to the trail and are
     moved onto it, and what is between goes along. Nothing is drawn across another part of the trail, which may be a bridge, or
     where a path that is closed to walkers runs along within the `accuracy`. Any closure listed that near counts. The hike then
     needs review, until a person approves exactly this line.

   Everything else of the route is from the open data. If more than a tenth is over 100 m from the drawing, the hike needs
   review.

So a map never confirms a route, never counts as a source, and never adds to one without a person. It needs the same terms as any
other source. The lengths it prints are `quotes`, which have to be in the text of the PDF, and `claims/` can cite them. Some maps
are drawn too freely to place, and are good for that only.

`python -m trailgood.trace` needs the download of `fetch`, and stops when the map behind the link has changed. The maps on
michigan.gov refuse automated requests. A person saved them by hand.

### Lines that hikers sent

People can send a finished hike from the TrailGood app to help the map. A person at TrailGood compares it with what is here, and draws a stretch
that is missing or wrong by hand, over a map. That drawing is a **field report**. It is a source of its own: no agency has seen it, and it is not from
OpenStreetMap.

- **No line is published as it was sent.** Only the drawing gets here. Nothing says who sent a line, how many did, or when they walked. `dated` in the
  file is only a year, and the built data leaves that out too.
- **It is as good as its `accuracy`**, such as 15 m, and never better than 10 m. The real path can be that far
  from it, or a little more.
- **It confirms nothing.** A trail never gets `sources_agree` through it. A hike that takes one is `needs_review`, until a person approves exactly this line.
- **It always says so**, also after that. `sources` has "TrailGood, with the help of hikers' GPS", next to "OpenStreetMap" when only a part of the hike is
  drawn that way. `issues` says how many miles that is, and each stretch is in [`from_map`](#fields-worth-knowing) with the `kind` `field_report`. An app
  should draw it differently, and never call it official.
- **That people walked there does not mean that others may.** What OpenStreetMap has as a private park is cut out of it. Where it runs along a
  path that OpenStreetMap calls private, `issues` says so and `access.barred` is `true`. The build does not know whose land a line is on, so
  the hike has to say it, as below.

A draft gets in like this:

1. Put the file that the page for drawing saves into `surveys/`, named after the place, such as `pine-lake.geojson`: no date, no key, no number of hikers.
   The build refuses it when it has any field besides those that the page writes, more than a year in `dated`, a point with a height or a time, the file of a track
   or a person in `also_shown`, or a name that looks like a date, a time, a file, a key or a number of hikers. It cannot know every way to say such a thing. This repository is public, and what was in it once stays in its history. So
   look at the file before you commit it. [`trailgood/surveys.py`](trailgood/surveys.py) has the rules.
2. Add a hike to `hikes/` that goes `through` points on it, or change the one that it corrects, with the name of the file as `drawn`. It needs one of these two:
   - `may_be_private`, a sentence that says why the land may be private. This is the right one whenever nobody knows.
   - `public_land`, with the `url` of a record that shows the land as open to all, and a `quote` from it. `python -m trailgood propose` compares the whole file
     with the same records of public and closed land as the paths without a name, and says where they do not show that. Then it has to be `may_be_private`.
3. Run `python -m trailgood build` and look at the hike in `out/<region>/report.md` and on a map.
4. Open a pull request. The tests read every file in `surveys/` too.
5. A person looks at the line and approves the hike in `reviews/`, with the digest from the report. That ends when the line, its `accuracy` or the name of the file changes.

`corrects` has the id of a hike of ours that the line is meant for, or `null`. The build fails when there is no such hike. Until the route of that hike really follows a line of the file, one of
its `remarks` says that there is another one. `also_shown` is a public page that shows the same path, for whoever reviews it. The build does not use it.

There is none yet.

## Sources

| Source | Used for | Terms |
|---|---|---|
| [Michigan DNR open trail data](https://gisagoegle.state.mi.us/arcgis/rest/services/DNR/DNRTrailsOPENDATA/MapServer) | Routes, surfaces, closures, reroutes, descriptions, the planned route of the Iron Belle Trail, and maps that tell trails with one name apart | Public record, no restriction on use or redistribution; provided as is, and users agree to cover the State against claims from their use |
| [USDA Forest Service trails](https://data.fs.usda.gov/geodata/edw/datasets.php) | Routes and seasons in the national forests | US government data |
| [U.S. Fish and Wildlife Service trails](https://www.arcgis.com/home/item.html?id=a0120cfde3dd4082bbee9deb280f2cfa) | Confirming mapped trails in wildlife refuges | US government data |
| [National Park Service maps](https://www.nps.gov/npgallery/AssetDetail/480ece0a-3901-4981-add3-1b1f4c70a099) of Isle Royale, Pictured Rocks and Sleeping Bear Dunes | Confirming mapped trails | Public domain |
| National Park Service alerts, such as [those of Isle Royale](https://www.nps.gov/isro/park-alerts-isro.json) | [Closures in national parks](#closures-in-national-parks) | Public domain |
| Michigan DNR [map of timber sales](https://services3.arcgis.com/Jdnp1TjADvSDxMAX/arcgis/rest/services/MichiganDNRAdministeredTimberSales/FeatureServer/0), and the [papers and results](https://www2.dnr.state.mi.us/ftp/forestry/tsreports/) of the bidding | [Remarks on logging](#logging) | The map: public record, no restriction on use or redistribution. The papers and results are public notices that name no terms |
| The web pages of those who run a park or preserve, each named in its remark | [Rules of parks](#rules-of-parks) | Only facts, in our own words, each with the address |
| [Oakland County trails](https://www.arcgis.com/home/item.html?id=52c5053ee17646f991a3329b7d3cd9c7) | Confirming mapped trails | Free to copy, change and share |
| [Ottawa County pathways](https://www.arcgis.com/home/item.html?id=f608eb5fd7d845c882a6b48e4b106541) | Confirming mapped trails | Free to copy, change and share with credit, a note of changes and the retrieval date |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) via [Geofabrik](https://download.geofabrik.de/) | Comparison, other trails, parking, county lines, the shores of the Great Lakes, and golf courses, camps and the like, whose paths are left out | ODbL |
| [Michigan DNR land parcels](https://www.arcgis.com/home/item.html?id=01fdcbcb99d74265aa6a9147a5fdc7f9) | Telling which paths without a name are on state land, and which may be on private land | Public record, no restriction on use or redistribution |
| [USGS Protected Areas Database, PAD-US 4.1](https://www.arcgis.com/home/item.html?id=a516f406610b42d8a755c25665324201) | The same for federal land, for the parks and forests of towns and counties, and for nature preserves. Which land is closed | Public domain |
| [Protomaps](https://protomaps.com/) | Offline base map | ODbL |
| [USGS 3D Elevation Program, laser points](https://registry.opendata.aws/usgs-lidar/) | A few paths that OpenStreetMap lacks, in `surveys/` | Public domain |
| [Mapterhorn](https://mapterhorn.com/attribution) | Elevation: `climb_ft`, `low_ft`, `high_ft`, and the heights and height lines for an app. In the United States it is made from the elevation models of the USGS | See its attribution page |
| [National Weather Service](https://www.weather.gov/disclaimer), a part of NOAA | [Weather](#weather-for-an-app): forecast, rain map, alerts | Public domain. What was changed must not be called official |

[SOURCES.md](SOURCES.md) lists every other source looked at, with its terms.

## License

Code: [Apache 2.0](LICENSE). Data: [ODbL 1.0](LICENSE-DATA.md).
