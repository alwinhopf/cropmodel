# Shared contract with tests/test_cache_location.py: caches belong to a location.
iowa <- list(ids = c("00000001", "00000002"), lats = c(42.0, 42.1027), lons = c(-93.6, -93.7372))
georgia <- list(ids = c("00000001", "00000002"), lats = c(31.5, 31.6), lons = c(-84.2, -84.3))
key_of <- function(points) do.call(cropmodeldata::point_set_key, points)

write_cache <- function(root, name, kind, points, text = NULL) {
  weather <- kind == "weather"
  folder <- file.path(root, paste0(name, if (weather) "" else "_individual_SOL"))
  dir.create(folder, recursive = TRUE, showWarnings = FALSE)
  for (i in seq_along(points$ids)) {
    lines <- if (!is.null(text)) text else if (weather) c(
      "$WEATHER DATA: test", "@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT",
      sprintf("  NASA %8.4f %9.4f   -99  10.0  15.0   2.0   2.0", points$lats[i], points$lons[i]))
    else c("*SOILS: test", "", "*00000001  SSURGO  SIL  200 test",
           "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
           sprintf(" 00000001    USA         %8.3f %8.3f test", points$lats[i], points$lons[i]))
    writeLines(lines, file.path(folder, paste0(points$ids[i], if (weather) ".WTH" else ".SOL")))
  }
}

resolve <- function(root, kind, points, ...)
  cropmodeldata::resolve_input_cache_name(root, "demo_1km_SRC", kind,
                                          points$ids, points$lats, points$lons, ...)

test_that("point set key depends on IDs and coordinates only", {
  key <- cropmodeldata::point_set_key(c("00000002", "00000001"), c(31.5, 42.0), c(-84.2, -93.6))
  expect_equal(key, "g0f2463e7e172321") # The Python test asserts the same value.
  expect_equal(key, cropmodeldata::point_set_key(c("00000001", "00000002"), c(42.0, 31.5), c(-93.6, -84.2)))
  expect_false(key == cropmodeldata::point_set_key(c("00000001", "00000002"), c(42.00001, 31.5), c(-93.6, -84.2)))
  expect_false(key == cropmodeldata::point_set_key(c("00000001", "00000003"), c(42.0, 31.5), c(-93.6, -84.2)))
  expect_equal(cropmodeldata::point_set_key("a", -0.0000001, 0), "gbcd8286fc78a930")
})

test_that("invalid point sets are rejected", {
  expect_error(cropmodeldata::point_set_key(character(), numeric(), numeric()))
  expect_error(cropmodeldata::point_set_key("1", c(1, 2), 1))
  expect_error(cropmodeldata::point_set_key(c("1", "1"), c(1, 2), c(1, 2)))
  expect_error(cropmodeldata::point_set_key("1", NaN, 1))
  expect_error(cropmodeldata::point_set_key("1", 91, 1))
})

for (kind in c("weather", "soil")) local({
  kind <- kind
  test_that(paste("areas with equal IDs get separate caches:", kind), {
    root <- tempfile(); dir.create(root)
    # Nothing is downloaded yet: the claim alone keeps simultaneous runs apart.
    for (attempt in 1:2) {
      expect_equal(resolve(root, kind, iowa), "demo_1km_SRC")
      expect_equal(suppressMessages(resolve(root, kind, georgia)), paste0("demo_1km_SRC_", key_of(georgia)))
    }
  })

  test_that(paste("claimed cache with station coordinates is kept:", kind), {
    root <- tempfile(); dir.create(root)
    expect_equal(resolve(root, kind, iowa), "demo_1km_SRC")
    write_cache(root, "demo_1km_SRC", kind, list(ids = iowa$ids, lats = c(42.2, 42.2), lons = c(-93.8, -93.8)))
    expect_equal(resolve(root, kind, iowa), "demo_1km_SRC")
    expect_equal(suppressMessages(resolve(root, kind, georgia)), paste0("demo_1km_SRC_", key_of(georgia)))
  })

  test_that(paste("a move within the coordinate tolerance keeps the cache:", kind), {
    # About 0.0005 degrees (55 m), because .SOL files store three decimals.
    root <- tempfile(); dir.create(root)
    write_cache(root, "demo_1km_SRC", kind, iowa)
    near <- far <- iowa
    near$lats[1] <- iowa$lats[1] + 0.0004; far$lats[1] <- iowa$lats[1] + 0.0006
    expect_equal(resolve(root, kind, near), "demo_1km_SRC")
    expect_equal(suppressMessages(resolve(root, kind, far)), paste0("demo_1km_SRC_", key_of(far)))
  })

  test_that(paste("a point without a file is compared with the record:", kind), {
    root <- tempfile(); dir.create(root)
    moved <- iowa; moved$lats[2] <- iowa$lats[2] + 0.003
    expect_equal(resolve(root, kind, iowa), "demo_1km_SRC")
    # The second point failed or is excluded, so it has no file.
    write_cache(root, "demo_1km_SRC", kind, lapply(iowa, `[`, 1))
    expect_error(resolve(root, kind, moved, refreshable = FALSE),
                 "point 00000002 was at 42.1027, -93.7372", fixed = TRUE)
    keyed <- paste0("demo_1km_SRC_", key_of(moved))
    expect_equal(suppressMessages(resolve(root, kind, moved)), keyed)
    for (refreshable in c(TRUE, FALSE))
      expect_equal(resolve(root, kind, iowa, refreshable = refreshable), "demo_1km_SRC")
    write_cache(root, keyed, kind, moved)
    expect_equal(suppressMessages(resolve(root, kind, moved, refreshable = FALSE)), keyed)
  })

  test_that(paste("a larger set shares the cache and records its points:", kind), {
    root <- tempfile(); dir.create(root)
    expect_equal(resolve(root, kind, iowa), "demo_1km_SRC")
    write_cache(root, "demo_1km_SRC", kind, iowa)
    larger <- list(ids = c(iowa$ids, "00000003"), lats = c(iowa$lats, 42.3), lons = c(iowa$lons, -93.9))
    moved <- larger; moved$lats[3] <- 42.31
    expect_equal(resolve(root, kind, larger), "demo_1km_SRC")
    expect_equal(suppressMessages(resolve(root, kind, moved)), paste0("demo_1km_SRC_", key_of(moved)))
    # The file of a relocated or station source may state another position.
    write_cache(root, "demo_1km_SRC", kind, list(ids = "00000003", lats = 42.4, lons = -93.8))
    expect_equal(resolve(root, kind, larger), "demo_1km_SRC")
    expect_equal(resolve(root, kind, iowa), "demo_1km_SRC")
  })

  test_that(paste("older cache is reused for its own location only:", kind), {
    root <- tempfile(); dir.create(root)
    write_cache(root, "demo_1km_SRC", kind, iowa)
    expect_equal(resolve(root, kind, iowa), "demo_1km_SRC")
    expect_equal(resolve(root, kind, iowa, refreshable = FALSE), "demo_1km_SRC")
    keyed <- paste0("demo_1km_SRC_", key_of(georgia))
    expect_message(name <- resolve(root, kind, georgia), "Not using")
    expect_equal(name, keyed)
    expect_error(resolve(root, kind, georgia, refreshable = FALSE), "another location")
    write_cache(root, keyed, kind, georgia)
    expect_equal(suppressMessages(resolve(root, kind, georgia, refreshable = FALSE)), keyed)
  })
})

