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
