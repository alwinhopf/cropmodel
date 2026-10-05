"""Canonical crop-model platform names."""
def model_platform(cfg):
    raw = str((cfg.get("model") or {}).get("platform", cfg.get("platform", "dssat")))
    value = raw.lower().replace("-", "_")
    return {"dssat_csm": "dssat", "apsim": "apsim_ng", "apsimx": "apsim_ng",
            "apsim_next_generation": "apsim_ng", "apsim_nextgen": "apsim_ng"}.get(value, value)
