# Operate a private workspace

Run commands with the same `--home` and `--workspace` arguments as the workbench. Use a dedicated OS account and encrypted volume for hosted workspaces. Local source text and lookup terms are encrypted or keyed in SQLite; a process controlling the OS account can also read the workspace key. Restrict OS backups of that directory independently.

## Recoverable source backups

```sh
taset doctor
taset backup /Volumes/Backups/desk-2026-11-23.zip --keys /Volumes/RecoveryKeys/desk
```

Choose two separately protected locations. The key directory must stay mounted while changing or erasing backed-up sources. Neo creates an authenticated archive and one recoverable key per source revision. Changing a source, correcting it, changing its agent audience or deleting it retires the old key before the change commits. Other backed-up sources remain recoverable. Take another backup after edits. Restrict the live key directory to its owner, protect it independently from the archive, and keep only its current state. Restoring an outdated copy of those keys would reverse erasure. Losing the keys loses the corresponding backup contents.

For disaster recovery stop **all** Neo clients, watchers and services. Quarantine the damaged workspace intact, bring its current recovery keys online, then create the replacement at the **same workspace path** and run:

```sh
taset restore /Volumes/Backups/desk-2026-11-23.zip --keys /Volumes/RecoveryKeys/desk
taset doctor
```

Restore refuses a populated workspace, verifies the manifest and each encrypted source, skips retired revisions and restores surviving sources privately with their original citation IDs. Reauthorize source sharing and watchers after inspection. The archive covers sources and citations. Approvals, credentials, learned query history, output files and pending operations stay outside that archive. Never restart a quarantined copy as another authority. If external writes were in flight at loss, reconcile the destination manually before approving another publication.

## Health and incidents

`taset doctor` checks SQLite integrity and foreign keys and authenticates source records and spans. `taset runs` reports approval state. `taset recover` finishes approved local creates, removes their temporary links and reconciles ambiguous WebDAV publications by readback. The connector uses a unique path and conditional creation. An unknown response never triggers a second PUT. Disable a destination with `taset destination off`. Stop the MCP server to revoke client access immediately. Pause ingestion with `taset imports off`; stop service processes before maintenance. Treat already exported files, agent conversations and third-party retention as separate user-controlled copies.

For Streamable HTTP, run one instance per owner, fixed workspace, issuer and audience. `taset serve-mcp --help` lists the required issuer, resource URL, subject and RSA public key. The service listens on loopback; terminate TLS at a reverse proxy, preserve the public Host header, and limit request rate and connections there. Provide an OAuth issuer supporting the clients' PKCE flow and issue short-lived scoped access tokens. Rotate signing keys via a controlled restart. The hosted MCP surface exposes only scoped retrieval. Restrict provider tokens to the configured WebDAV collection and start the owner review process with that credential only when publishing there.

## Browser access without a local install

A private deployment can run `taset --workspace desk serve-review --origin https://desk.example --issuer https://identity.example --subject OWNER_SUBJECT --public-key idp.pub` behind a TLS identity proxy. The owner opens the configured origin in an ordinary browser. The proxy performs sign-in, strips any inbound `X-Forwarded-Access-Token` and injects a short-lived, RS256-signed access token with that exact origin as audience and the `taset.owner` scope. Tokens require issuer, subject, client_id, scope, issued-at and expiry; the accepted lifetime is at most one hour. Preserve Host and Origin. Require HTTPS, rate limits, a bounded upload size, and avoid request/header/body logging at the proxy. The Python listener is loopback-only. A separate MCP token with `taset.read` cannot open this workbench.

The source form identifies the workspace as local or hosted. Browser imports are sent to that selected workspace. Files are staged in a private temporary directory during extraction and removed at the end of the request. Scope temporary storage to the service account, clean crash leftovers on restart and use an encrypted volume. macOS media analysis requires a Mac with the native tools and on-device assets. Use document or transcript imports on Linux.

## Reviewing and reversing effects

Editing a preview changes its approval digest. Local withdrawal moves the original into the workspace withdrawal directory after a second preview and approval, provided its inode and contents still match. A remote withdrawal first reads the object and requires a matching hash and strong ETag. Only a separately approved conditional DELETE can remove that exact revision. A destination or credential change invalidates the approval. Copies already read by other systems remain outside the withdrawal.

## Protect workspace keys separately

For a new service workspace, mount a private regular file containing 32 random bytes and set `TASET_WRAPPING_KEY_FILE` to that file before first startup. Neo wraps the workspace encryption key before persisting it. For an existing workspace, stop other clients, set the same environment variable, run `taset protect-key file`, and restart clients with the wrapping key mount. Keep the mount outside workspace storage. `taset doctor` reports the selected mode. A wrapped workspace refuses to open if the key is missing or incorrect.

On macOS, install the optional keychain dependency with `python -m pip install -e './neo[keychain]'` from the repository root and run `taset protect-key keychain`. macOS may prompt for permission to use the login Keychain. The workspace envelope stores an opaque Keychain account identifier. Preserve access to the login Keychain when moving a workspace, or use the separately keyed source recovery procedure. Wrapping an existing key cannot revoke raw copies made before migration.

## Windows service storage

Keep workspaces and watched session directories on local NTFS paths. Neo creates protected workspace and recovery directories with inheritable ACLs for the current user and Local System. Existing private paths may also grant access to built-in Administrators. The service rejects unexpected grants and reparse-point redirection. During a watch scan, directory handles pin the selected path and file handles reject reparse points before reading. Session writers can continue appending.

Fresh Windows workspaces use current-user DPAPI to protect the workspace key unless an operator supplies a wrapping-key file. An existing workspace can migrate with `taset protect-key dpapi`. DPAPI needs the same Windows account and usable profile; service accounts should have a persistent profile or a mounted wrapping key. Keep separately keyed recovery archives for disaster recovery. SQLite retains its normal journal semantics; staged files are flushed and closed before write-through publication. Preserve the original paths and stop every desktop, CLI and watcher process before moving a workspace for recovery.
