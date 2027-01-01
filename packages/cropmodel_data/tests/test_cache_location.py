"""Shared contract with testthat/test_cache_location.R: caches belong to a location."""
import warnings

import pytest

from cropmodel_data import point_set_key, resolve_input_cache_name

IOWA = (["00000001", "00000002"], [42.0, 42.1027], [-93.6, -93.7372])
GEORGIA = (["00000001", "00000002"], [31.5, 31.6], [-84.2, -84.3])
HEADERS = {
    "weather": ("", ".WTH", "$WEATHER DATA: test\n@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT\n"
                "  NASA {lat:8.4f} {lon:9.4f}   -99  10.0  15.0   2.0   2.0\n"),
    "soil": ("_individual_SOL", ".SOL", "*SOILS: test\n\n*00000001  SSURGO  SIL  200 test\n"
             "@SITE        COUNTRY          LAT     LONG SCS FAMILY\n"
             " 00000001    USA         {lat:8.3f} {lon:8.3f} test\n"),
}


def write_cache(root, name, kind, points, text=None):
    ending, extension, header = HEADERS[kind]
    folder = root / (name + ending)
    folder.mkdir(parents=True, exist_ok=True)
    for ident, lat, lon in zip(*points):
        (folder / (ident + extension)).write_text(text or header.format(lat=lat, lon=lon))


def resolve(root, kind, points, **options):
    return resolve_input_cache_name(root, "demo_1km_SRC", kind, *points, **options)


def test_point_set_key_depends_on_ids_and_coordinates_only():
    key = point_set_key(["00000002", "00000001"], [31.5, 42.0], [-84.2, -93.6])
    assert key == "g0f2463e7e172321"  # The R test asserts the same value.
    assert key == point_set_key(["00000001", "00000002"], [42.0, 31.5], [-93.6, -84.2])
    assert key != point_set_key(["00000001", "00000002"], [42.00001, 31.5], [-93.6, -84.2])
    assert key != point_set_key(["00000001", "00000003"], [42.0, 31.5], [-93.6, -84.2])
    assert point_set_key(["a"], [-0.0000001], [0.0]) == "gbcd8286fc78a930"


@pytest.mark.parametrize("points", [
    ([], [], []), (["1"], [1.0, 2.0], [1.0]), (["1", "1"], [1.0, 2.0], [1.0, 2.0]),
    (["1"], [float("nan")], [1.0]), (["1"], [91.0], [1.0]),
])
def test_invalid_point_sets_are_rejected(points):
    with pytest.raises(ValueError):
        point_set_key(*points)


@pytest.mark.parametrize("kind", ["weather", "soil"])
def test_areas_with_equal_ids_get_separate_caches(tmp_path, kind):
    # Nothing is downloaded yet: the claim alone keeps simultaneous runs apart.
    for _ in range(2):
        assert resolve(tmp_path, kind, IOWA) == "demo_1km_SRC"
        assert resolve(tmp_path, kind, GEORGIA) == "demo_1km_SRC_" + point_set_key(*GEORGIA)


@pytest.mark.parametrize("kind", ["weather", "soil"])
def test_claimed_cache_with_station_coordinates_is_kept(tmp_path, kind):
    assert resolve(tmp_path, kind, IOWA) == "demo_1km_SRC"
    write_cache(tmp_path, "demo_1km_SRC", kind, (IOWA[0], [42.2, 42.2], [-93.8, -93.8]))
    assert resolve(tmp_path, kind, IOWA) == "demo_1km_SRC"
    assert resolve(tmp_path, kind, GEORGIA) == "demo_1km_SRC_" + point_set_key(*GEORGIA)


def test_exclusion_list_of_other_points_is_not_inherited(tmp_path):
    (tmp_path / "demo_1km_SRC_unresolvable.json").write_text('{"00000001": "water"}')
    assert resolve(tmp_path, "soil", IOWA) == "demo_1km_SRC_" + point_set_key(*IOWA)


def test_disabled_download_claims_nothing(tmp_path):
    assert resolve(tmp_path, "soil", IOWA, refreshable=False) == "demo_1km_SRC"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("kind", ["weather", "soil"])
def test_older_cache_is_reused_for_its_own_location_only(tmp_path, kind):
    write_cache(tmp_path, "demo_1km_SRC", kind, IOWA)
    assert resolve(tmp_path, kind, IOWA) == "demo_1km_SRC"
    assert resolve(tmp_path, kind, IOWA, refreshable=False) == "demo_1km_SRC"
    keyed = "demo_1km_SRC_" + point_set_key(*GEORGIA)
    assert resolve(tmp_path, kind, GEORGIA) == keyed
    with pytest.raises(ValueError, match="another location"):
        resolve(tmp_path, kind, GEORGIA, refreshable=False)
    write_cache(tmp_path, keyed, kind, GEORGIA)
    assert resolve(tmp_path, kind, GEORGIA, refreshable=False) == keyed


