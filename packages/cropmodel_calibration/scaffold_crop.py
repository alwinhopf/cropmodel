"""Reference the canonical crop scaffold command-line script."""
from pathlib import Path
import runpy
if __name__ == '__main__':
    runpy.run_path(str(Path(__file__).resolve().parents[1] / 'cropmodel_calibration/scaffold_crop.py'), run_name='__main__')
