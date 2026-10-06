import logging
import math

logger = logging.getLogger(__name__)

class ForcingAssimilator:
    """Direct state replacement — UNCOUPLED PROTOTYPE.

    When an observation is received this forces the tracked state value to match
    (or move toward) the observed value. Like the EnKF, it is **not coupled to
    DSSAT**: the ``model_state`` dict it manipulates is never fed back into a
    running simulation, so as wired today it merely records the observed values.
    The orchestrator refuses to run this mode unless
    ``assimilation.allow_uncoupled: true`` is set; use ``mode: recalibration`` for
    the coupled in-season path.
    """
    
    def __init__(self, cfg: dict):
        self.cfg = cfg
        forcing_cfg = cfg.get("assimilation", {}).get("forcing", {})
        self.min_confidence = float(forcing_cfg.get("min_confidence", 0.8))
        self.smoothing = forcing_cfg.get("smoothing", True)
        if not math.isfinite(self.min_confidence) or not 0 <= self.min_confidence <= 1:
            raise ValueError("Forcing min_confidence must be finite and between 0 and 1")
        
    def apply(self, model_state: dict, observation: dict) -> dict:
        """Replace or adjust model state based on observation."""
        updated = model_state.copy()
        var = observation.get("variable")
        if not isinstance(var, str) or not var:
            raise ValueError("Forcing observation requires a nonempty variable name")
        try:
            val = float(observation.get("value"))
            confidence = float(observation.get("confidence", 1.0))
        except (TypeError, ValueError) as exc:
            raise ValueError("Forcing value and confidence must be numeric") from exc
        if not math.isfinite(val) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("Forcing value must be finite and confidence between 0 and 1")
        
        if confidence >= self.min_confidence:
            if self.smoothing:
                if var in updated:
                    if not math.isfinite(float(updated[var])):
                        raise ValueError("Forcing prior state must be finite")
                    updated[var] = confidence * val + (1.0 - confidence) * float(updated[var])
                else:
                    updated[var] = val
            else:
                updated[var] = val
                
            logger.info(f"Forced state {var} to {updated[var]} (obs value: {val})")
        return updated
