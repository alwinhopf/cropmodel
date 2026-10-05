"""Fixed-width DSSAT writers owned by cropmodel_runtime."""
from cropmodel_runtime import genotype as _writers
from cropmodel_runtime.genotype import *
def __getattr__(name):
    return getattr(_writers, name)
def __dir__():
    return dir(_writers)
