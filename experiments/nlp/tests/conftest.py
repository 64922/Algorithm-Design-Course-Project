import sys
from pathlib import Path

NL_DIR = Path(__file__).resolve().parents[1]
if str(NL_DIR) not in sys.path:
    sys.path.insert(0, str(NL_DIR))
