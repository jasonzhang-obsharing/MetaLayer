# MetaLayer Search for Obsidian

Install the server first and index the vault that you intend to search. Copy `manifest.json` and `main.js` from this directory into `.obsidian/plugins/metalayer-search/` in that vault. Enable **MetaLayer Search** under Community plugins. No Node build step is required.

Use the command palette and choose **MetaLayer Search: Search notes**. Enter the server's bearer token and a question. Click a result to open the matching note. The plugin retains the token in memory until it unloads. Only the local port is saved in plugin settings. The client connects to 127.0.0.1 and does not follow redirects. For a remote server, point it at the port of a trusted local tunnel.

This desktop client uses the HTTP MCP search tool. The optional compatibility bridge for other clients is documented in the server setup guide.
