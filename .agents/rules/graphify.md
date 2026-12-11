---
trigger: always_on
description: Use the graphify MCP server first for codebase, architecture, impact, and documentation lookups to save tokens.
---

## graphify (MCP-first)

This workspace has a live `graphify` MCP server indexing `src/`, `frontend/`, `tests/`, `migrations/`, `deploy/`, `hermes/`, and Markdown docs (`OAS.md`, `OAS_ACHIEVEMENTS_AND_ROADMAP.md`, `docs/workflows/*.md`, `deploy/CICD_GUIDE.md`, `hermes/CONNECT.md`, `README.md`, `QUICKSTART.md`).

Before calling `read_file` or running `rg`/`Select-String`, use `graphify` MCP tools (`call_mcp_tool` after reading only the needed tool's schema in `C:\Users\sanan\.gemini\antigravity\mcp\graphify\<tool>.json`):
- **Locate symbol / file metadata**: `get_node` (`label` or `node_id`) -> returns exact `src` and `loc=L...`.
- **Direct relationships**: `get_neighbors` (`label`, optional `relation_filter`, `token_budget=1000`).
- **Blast radius before editing**: `affected` (`target`, `depth=2`) for callers/importers instead of grepping.
- **Read Markdown docs**: `get_section` (`label="file.md::Heading"` or heading title, `max_chars=4000`) instead of `read_file` on whole `.md` files.
- **Trace cross-module flow**: `shortest_path` (`source`, `target`, `undirected=true` if needed).
- **Broad feature search**: `query_graph` — ALWAYS pass `depth=1` or `depth=2` and `token_budget=1500` (default `depth=3` explodes via hub nodes); pass `seeds=[...]` when known, and `demote_docs=false` for doc-focused queries.
- **Architecture & PR triage**: `get_community`, `god_nodes`, `graph_stats`, `import_cycles`, `list_prs`, `get_pr_impact`, `triage_prs`.

Follow-up & freshness rules:
- **Targeted reads only**: After MCP returns `src` + `loc`, call `read_file` with `StartLine` and `EndLine` around those lines. Use `rg`/`Select-String` only for literal strings, `.env`/config values, or comments.
- **Subagents**: Instruct `invoke_subagent` tasks to use `graphify` MCP tools first before grepping or reading whole files.
- **Wiki & report**: Check `graphify-out/wiki/index.md` for subsystem maps; read `graphify-out/GRAPH_REPORT.md` only for full-repo reviews.
- **Keep fresh**: After modifying code or Markdown docs, run `C:\Users\sanan\.local\bin\graphify.exe update .` (deterministic AST + Markdown update, 0 LLM cost; `graphify-mcp.exe` hot-reloads `graph.json` automatically). For CLI-only terse lookups (`def`, `callers`, `callees`, `chain`, `importers`, `tests`, `outline`), run `C:\Users\sanan\.local\bin\graphify.exe <cmd>`.
