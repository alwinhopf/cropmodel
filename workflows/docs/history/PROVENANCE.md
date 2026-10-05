# Provenance

Migration snapshot:

| Source | Revision |
|---|---|
| alwinhopf/dssatengine | 24a7fb5fca9f28d985c70245e7cdbc02e58100dc |
| alwinhopf/dssatcalibrator | 9701f08ee77b38097675adbef875b93c08f92219 |
| alwinhopf/cropmodelcalibrator, reviewed counterpart | 39e7fd6ed75f7584e6ccb1ca844890639b45fe40 |
| alwinhopf/dssatutils | 8f258750b438050f62e8fefbbed6156a7ad16f6c |
| DSSAT/dssat-csm-os | d6556cca9f926c40eddffd9adcf77e970db7511b |
| DSSAT/dssat-csm-data | 6f83f1f0197c3e0afee5467a2a4a77249e27a6de |
| APSIMInitiative/ApsimX, expanded wheat resource | 678c05afdca2c120011a1d224f369710537dcc15 |

APSIM executable: official `apsiminitiative/apsimng` image, APSIM 2026.9.8108.0, built 2026-09-04. Exact layer/config hashes are in `scripts/apsim-image-lock.json`. The runtime is fetched, not committed. [Official Docker project](https://github.com/APSIMInitiative/APSIM.Docker).

The Wheat example and Dalby meteorology were obtained from [APSIMInitiative/ApsimX](https://github.com/APSIMInitiative/ApsimX). Original Wheat.apsimx blob: `26039f780c522b702c8beea0ffa8e61b4763dcf0`. Meteorology source path: `Examples/WeatherFiles/AU_Dalby.met`; the supplied subset retains the original source header. The example has modified dates, explicit report aliases, expanded wheat parameter nodes, and staged relative weather. File checksums are recorded in `input-checksums.json`.

APSIM inputs and third-party resources retain their upstream terms. The migration packages' own license does not relicense APSIM binaries, crop resources, or weather data. Consult the upstream project's license and distribution terms for your use.

DSSAT test binary: existing user workspace Linux executable reporting 4.8.5.017 prerelease. SHA256 `58864b80adde7e10d50065fff29bdfb6a48af7836ce23bf0a2cf83d653eb4d85`. Compiler/build provenance was unavailable. It was used only for regression verification and is not redistributed.

## Apple Silicon source build, 5 October 2026

Local native validation uses official ApsimX revision
`074d15f51889a386d3667acfed184d03e4e8f65f`, built without model-source edits using
.NET SDK 8.0.425 for osx-arm64/AnyCPU. This is a separate engine from the pinned
Linux image above. `scripts/apsim-macos-arm64-lock.json` records both source and SDK
archive checksums; the generated engine provenance records compiler arguments and
`Models.dll` SHA-256. Source builds report version `0.0.0.0`, so that string alone
is insufficient provenance. See [the local validation report](LOCAL_VALIDATION_20261005.md).
