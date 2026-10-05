import dataclasses
import json
import math
from pathlib import Path

def clean(value):
    if dataclasses.is_dataclass(value): return clean(dataclasses.asdict(value))
    if isinstance(value, Path): return str(value)
    if hasattr(value, 'isoformat'): return value.isoformat()
    if hasattr(value, 'to_dict'):
        return clean(value.to_dict(orient='records') if getattr(value, 'ndim', 1) == 2 else value.to_dict())
    if hasattr(value, 'tolist'): return clean(value.tolist())
    if hasattr(value, 'item'): return clean(value.item())
    if isinstance(value,float) and not math.isfinite(value):
        return {'__nonfinite__': 'inf' if value>0 else '-inf' if value<0 else 'nan'}
    if isinstance(value,dict):return {k:clean(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [clean(v) for v in value]
    return value
