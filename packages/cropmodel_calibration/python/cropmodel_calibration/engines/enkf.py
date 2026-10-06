import logging
import numpy as np

logger = logging.getLogger(__name__)

class EnsembleKalmanFilter:
    """Ensemble Kalman Filter (EnKF) — UNCOUPLED PROTOTYPE.

    This implements the stochastic-EnKF *update* math for an ensemble of model
    states when a new observation arrives. The linear algebra below is correct in
    isolation, but it is **not coupled to DSSAT**: there is no forecast step that
    runs DSSAT between updates, and an updated state is never re-injected into a
    running simulation (DSSAT-CSM has no clean state-restart hook). As wired today
    the orchestrator feeds it a *synthetic* ensemble, so the result is illustrative
    only. The orchestrator therefore refuses to run this mode unless
    ``assimilation.allow_uncoupled: true`` is set. For a coupled in-season workflow
    use ``mode: recalibration`` (see :class:`..recalibration.InSeasonRecalibrator`).
    """
    
    def __init__(self, cfg: dict):
        self.cfg = cfg
        enkf_cfg = cfg.get("assimilation", {}).get("enkf", {})
        self.n_ensemble = enkf_cfg.get("n_ensemble", 50)
        self.inflation = float(enkf_cfg.get("inflation", 1.05))
        self.state_vars = enkf_cfg.get("state_variables", ["LAID", "CWAD"])
        if not np.isfinite(self.inflation) or self.inflation <= 0:
            raise ValueError("EnKF inflation must be finite and positive")
        if not self.state_vars or len(set(self.state_vars)) != len(self.state_vars):
            raise ValueError("EnKF state_variables must be nonempty and unique")
        self.rng = np.random.default_rng(cfg.get("calibrator", {}).get("seed", 42))
        
    def assimilate(self, ensemble_states: np.ndarray, obs_var: str, obs_value: float, obs_sigma: float) -> np.ndarray:
        """Run one EnKF update step.
        
        Parameters
        ----------
        ensemble_states : np.ndarray of shape (n_ensemble, n_state_vars)
            The forecast ensemble states before update.
        obs_var : str
            The name of the variable observed.
        obs_value : float
            The observed value.
        obs_sigma : float
            Standard deviation of the observation error.
            
        Returns
        -------
        updated_states : np.ndarray of shape (n_ensemble, n_state_vars)
            The updated ensemble states.
        """
        ensemble_states = np.asarray(ensemble_states, dtype=float)
        if (ensemble_states.ndim != 2 or ensemble_states.shape[0] < 2 or
                ensemble_states.shape[1] != len(self.state_vars) or
                not np.isfinite(ensemble_states).all()):
            raise ValueError("EnKF requires at least two finite ensemble rows and one column per state variable")
        if obs_var not in self.state_vars:
            logger.warning(f"Observed variable {obs_var} not in EnKF state variables: {self.state_vars}")
            return ensemble_states
            
        obs_value, obs_sigma = float(obs_value), float(obs_sigma)
        if not np.isfinite(obs_value) or not np.isfinite(obs_sigma) or obs_sigma < 0:
            raise ValueError("EnKF observation must be finite and sigma finite and nonnegative")
        obs_var_idx = self.state_vars.index(obs_var)
        n = ensemble_states.shape[0]
        
        x_mean = ensemble_states.mean(axis=0)
        X = ensemble_states - x_mean
        
        X *= self.inflation
        
        # Inflate the forecast ensemble itself, and use the same sample
        # covariance in both the gain numerator and innovation denominator.
        forecast = x_mean + X
        H_x = forecast[:, obs_var_idx]
        
        HP = X[:, obs_var_idx]
        HPHt = np.dot(HP, HP) / (n - 1) + (obs_sigma ** 2)
        if HPHt == 0:
            logger.warning("Innovation covariance HPHt is zero. Skipping EnKF update.")
            return ensemble_states
            
        K = (X.T @ HP) / ((n - 1) * HPHt)
        
        obs_perturbed = obs_value + obs_sigma * self.rng.standard_normal(n)
        
        innovation = obs_perturbed - H_x
        updated_states = forecast + np.outer(innovation, K)
        
        logger.info(f"EnKF update for {obs_var}: obs = {obs_value}, mean before = {x_mean[obs_var_idx]:.3f}, mean after = {updated_states.mean(axis=0)[obs_var_idx]:.3f}")
        return updated_states
