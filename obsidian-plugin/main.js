// SPDX-License-Identifier: GPL-3.0-only
const { Modal, Notice, Plugin, PluginSettingTab, Setting, TFile } = require("obsidian");
const http = require("node:http");

function searchVault(port, token, query) {
  const payload = JSON.stringify({
    jsonrpc: "2.0", id: 1, method: "tools/call",
    params: { name: "search", arguments: { query, limit: 8, format: "json" } }
  });
  return new Promise((resolve, reject) => {
    const req = http.request({
      host: "127.0.0.1", port, path: "/mcp", method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }
    }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        reject(new Error("MetaLayer returned HTTP " + res.statusCode));
        return;
      }
      const chunks = [];
      let size = 0;
      res.on("error", reject);
      res.on("data", chunk => {
        size += chunk.length;
        if (size > 4 * 1024 * 1024) res.destroy(new Error("Search response too large"));
        else chunks.push(chunk);
      });
      res.on("end", () => {
        try {
          const reply = JSON.parse(Buffer.concat(chunks).toString("utf8"));
          if (reply.error || reply.result?.isError) throw new Error("MetaLayer search failed");
          const data = JSON.parse(reply.result.content[0].text);
          if (!Array.isArray(data.results)) throw new Error("Unexpected search response");
          resolve(data.results);
        } catch (err) { reject(err); }
      });
    });
    req.setTimeout(90000, () => req.destroy(new Error("Search timed out")));
    req.on("error", reject);
    req.end(payload);
  });
}

class SearchDialog extends Modal {
  constructor(app, plugin) { super(app); this.plugin = plugin; }
  onOpen() {
    const { contentEl } = this;
    contentEl.createEl("h2", { text: "Search with MetaLayer" });
    const form = contentEl.createEl("form");
    let secret;
    if (!this.plugin.token) {
      const label = form.createEl("label", { text: "Local server token (kept in memory)" });
      secret = label.createEl("input", { type: "password" });
      secret.autocomplete = "off";
    }
    const query = form.createEl("input", { type: "search", placeholder: "Ask a question about your notes" });
    query.setAttribute("aria-label", "Search query");
    const submit = form.createEl("button", { type: "submit", text: "Search" });
    const results = contentEl.createDiv();
    results.setAttribute("aria-live", "polite");
    form.onsubmit = async (event) => {
      event.preventDefault();
      const text = query.value.trim();
      const token = secret ? secret.value.trim() : this.plugin.token;
      if (!text || !token || submit.disabled) return;
      submit.disabled = true;
      results.setText("Searching…");
      try {
        const hits = await searchVault(this.plugin.port, token, text);
        this.plugin.token = token;
        results.empty();
        if (!hits.length) results.setText("No matching notes.");
        for (const hit of hits) {
          const row = results.createDiv({ cls: "metalayer-search-result" });
          const path = String(hit.path || "");
          // The server prefixes the vault-relative path with its configured folder name.
          const relative = path.replace(/^[^/]+\//, "");
          const link = row.createEl("button", { text: relative || path });
          link.onclick = async () => {
            const file = this.app.vault.getAbstractFileByPath(relative);
            if (!(file instanceof TFile)) { new Notice("Note not found in this vault"); return; }
            this.close();
            await this.app.workspace.getLeaf(false).openFile(file);
          };
          row.createEl("p", { text: String(hit.chunk_text || "").slice(0, 480) });
        }
      } catch (error) {
        this.plugin.token = "";
        results.setText(error.message + ". Check the port and token, then reopen search.");
      } finally { submit.disabled = false; }
    };
    (secret || query).focus();
  }
  onClose() { this.contentEl.empty(); }
}

module.exports = class MetaLayerPlugin extends Plugin {
  async onload() {
    this.token = "";
    const settings = await this.loadData();
    this.port = settings?.port || 8879;
    this.addCommand({ id: "search", name: "Search notes", callback: () => new SearchDialog(this.app, this).open() });
    this.addSettingTab(new class extends PluginSettingTab {
      display() {
        this.containerEl.empty();
        new Setting(this.containerEl).setName("Local server port").addText(field => {
          field.setValue(String(this.plugin.port)).onChange(async value => {
            const n = Number(value);
            if (!Number.isInteger(n) || n < 1 || n > 65535) return;
            this.plugin.port = n;
            this.plugin.token = "";
            await this.plugin.saveData({port: n});
          });
        });
      }
      constructor(app, plugin) { super(app, plugin); this.plugin = plugin; }
    }(this.app, this));
  }
  onunload() { this.token = ""; }
};