@pytest.mark.parametrize("kind", ["weather", "soil"])
def test_a_move_within_the_coordinate_tolerance_keeps_the_cache(tmp_path, kind):
    # About 0.0005 degrees (55 m), because .SOL files store three decimals.
    write_cache(tmp_path, "demo_1km_SRC", kind, IOWA)
    near, far = [(IOWA[0], [IOWA[1][0] + step, IOWA[1][1]], IOWA[2]) for step in (0.0004, 0.0006)]
    assert resolve(tmp_path, kind, near) == "demo_1km_SRC"
    assert resolve(tmp_path, kind, far) == "demo_1km_SRC_" + point_set_key(*far)


@pytest.mark.parametrize("kind", ["weather", "soil"])
def test_a_point_without_a_file_is_compared_with_the_record(tmp_path, kind):
    first = (IOWA[0], IOWA[1], IOWA[2])
    moved = (IOWA[0], [IOWA[1][0], IOWA[1][1] + 0.003], IOWA[2])
    assert resolve(tmp_path, kind, first) == "demo_1km_SRC"
    # The second point failed or is excluded, so it has no file.
    write_cache(tmp_path, "demo_1km_SRC", kind, [column[:1] for column in first])
    with pytest.raises(ValueError, match="point 00000002 was at 42.1027, -93.7372"):
        resolve(tmp_path, kind, moved, refreshable=False)
    keyed = "demo_1km_SRC_" + point_set_key(*moved)
    assert resolve(tmp_path, kind, moved) == keyed
    for options in ({}, {"refreshable": False}):
        assert resolve(tmp_path, kind, first, **options) == "demo_1km_SRC"
    write_cache(tmp_path, keyed, kind, moved)
    assert resolve(tmp_path, kind, moved, refreshable=False) == keyed


@pytest.mark.parametrize("kind", ["weather", "soil"])
def test_a_larger_set_shares_the_cache_and_records_its_points(tmp_path, kind):
    assert resolve(tmp_path, kind, IOWA) == "demo_1km_SRC"
    write_cache(tmp_path, "demo_1km_SRC", kind, IOWA)
    larger = (IOWA[0] + ["00000003"], IOWA[1] + [42.3], IOWA[2] + [-93.9])
    moved = (larger[0], IOWA[1] + [42.31], larger[2])
    assert resolve(tmp_path, kind, larger) == "demo_1km_SRC"
    assert resolve(tmp_path, kind, moved) == "demo_1km_SRC_" + point_set_key(*moved)
    # The file of a relocated or station source may state another position.
    write_cache(tmp_path, "demo_1km_SRC", kind, (["00000003"], [42.4], [-93.8]))
    assert resolve(tmp_path, kind, larger) == "demo_1km_SRC"
    assert resolve(tmp_path, kind, IOWA) == "demo_1km_SRC"


def test_the_record_is_the_hashed_text(tmp_path):
    resolve(tmp_path, "soil", IOWA)
    record, = (tmp_path / "demo_1km_SRC_individual_SOL.points").glob("*.tsv")
    assert record.name == point_set_key(*IOWA) + ".tsv"
    # The R test asserts the same bytes, so each language reads the other's record.
    assert record.read_bytes() == b"point-set-v1\n00000001\t42000000\t-93600000\n00000002\t42102700\t-93737200\n"


def test_older_cache_with_missing_files_is_kept_and_recorded(tmp_path, capsys):
    write_cache(tmp_path, "demo_1km_SRC", "soil", [column[:1] for column in IOWA])
    assert resolve(tmp_path, "soil", IOWA) == "demo_1km_SRC"
    assert "has no file for 1 of 2 points" in capsys.readouterr().out
    assert resolve(tmp_path, "soil", IOWA) == "demo_1km_SRC"
    assert "has no file" not in capsys.readouterr().out
    moved = (IOWA[0], [IOWA[1][0], IOWA[1][1] + 0.003], IOWA[2])
    assert resolve(tmp_path, "soil", moved) == "demo_1km_SRC_" + point_set_key(*moved)


def test_one_foreign_file_disqualifies_an_older_cache(tmp_path):
    write_cache(tmp_path, "demo_1km_SRC", "weather", IOWA)
    mixed = (IOWA[0], [IOWA[1][0], 31.6], [IOWA[2][0], -84.3])
    assert resolve(tmp_path, "weather", mixed) == "demo_1km_SRC_" + point_set_key(*mixed)


def test_older_cache_without_coordinates_is_rebuilt_or_warned_about(tmp_path):
    write_cache(tmp_path, "demo_1km_SRC", "weather", IOWA, text="@ INSI  LAT  LONG\n  ABCD  -99  -99\n")
    assert resolve(tmp_path, "weather", IOWA) != "demo_1km_SRC"
    with pytest.warns(UserWarning, match="could not be checked"):
        assert resolve(tmp_path, "weather", IOWA, refreshable=False) == "demo_1km_SRC"


def test_explicit_identity_keeps_the_name_and_warns_about_other_coordinates(tmp_path):
    write_cache(tmp_path, "demo_1km_SRC", "weather", IOWA)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert resolve(tmp_path, "weather", IOWA, cache_identity="mine") == "demo_1km_SRC"
    with pytest.warns(UserWarning, match="another location"):
        assert resolve(tmp_path, "weather", GEORGIA, cache_identity="mine") == "demo_1km_SRC"
