# Install and connect

Use a committed Git checkout, Python 3.12 or newer, Git, and ripgrep (`rg`). Run the installer as the user who reads the vault. The commands below assume your shell is in the repository root.

## Start the server

1. Choose an existing vault directory. For a first run, use a small folder of synthetic Markdown notes. The server indexes included notes when it starts. Voyage processes note text, queries, and reranking candidates. Structure builds can send company mention sentences to Voyage and concept names, representative titles, company candidates, and relationship evidence to OpenRouter. Configure both accounts and decide which notes are eligible before starting the process.
2. Run the installer. It creates a private runtime with a Python virtual environment, a copy of the committed application, and a random bearer token. It refuses to replace an existing runtime.

   ```sh
   bash server/install.sh "/absolute/path/to/vault"
   ```

   To select a Python executable, set `PYTHON=/absolute/path/to/python3` when running the installer. The default backend uses NumPy and SQLite in the runtime directory.

3. Open `~/.local/share/metalayer-oss/secrets.env` in a local editor. Fill in `VOYAGE_API_KEY` and `OPENROUTER_API_KEY` as plain, single-line values. Keep `METALAYER_TOKEN` for authenticated clients. The installer can instead read the two API keys from your environment. The secrets file must have mode `0600`.

4. Review `~/.local/share/metalayer-oss/config.yaml`. The `index.exclude` and `graph.exclude` lists use vault-relative, case-insensitive glob patterns. For example, `**/attachments/**` excludes attachment folders at every depth and `Inbox/**` excludes a root inbox. The example configuration sets both lists to the same patterns. Check both lists when customizing them. Use the path and basename of your own vault.

5. Start the service and check it from a second terminal.

   ```sh
   bash "$HOME/.local/share/metalayer-oss/app/server/start.sh"
   ```

   ```sh
   bash "$HOME/.local/share/metalayer-oss/app/server/healthcheck.sh"
   ```

   The default address is `http://127.0.0.1:8879`. Inspect the `status` MCP tool for the index count, indexing status, and available structure snapshot. The server watches for changes. A structure build produces the dashboard. Indexing and structure building can take longer than the initial health check. Inspect `~/.local/share/metalayer-oss/data/server.log` for progress and provider errors.

6. Connect a client that supports remote MCP over HTTP to `http://127.0.0.1:8879/mcp`. Configure its `Authorization` header as `Bearer <METALAYER_TOKEN>` using the generated token. Send MCP `initialize` and `tools/list` to discover the installed tools. For the dashboard, open `http://127.0.0.1:8879/dashboard?token=<METALAYER_TOKEN>` locally. Treat this URL as a credential. The laptop bridge below can inject the token for a trusted local client.

Caches, logs, vector data, and generated dashboards contain information about the selected vault. Store the runtime outside cloud-synced folders and outside the public Git checkout. Full scans can incur provider charges. An embedding limit set in `daily_token_budget` applies to incremental updates; initial and catch-up scans use their own batch and rate limits.

## Use Qdrant

Select the backend **before indexing a fresh vault**. Start a dedicated Qdrant process listening on loopback or run a dedicated container:

```sh
docker run -d --name metalayer-vector-db \
  -p 127.0.0.1:16333:6333 \
  -v metalayer-vectors:/qdrant/storage qdrant/qdrant:v1.19.1
```

Set `vector_store: qdrant` in the runtime configuration, set `qdrant.url: http://127.0.0.1:16333`, and choose a dedicated collection. If that instance requires an API key, put `QDRANT_API_KEY` in the runtime secrets file. Keep the SQLite metadata, vector collection and embedding dimension together when backing up or restoring. Switching vector stores requires building a matching index.

## Start on macOS login

After the foreground server works, stop it with Ctrl-C. Register the user LaunchAgent:

```sh
bash server/launchd/install-agent.sh server
```

launchd starts the process at login and restarts it on exit. Use `launchctl print "gui/$(id -u)/io.github.metalayer.oss.server"` to inspect the job. Errors go to the runtime `logs/` and `data/server.log`. If macOS blocks the vault under the user's Documents folder, grant the actual Python executable the necessary access in System Settings, or select an accessible vault folder. To unload this job:

```sh
launchctl bootout "gui/$(id -u)/io.github.metalayer.oss.server"
```

To prevent loading at future logins, use `launchctl disable "gui/$(id -u)/io.github.metalayer.oss.server"`. To restore it, enable the job and bootstrap its existing plist under `~/Library/LaunchAgents/`. Configuration and the vault remain yours. LaunchAgents require the user's login session.

For recovery from an unresponsive process, register the optional health watchdog with `bash server/launchd/install-agent.sh watchdog`. It checks the server every five minutes and restarts the public server job only after two consecutive failed health checks. Its launchd label is `io.github.metalayer.oss.watchdog`.

## Connect from a laptop

An authenticated SSH tunnel can expose the server to a client on a second computer without opening a public listener. From that computer, substitute your own host:

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8879:127.0.0.1:8879 user@your-server
```

MCP clients can now use the same endpoint and bearer header as a local client. For Obsidian Copilot or a client that needs path translation, start the optional adapter on the laptop:

```sh
bash server/laptop/setup_laptop.sh
```

The setup prints the path to the client configuration. Set `local_folder` to the vault name on the laptop and `remote_folder` to the server's configured folder name. Put **only the server's bearer token** in the local bridge's `token` file. Then run:

```sh
python3 "$HOME/.local/share/metalayer-bridge/metalayer_forwarder.py" \
  --config "$HOME/.local/share/metalayer-bridge/config.json"
```

The bridge listens on `127.0.0.1:18879` and supplies the bearer header upstream. Any local process capable of reaching this port can use the configured server credentials. Use it on a trusted laptop. Use `http://127.0.0.1:18879` for the Miyo server URL in a compatible Copilot client, `/mcp` for an MCP client, or `/dashboard` for the browser. To have launchd start the bridge, stop its foreground instance and run `bash server/launchd/install-agent.sh bridge` on the laptop (job label `io.github.metalayer.oss.bridge`).

The adapter supports draft and file context for relevant-note recommendations and translates the folder prefix between machines. With `split_routing: true`, it forwards the configured recommendation routes to MetaLayer and the other compatible `/v0/` routes to the endpoint specified by `miyo_bridge_url`. Set that URL to your own Miyo service before enabling split routing. The `/mcp` and dashboard routes always reach MetaLayer. On the server, optional `miyo_upstream` configures a Miyo document-parser endpoint for `/v0/parse-doc`.

As an alternative to SSH port forwarding, set `socks_port` to a local SOCKS5 listener and use the private upstream IPv4 address in `upstream_url`. This mode assumes the operator has provided a trusted encrypted tunnel and a route to the server. If a local supervisor controls connectivity, `supervisor_status_file` may point at its JSON status with `updated_at` (Unix seconds) and `transport_allowed` (boolean). The bridge refuses stale or disabled status. The bridge does not provision a VPN or change its policies.
