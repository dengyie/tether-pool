# Shared Python helpers

`mango_shared` contains dependency-free vocabulary shared by pool and share.
Phase 1 copies the region alias behavior without changing either service. Phase
3 switches both services to these imports. `health_map.py` is reserved for
Phase 4 diagnostic terminology and does not replace either service's state
machine.
