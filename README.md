# MetaLayer

MetaLayer turns a Markdown vault into a searchable collection of passages, linked concepts, and timelines. The server indexes a vault that you select on your machine. An Obsidian desktop plugin lets you search the index and open the source note. An HTTP MCP endpoint gives assistants access to the same material.

## Get started

Clone this repository **outside your vault**. Install Python 3.12 or newer, Git and ripgrep, then run the installer with a small vault you control:

```sh
git clone https://github.com/jasonzhang-obsharing/MetaLayer.git
cd MetaLayer
bash server/install.sh "/absolute/path/to/your/vault"
```

Before starting the server, review the include and exclude rules and configure your own model credentials in the private runtime. The default local endpoint is `http://127.0.0.1:8879/mcp`. Authenticate with the bearer token generated at install time. The [setup guide](docs/SETUP.md) covers starting the server, opening the dashboard, optional Qdrant storage, macOS services and the laptop bridge.

To search from Obsidian, install the [MetaLayer Search desktop plugin](obsidian-plugin/README.md). The plugin is plain JavaScript and has no build step. Obsidian Copilot and Miyo are separate products; the optional local bridge exposes compatible routes for configured clients.

## Explore a vault

| Task | Tools | What to expect |
| --- | --- | --- |
| Find evidence and read its context | `search`, `read_file`, `list_files`, `timeline` | Ranked passages, note paths and date filters. Search uses lexical and vector candidates with optional reranking. |
| Trace a concept through linked material | `brief`, `neighbors`, `clusters`, `cluster`, `related`, `relations` | Concept neighborhoods, cluster members, note links and relationships. |
| Compare periods and groups | `evolve`, `rank`, `audit` | Changes over time, cross-sectional rankings, source mix and coverage. Rank exposes both absolute and source-adjusted readings. |
| Navigate company research | `company` | Company-scoped collections and reading lists for vaults with suitable material and configuration. |
| Inspect the server | `status` | Runtime version, index state, structure generation, model state and caches. |

The dashboard renders locally from a generated snapshot. Link co-occurrence and semantic similarity are navigation aids; follow a result to the original passage to evaluate a claim. The HTTP service and the standalone structure CLI live in [server](server) and [scripts](scripts).

## Data and model providers

The Git repository contains software, templates, neutral configuration and synthetic test fixtures. Each operator supplies a vault and generates its own index, dashboard and credentials outside the checkout.

Indexing sends included note chunks to Voyage AI for embeddings. Queries and candidate passages can go to Voyage for search or reranking. Optional structure features use OpenRouter for cluster names and relationship summaries, and can send titles, concepts and supporting metadata. Company features can send company-mention sentences for embedding. Provider usage can incur charges. Set exclusions before the first run. Local indexes, generated snapshots, logs and embeddings can reveal vault contents; keep the runtime private.

## License

MetaLayer is distributed under the [GNU General Public License, version 3](LICENSE) (GPL-3.0-only). Python packages, optional services and Obsidian are distributed separately under their respective terms.

## Offline tests

After installing the Python dependencies in `server/requirements.txt`, run these commands from the repository root. Each suite uses generated fixtures:

```sh
python -B -m unittest discover -s server
python -B -m unittest discover -s scripts
python -B -m unittest discover -s server/laptop
node --check obsidian-plugin/main.js
```
