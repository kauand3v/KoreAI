# Prototypes

Experimental code from before the Phase 1 consolidation. Nothing here is
imported by `backend/` or covered by CI. It is kept for reference while the
corresponding roadmap phases are implemented in the consolidated structure.

See "Development Status" in the root README for the state of each prototype
and where it is expected to go.

- `kore-ai/`: Python, Go and TypeScript prototypes (proxy, `.kore` policy
  parser, Guardian security modules, Go proxy and gateway types).
- `docker/`: early Docker/Redis files, superseded by `infrastructure/`.

`node_modules/` and compiled `.pyc` files that had been committed were removed
from version control; run `npm install` in `kore-ai/proxy/` to restore them.
