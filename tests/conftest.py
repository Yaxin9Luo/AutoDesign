"""pytest session setup.

Tests import harness scripts straight from the tracked `agent_skills/` and
`scripts/` trees. Bytecode caches written there make the skill validator
(`scripts/validate_agent_skills.py`) and the skill-tree fingerprint tests fail,
so no test session writes them.
"""

import sys

sys.dont_write_bytecode = True
