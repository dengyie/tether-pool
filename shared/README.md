# Shared Python helpers

`mango_shared` contains dependency-free vocabulary shared by pool and share.
Phase 1 copies the region alias behavior without changing either service. Phase
3 switches both services to these imports. `health_map.py` is reserved for
Phase 4 diagnostic terminology and does not replace either service's state
machine.

The health map is deliberately one-way diagnostic vocabulary:

- share `alive`, `suspect`, `dead`, `unmanaged` map to pool `healthy`,
  `degraded`, `dead`, `disabled`;
- pool `healthy`, `degraded`, `half_open`, `dead`, `disabled`, `unprobed` map
  to share `alive`, `suspect`, `suspect`, `dead`, `unmanaged`, `unmanaged`.

Unknown states raise `ValueError` by default. Callers that need a soft display
path may pass an explicit `default=` value. These mappings do not alter either
service's probe or transition logic.
