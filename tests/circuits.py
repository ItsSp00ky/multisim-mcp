"""Optional private circuits used by some tests. Put VCO.ms14, EGS.ms14 and Design1.ms14 in this folder to enable them."""

import os
from pathlib import Path

from mcp_multisim import parts

FOLDER = Path(os.environ.get("MCP_MULTISIM_TEST_CIRCUITS", parts.HOME / "test_circuits"))
VCO = FOLDER / "VCO.ms14"
EGS = FOLDER / "EGS.ms14"
DESIGN1 = FOLDER / "Design1.ms14"
