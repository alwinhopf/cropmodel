"""Optional model adapters for the shared calibration engine.

Adapters are installed through the ``cropmodel_calibration.adapters`` entry-point
group. DSSAT remains built in; selecting an unavailable platform fails closed.
"""
from importlib.metadata import entry_points


def model_platform(cfg):
    raw = str((cfg.get("model") or {}).get("platform", cfg.get("platform", "dssat")))
    value = raw.lower().replace("-", "_")
    return {"dssat_csm": "dssat", "apsim": "apsim_ng", "apsimx": "apsim_ng",
            "apsim_next_generation": "apsim_ng", "apsim_nextgen": "apsim_ng"}.get(value, value)


def model_adapter(cfg):
    platform = model_platform(cfg)
    if platform == "dssat":
        return None
    if platform == "apsim_ng":
        from .apsim import APSIMAdapter
        return APSIMAdapter()
    if platform == "runtime":
        from ..adapter import RuntimeAdapter
        return RuntimeAdapter()
    matches = list(entry_points(group="cropmodel_calibration.adapters", name=platform))
    if len(matches) != 1:
        raise ValueError(f"Model platform {platform!r} requires exactly one installed adapter; "
                         "install the corresponding adapter.")
    return matches[0].load()()

from .apsim import APSIMAdapter
