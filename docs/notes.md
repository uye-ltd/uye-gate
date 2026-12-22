# Notes

## Build Backend

`uv_build` loads the `app` package from `src/`:

```toml
[tool.uv.build-backend]
module-name = "app"
module-root = "src"
```

The wheel includes `py.typed`, so type checkers use the package's inline annotations.

## structlog Integration

`app.core.logging.configure_logging()` connects [structlog](https://www.structlog.org/) to stdlib logging through `ProcessorFormatter`:

- Application and library modules use stdlib loggers or structlog; their records share one stdout handler.
- Logs are JSON lines, or colourised `ConsoleRenderer` output with `APP_LOG_FORMAT=console` (the default in development).
- Timestamps are ISO 8601 in UTC; the level and logger name are added to every event.
- When tracing is active, `trace_id` and `span_id` of the current OpenTelemetry span are added.
- `structlog.contextvars` fields are merged into every event; the request middleware binds the request ID this way.
- Uvicorn's loggers propagate to the root handler, and its access log is silenced because `RequestMiddleware` writes the access log.

Lifespan calls `configure_logging()`, which replaces the root handlers.

## Documentation Toolchain

The site is built with [ProperDocs](https://properdocs.org/), a maintained continuation of MkDocs 1.x that reads the same configuration (`properdocs.yml`) and runs MkDocs themes and plugins unchanged. MkDocs 2.0 drops the plugin and theme system, and Material for MkDocs requires `mkdocs<2`, so the `mkdocs` package stays on 1.x as a library dependency of the plugins. Running `properdocs` instead of `mkdocs` also avoids the MkDocs 2.0 warnings printed by Material and the plugins.

[Zensical](https://zensical.org/), the successor to Material for MkDocs, does not support `mkdocs-gen-files` yet; the API reference and configuration pages depend on it.

## Commitizen & Versioning

[Commitizen](https://commitizen-tools.github.io/commitizen/) reads Conventional Commit messages to select the next version and update `CHANGELOG.md`. Its settings are in `pyproject.toml`:

```toml
version_provider = "uv"
update_changelog_on_bump = true
major_version_zero = true
```

The `commit-msg` hook checks Conventional Commit format. Versions and tags are informational: releases follow `main` (see [deployment](deployment.md)).
