"""
# Model: Service-driven Product Stock Inventory (SPIN)
# Author: André Baumgart (BOKU/SEC), andre.baumgart@boku.ac.at
# File: Model runner
"""

from pathlib import Path
from spin import run

results = run(Path(__file__).parent)