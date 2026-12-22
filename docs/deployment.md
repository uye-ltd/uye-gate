# Deployment

`infra-ansible` owns the manifest, networks and secrets on the server. The [README](https://github.com/uye-ltd/uye-gate#runtime-contract) lists what the image expects.

## Release

A push to `main` is a production release. `.github/workflows/deploy.yml` runs the checks, publishes `ghcr.io/uye-ltd/uye-gate:<commit SHA>`, signs the digest with cosign (keyless) and moves `latest` to the signed digest. The executor on the server installs an image only when

- the signature names `deploy.yml@refs/heads/main` of this repository,
- the SHA tag and `latest` are the same digest,
- the label `org.opencontainers.image.revision` is that SHA,
- the image is a single manifest (`provenance: false`, `sbom: false`).

The GHCR package must be public.

## Start and stop

The entrypoint applies migrations as the schema owner when `APP_POSTGRES_ORM__MIGRATION_DSN` is set, removes the variable and starts the service. The database must therefore respond at start; Keycloak and the backends need not. On stop, Uvicorn finishes running requests for up to 20 seconds; give the container 30.

Two processes can run at the same time, for example during a deploy.

## Roll back

Install an earlier image. Its entrypoint fails when the database has a migration that it does not know, so a revision that a previous release cannot run with needs two releases.

## Local container

```bash
cp .env.example .env
docker compose -f compose.yml -f compose.dev.yml --profile postgres up --build
```

The development stage mounts `src/` and reloads on changes.
