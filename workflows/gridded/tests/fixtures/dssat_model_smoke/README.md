# One-point DSSAT model smoke fixture

This fixture is intentionally small and is committed under the workspace test
fixture exception in `AGENTS.md` section 5. It contains only the four essential
point inputs; the verified DSSAT installation supplies standard/genotype data
through its adjacent `DSSATPRO` file.

- Location: 43.102691 N, 92.937244 W (Iowa)
- Weather: NASA POWER daily data for 1992, written in DSSAT `.WTH` format
- Soil: SSURGO-derived profile formatted for DSSAT
- Experiment: `UFGA9201.MZX`, adapted to point/weather/soil ID `00000001`
- Expected DSSAT 4.8 result: `HWAM = 6292 kg/ha`, `CWAM = 15971 kg/ha`

Run explicitly on a machine with DSSAT installed:

```bash
DSSAT_EXE=/verified/path/to/dscsm048 \
  python -m pytest tests/test_dssat_model_e2e.py -v
Rscript --vanilla tests/test_dssat_model_e2e.R
```

`DSSAT_EXE` can also name the Rust version (`dssat-csm`), which gives the same yields. It
needs no `DSSATPRO` file when it is in the DSSAT folder.

The tests skip when no executable or adjacent `DSSATPRO.V48` /
`DSSATPRO.L48` is available. The weekly `real-dssat` job in `integration.yml` builds
DSSAT 4.8.6.4 from its public source and runs the Python test.

This historical binary fixture is preserved byte for byte. Its weather includes
one missing SRAD value and its soil layout predates the stricter input preflight.
The full-driver validator uses a newly rebuilt committed soil mapping and a
logged bounded-gap repair of a derived weather copy; it leaves these originals intact.
