# Private remote memory endpoint

The container serves authenticated read tools for one workspace and one configured OAuth subject. Put a TLS reverse proxy and an OAuth issuer you control in front of it. Register the remote client with that issuer. Tokens must be RS256-signed and contain the configured audience, issuer, authorized subject, a client ID, the taset.read scope and an expiry within an hour of issuance.

From the repo root, configure TASET_ISSUER, TASET_RESOURCE (the external HTTPS URL ending in /mcp), TASET_SUBJECT and TASET_ISSUER_PUBLIC_KEY (path to the issuer's public PEM). Run:

```sh
docker compose -f neo/deploy/compose.yaml up -d --build
docker compose -f neo/deploy/compose.yaml run --rm memory note "Demo" "Synthetic evidence" --share-with-agent
```

The host publishes the service on loopback port 8801. Forward /mcp and OAuth resource metadata from your HTTPS reverse proxy and preserve the public Host header. The workspace key and database live in the Docker volume. Restrict access to that volume and configure backups for the operator's deployment. Rotate the trust key by replacing the public PEM and recreating the service. Remove or revoke a source using the same workspace CLI in the container. Remote clients can read only items explicitly shared with agents.

The repo includes a local integration check using a disposable container, generated signing key, synthetic identity and temporary workspace:

```sh
docker build -t taset-neo-check neo
python neo/checks/container.py taset-neo-check
```

This check exercises container startup, unauthorized denial and authorized search through the actual HTTP transport. Public HTTPS, a customer identity provider, third-party retention, and long-term availability are deployment-specific.

## Browser access for the workspace owner

Set `TASET_OWNER_ORIGIN` to the owner's HTTPS origin. Use Docker Compose 2.24.4 or newer to launch the owner UI alongside MCP on the shared volume.

```sh
docker compose -f neo/deploy/compose.yaml -f neo/deploy/owner.yaml up -d --build
```

Configure your identity proxy to authenticate the owner, strip any incoming `X-Forwarded-Access-Token`, and set that header on every upstream request using a signed token for the owner origin with scope `taset.owner`. Preserve the public Host header and forward to loopback port 8802. Open the HTTPS owner origin in a browser to import, review and approve changes. The agent endpoint still uses its separate audience and read scope.
