# Backend configuration files

Mounted read-only at `/config` in the backend container.

- `tools.json`: the tools file read when `TOOLS_ENABLED=true` (connectors,
  per-agent permissions, approval overrides). Start from the example:

  ```bash
  cp backend/tools.example.json infrastructure/compose/config/tools.json
  ```

  It is not committed (`.gitignore`). It holds no secrets: connectors name the
  environment variable of their credentials, set in `../connectors.env`.

See "Tools and integrations" in `backend/README.md` for the file format.