test_that("exclusion list of other points is not inherited", {
  root <- tempfile(); dir.create(root)
  writeLines('{"00000001": "water"}', file.path(root, "demo_1km_SRC_unresolvable.json"))
  expect_equal(suppressMessages(resolve(root, "soil", iowa)), paste0("demo_1km_SRC_", key_of(iowa)))
})

test_that("disabled download claims nothing", {
  root <- tempfile(); dir.create(root)
  expect_equal(resolve(root, "soil", iowa, refreshable = FALSE), "demo_1km_SRC")
  expect_length(list.files(root), 0L)
})

test_that("the record is the hashed text", {
  root <- tempfile(); dir.create(root)
  resolve(root, "soil", iowa)
  record <- list.files(file.path(root, "demo_1km_SRC_individual_SOL.points"), "[.]tsv$", full.names = TRUE)
  expect_equal(basename(record), paste0(key_of(iowa), ".tsv"))
  # The Python test asserts the same bytes, so each language reads the other's record.
  expect_equal(readChar(record, 200, useBytes = TRUE),
               "point-set-v1\n00000001\t42000000\t-93600000\n00000002\t42102700\t-93737200\n")
})

test_that("older cache with missing files is kept and recorded", {
  root <- tempfile(); dir.create(root)
  write_cache(root, "demo_1km_SRC", "soil", lapply(iowa, `[`, 1))
  expect_message(name <- resolve(root, "soil", iowa), "has no file for 1 of 2 points")
  expect_equal(name, "demo_1km_SRC")
  expect_no_message(name <- resolve(root, "soil", iowa))
  expect_equal(name, "demo_1km_SRC")
  moved <- iowa; moved$lats[2] <- iowa$lats[2] + 0.003
  expect_equal(suppressMessages(resolve(root, "soil", moved)), paste0("demo_1km_SRC_", key_of(moved)))
})

test_that("one foreign file disqualifies an older cache", {
  root <- tempfile(); dir.create(root)
  write_cache(root, "demo_1km_SRC", "weather", iowa)
  mixed <- list(ids = iowa$ids, lats = c(42.0, 31.6), lons = c(-93.6, -84.3))
  expect_equal(suppressMessages(resolve(root, "weather", mixed)), paste0("demo_1km_SRC_", key_of(mixed)))
})

test_that("older cache without coordinates is rebuilt or warned about", {
  root <- tempfile(); dir.create(root)
  write_cache(root, "demo_1km_SRC", "weather", iowa, c("@ INSI  LAT  LONG", "  ABCD  -99  -99"))
  expect_false(suppressMessages(resolve(root, "weather", iowa)) == "demo_1km_SRC")
  expect_warning(name <- resolve(root, "weather", iowa, refreshable = FALSE), "could not be checked")
  expect_equal(name, "demo_1km_SRC")
})

test_that("explicit identity keeps the name and warns about other coordinates", {
  root <- tempfile(); dir.create(root)
  write_cache(root, "demo_1km_SRC", "weather", iowa)
  expect_silent(name <- resolve(root, "weather", iowa, cache_identity = "mine"))
  expect_equal(name, "demo_1km_SRC")
  expect_warning(name <- resolve(root, "weather", georgia, cache_identity = "mine"), "another location")
  expect_equal(name, "demo_1km_SRC")
})
