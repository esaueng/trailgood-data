import json

import pytest

from trailgood import changes


def hike(status="no_closure_listed", miles=5.0, digest="a", notes=(), name="Pine Loop"):
    access = {"status": status, "closed_miles": 0.0, "reasons": [], "notes": list(notes), "as_of": "2026-12-26T00:00:00"}
    return {"id": "pine", "name": name, "trail_miles": miles, "digest": digest, "access": access}


def data(*hikes, listed=100):
    return {"hikes": list(hikes), "listed": {"dnr_closures": listed}}


def closures(*sections):
    return {
        "features": [
            {"properties": {"hike": "pine", "kind": k, "status": s, "miles": 0.3}, "geometry": {"coordinates": c}}
            for k, s, c in sections
        ]
    }


NONE = closures()


def test_reading_the_same_closures_again_is_not_a_change():
    later = hike()
    later["access"]["as_of"] = "2026-12-27T00:00:00"
    assert changes.compare(data(hike()), data(later), NONE, NONE) == ("", None)


def test_a_new_moved_or_lifted_closure_is_reported():
    here, there = ("closed", "Closed", [1, 2]), ("closed", "Closed", [3, 4])
    same = data(hike("partly_closed"))
    text, _ = changes.compare(data(hike()), same, NONE, closures(here))
    assert "`no_closure_listed` → `partly_closed`" in text and "newly listed: closed, 0.3 mi" in text
    text, _ = changes.compare(same, data(hike("partly_closed", digest="b")), closures(here), closures(there))
    assert "newly listed" in text and "no longer listed" in text and "Routes" not in text
    text, _ = changes.compare(same, data(hike()), closures(here), NONE)
    assert "no longer listed" in text


def test_a_changed_route_is_reported():
    assert "trail_miles: `5.0` → `6.0`" in changes.compare(data(hike()), data(hike(miles=6.0)), NONE, NONE)[0]
    assert "drawn differently" in changes.compare(data(hike()), data(hike(digest="b")), NONE, NONE)[0]
    assert "removed" in changes.compare(data(hike()), data(), NONE, NONE)[0]
    text, _ = changes.compare(data(hike()), data(hike() | {"may_be_private": "Nobody knows"}), NONE, NONE)
    assert "may_be_private: `null` → `Nobody knows`" in text
    assert "Routes" not in changes.compare(data(hike()), data(hike() | {"may_be_private": None}), NONE, NONE)[0]


@pytest.mark.parametrize(("now", "held"), [(100, False), (50, False), (49, True), (0, True)])
def test_a_sudden_drop_in_closures_is_not_published(now, held):
    text, hold = changes.compare(data(hike()), data(hike(), listed=now), NONE, NONE)
    assert bool(hold) == held


def test_source_text_cannot_mention_or_format():
    text, _ = changes.compare(data(hike()), data(hike(notes=["see `x` @someone\n# Title"])), NONE, NONE)
    line = next(part for part in text.splitlines() if "@someone" in part)
    assert line.endswith("""→ `["see 'x' @someone\\n# Title"]`""")
    assert line.count("`") == 4


def test_a_new_official_trail_is_reported_once():
    new = {**data(hike()), "unassigned": ["DNR: Elk Run"]}
    assert "`DNR: Elk Run`" in changes.compare(data(hike()), new, NONE, NONE)[0]
    assert changes.compare(new, new, NONE, NONE) == ("", None)


@pytest.mark.parametrize("left", ["hikes.json", "closures.geojson"])
def test_half_replaced_files_do_not_stop_the_next_run(tmp_path, capsys, left):
    old, new, report = tmp_path / "old", tmp_path / "new", tmp_path / "changes.md"
    (old / "r").mkdir(parents=True), (new / "r").mkdir(parents=True)
    for name, content in (("hikes.json", data(hike())), ("closures.geojson", NONE)):
        (new / "r" / name).write_text(json.dumps(content))
        if name == left:
            (old / "r" / name).write_text(json.dumps(content))
    changes.main(old, new, report)
    assert capsys.readouterr().out == "changed=true\nhold=false\n"
    assert "incomplete" in report.read_text()


def test_the_report_and_what_the_workflow_reads(tmp_path, capsys):
    old, new, report = tmp_path / "old", tmp_path / "new", tmp_path / "changes.md"

    def write(folder, content, region="r"):
        folder = folder / region
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "hikes.json").write_text(json.dumps(content))
        (folder / "closures.geojson").write_text(json.dumps(NONE))

    write(new, data(hike(), listed=10))
    changes.main(old, new, report)  # nothing published yet
    assert capsys.readouterr().out == "changed=false\nhold=false\n"
    write(old, data(hike()))
    changes.main(old, new, report)
    assert capsys.readouterr().out == "changed=false\nhold=true\n"
    assert report.read_text().startswith("**Not published.**")
    # Another region changes too, and one is new.
    write(new, data(hike()))
    write(old, data(hike()), "s")
    write(new, data(hike(miles=6.0)), "s")
    write(new, data(hike()), "t")
    changes.main(old, new, report)
    assert capsys.readouterr().out == "changed=true\nhold=false\n"
    assert report.read_text().startswith("# s\n") and "# r" not in report.read_text() and "# t" not in report.read_text()
    with pytest.raises(SystemExit, match="no region"):
        changes.main(old, tmp_path, report)


def test_a_copy_that_gets_too_old_is_reported_until_that_is_published(tmp_path, capsys):
    old, new, report = tmp_path / "old", tmp_path / "new", tmp_path / "changes.md"

    def said(before, now, listed=100):
        for folder, day in ((old, before), (new, now)):
            dates = {"dnr_closures": f"2026-12-{day}T09:30:00+00:00", "usfs_trails": "2026-12-05T17:30:00+00:00"}
            content = data(hike(), listed=listed if folder == new else 100) | {"retrieved": dates}
            for region in "rs":
                (folder / region).mkdir(parents=True, exist_ok=True)
                (folder / region / "hikes.json").write_text(json.dumps(content))
                (folder / region / "closures.geojson").write_text(json.dumps(NONE))
        changes.main(old, new, report)
        assert capsys.readouterr().out == f"changed={str(bool(report.read_text())).lower()}\nhold={str(listed < 50).lower()}\n"
        return report.read_text()

    assert said(14, 15) == ""  # a week is usual
    assert said(15, 16) == "# Old copies\n\n- `usfs_trails` could not be read since 2026-12-05\n\n"
    assert said(16, 17) == ""
    # Nothing is published during a hold. Each of its issues says it, as a person can publish any of them by hand.
    assert all("Old copies" in said(15, day, listed=10) for day in (16, 17))


def test_closures_that_are_missing_with_their_source_are_not_called_open(tmp_path, capsys):
    old, new, report = tmp_path / "old", tmp_path / "new", tmp_path / "changes.md"
    read = {"dnr_closures": "2026-12-28T09:30:00+00:00", "nps_isro": "2026-12-28T09:30:00+00:00"}
    for folder, dates, status in ((old, read, "closed"), (new, {"dnr_closures": read["dnr_closures"]}, "unknown")):
        (folder / "r").mkdir(parents=True)
        (folder / "r" / "hikes.json").write_text(json.dumps(data(hike(status)) | {"retrieved": dates}))
        (folder / "r" / "closures.geojson").write_text(json.dumps(NONE))
    changes.main(old, new, report)
    assert "`closed` → `unknown`" in report.read_text()
    assert "- `nps_isro` could not be read, and there is no copy of it. Its closures are missing\n" in report.read_text()
