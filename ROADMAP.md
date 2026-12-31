# Roadmap

**Goal:** for every trail in Michigan that people can walk, say where it goes, whether any of it is closed, and how far each
of these facts can be trusted, with a source for each. Free for any app to use, and good enough to follow with no signal.

The [README](README.md) says how the data works today. This page says what comes next, in what order, and when a step is
done. Counts are from the data of December 30, 2026.

## Where it stands

All 83 counties are covered, in 13 regions. Closures, routes and the files for apps are built and published twice a day by
themselves.

| Of 3,420 hikes | Hikes |
|---|---|
| Checked by a person | 100 |
| Two sources agree | 600 |
| Nothing disagrees, but nothing confirms it | 2,677 |
| Something disagrees, needs review | 43 |

| What is known | Hikes | What is missing |
|---|---|---|
| Whether a closure is listed | 623 | 2,797, where no source we read reports closures |
| Parking | 2,209 | 1,211 |
| Climb | 1,509 | 1,911: every network, and every trail in separate parts |
| Surface | 580 | 2,840 |
| Dog rules, as a remark | 154 | The field `dogs` is `unknown` for all of them |
| Hunting | 7 | 3,413 |

## Order

1. [Say what is closed, in more places](#1-say-what-is-closed-in-more-places)
2. [Check the hikes people walk most](#2-check-the-hikes-people-walk-most)
3. [Say where hunting is allowed](#3-say-where-hunting-is-allowed)
4. [Make it easier to choose a hike](#4-make-it-easier-to-choose-a-hike)
5. [List a trail once](#5-list-a-trail-once)
6. [Make it easier to look after](#6-make-it-easier-to-look-after)
7. [Later](#7-later)

Safety comes first, because people follow this in the woods. Then trust, as a label nobody has checked helps little. Then
what a hiker wants to know before going. Step 6 can be done in between, whenever it saves more time than it takes.

## 1. Say what is closed, in more places

The DNR and the national parks list closures, and both are read twice a day. For four of five hikes nobody does.

- [ ] Read the pages of the other 918 parks for their [rules](README.md#rules-of-parks). This starts by itself on January 1,
      2027, with up to 60 parks in a run, and costs about $73. A page that speaks of a closure opens an issue for a person.
- [ ] National forests: tell when the Forest Service gives a trailhead or campground as closed. Its
      [map of recreation places](https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_RecreationOpportunities_01/MapServer/0)
      has that for 260 places in Michigan, and 64 hikes pass within 150 m of one. Most of the closed ones are campgrounds
      and boat landings, so this is a remark and never closes a trail.
- [x] Say before a remark written by hand ends. It goes away on its day, also when the closure behind it lasts longer. So an
      issue two weeks earlier, or later if that failed, asks a person to look again.
- [ ] Keep looking for a list of closed trails in the national forests. We know of none that may be read by a program.

**Done when** every park has been read once, no remark ends unnoticed, and every hike says either what is closed or that
nobody tells us.

## 2. Check the hikes people walk most

- [ ] 100 hikes checked by a person, with some in every region. The 100 are reached. Only Isle Royale has none. Two sources
      agree on four of its hikes, but the park is closed until April 15, and a review ends when the access changes. So they
      wait until it is open.

- [ ] Settle the 43 that need review, or say in `issues` why that is not possible yet:
  - 19 have another length than their agency states.
  - 15 are drawn differently by the agency and OpenStreetMap.
  - 11 are in pieces that do not meet.
  - 2 are drawn from a laser scan, and 2 are partly not open to everyone. A few have more than one of these.
- [ ] A page for reviews that shows both sources on one map, with what disagrees and the hikes people know best first. It
      prepares a review. Approving stays with a person.

**Done when** 100 hikes are `checked`, some in every region, and none needs review without a known reason.

## 3. Say where hunting is allowed

Many trails cross land where hunting is allowed. Only the 7 hikes in the Shiawassee refuge have a word on it, as it closes them
for a part of the fall. The others should have it in time for the fall of 2027.

- [ ] State parks and recreation areas: the DNR's
      [map of hunting in its parks](https://services3.arcgis.com/Jdnp1TjADvSDxMAX/arcgis/rest/services/DNRBoundariesParksHuntableLandsOPENDATA/FeatureServer/2)
      gives 184 areas in 109 parks as open, closed or restricted. 564 hikes run through them, 359 of these through an open
      area and 45 through a restricted one. Read its terms first, as for every source.
- [ ] State game and wildlife areas: 142 hikes touch the land on the DNR's
      [map of them](https://services3.arcgis.com/Jdnp1TjADvSDxMAX/arcgis/rest/services/DNRWILDLandsOPENDATA/FeatureServer/1).
- [ ] State and national forests: find a source that can be cited.
- [ ] The dates of the seasons, each year, with a source. michigan.gov refuses automated requests, so a person has to open
      the page.

**Done when** each hike on land of the state or a national forest says that hunting is allowed, that it is not, or that we
do not know, and the dates are those of the current year.

## 4. Make it easier to choose a hike

- [ ] **A walk in every network.** 1,420 hikes are networks, which says how much trail there is and not where to go. Suggest
      one walk in each, by code, and let a person check the best ones. That also gives them a climb, which a network cannot
      have. The first 27 loops were made one by one. A suggested walk never uses a closed part.
- [ ] **Surface.** Use OpenStreetMap where the agency says nothing. In December 2026 it had the surface of about 23% of paths
      and tracks, and of 59% of footways with a name. Keep it for each part of a trail, not one value for all of it.
- [ ] **Dogs.** Fill the field `dogs` where both readings of a park's page agree, now that 154 hikes have it as a remark.
      Rules for a part of a park stay a remark.
- [ ] **Passes and fees.** Say what each one is for, such as the car, the person or the snowmobile. 47 hikes are near a
      place whose fees the Forest Service states.
- [ ] **Parking** for the 1,211 hikes without it, or a remark that none is mapped.

New fields are added beside the old ones, so that no app breaks. A field that gets a new meaning is announced first.

**Done when** every network has a suggested walk or a reason why not, and surface is known for at least half of the hikes.

## 5. List a trail once

- [ ] Long trails are cut at the borders of regions. The North Country Trail is listed in 8 regions and the Iron Belle
      Trail in 9. Give their parts a common name for the whole, so that an app can show one trail. The ids stay as they are:
      a published id never changes or vanishes.
- [ ] Join a trail to its own side where its end meets it. The nature trails at Jewell Lake and Horseshoe Lake are such
      lollipops, but are listed as `one_way` and `near_loop`.

**Done when** an app can show each long trail as one, from the data alone.

## 6. Make it easier to look after

- [ ] One issue about changed data that updates itself. Now each change opens another one: 27 in four days, and none was
      ever closed.
- [ ] Publish what is covered and what is missing, for each county and each source.
- [ ] Smaller packs. Saginaw Bay and the Thumb has 208 MB and Southeast Michigan 195 MB. Less detail is fine as long as the
      map still reads well on a phone.
- [ ] Raise Pillow when its fixed version is out ([#21](https://github.com/esaueng/trailgood-data/issues/21)).

**Done when** a week without changes asks nothing of anybody.

## 7. Later

- **Corrections from hikers.** The build can read them, as [a kind of source of their own](README.md#lines-that-hikers-sent), so that they never
  look official. None is in the data yet: a person draws, files and reviews each one. Everybody else can
  [open an issue](https://github.com/esaueng/trailgood-data/issues/new).
- **Neighboring states.** First each reader has to work for a kind of source and not only for Michigan. A state opens when
  it has a source for closures, or says clearly that it has none.

## Look again

| When | What |
|---|---|
| By June 30, 2027 | The closed nature trails at Stony Creek, and the logging notes on High Country, Shingle Mill and Shore to Shore |
| 2027 | Old Growth Cedars on South Manitou Island: the National Park Service expects the dock to reopen |
| September 28, 2027 | The end of the closure at Iargo Springs, and the hikes that start there |
| Fall 2027 | The Forest Service's work on the stairs along the Black River |
| By December 31, 2027 | The closed bridge on the Lake Mary Plains Pathway, and the logging notes on Pine Valley |
| When it is mapped | The new boardwalk at the Upper Tahquamenon Falls |

## Only a person can do these

- Approve a hike, and decide what an issue asks.
- Open the pages of michigan.gov and fs.usda.gov, which refuse automated requests.
- Correct OpenStreetMap. We propose a fix, and no script makes it.
- Walk a trail and look.

## What stays as it is

- No fact without a source. Where there is none, the data says `unknown`.
- Nothing from AllTrails, Google Maps or other closed sources. No line, map or text from sources whose terms are missing or
  unclear, and only single facts from them, in our own words with a link. [SOURCES.md](SOURCES.md) lists them.
- What an AI reads never counts by itself. Code looks for each quote on its page, and an AI never says that a trail is closed.
- AI may cost $100 a month at most. Good information comes before saving money, within that.
- No check is loosened to make a hike pass.
