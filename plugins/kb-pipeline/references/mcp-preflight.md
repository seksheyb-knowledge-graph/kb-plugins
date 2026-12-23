# MCP preflight

Every skill that reads the graph, through MCP tools or through the graph agents, does this **first**, before any other step (kb-doctor: right after its config step, because the config is what it checks). The MCP server's name is required configuration: there is no default. Any failure STOPS the run. Never continue, never try a server name that is not configured, never read the graph by another route.

`mcp_server` in `<kb>/_state/kb-pipeline.json` is one name (`"atlas"`) or an ordered list of names (3.2.0), for a knowledge base reached under different names in different places, for example a local server on the laptop and a claude.ai connector in a cloud session. The list is per knowledge base: a name that is not in it is never tried. `<name>` below is the one name step 2 resolves; `<S>` is `${CLAUDE_PLUGIN_ROOT}/scripts`. Pass `--kb <kb dir>` to the scripts when the skill was given one.

1. **Read the configured names.**

   ```
   python3 "<S>/kb_paths.py" mcp-server
   ```

   It prints the configured names, one per line, in the config's order, and nothing else (a string config prints one line). If it exits non-zero, **STOP** and show its stderr as it is:
   `kb-pipeline: no MCP server configured. Set mcp_server in <path>/kb-pipeline.json (e.g. "atlas")`.
   An empty list and a malformed entry stop the same way.

2. **Find the connected server, in order.** For each printed name, in order: load the tool with ToolSearch `select:mcp__<candidate>__graph_stats`, then call it once with no arguments. The first name whose tool loads and whose call answers is `<name>`, THE server name for the whole run; do not probe the names after it, and never switch to another name later in the run. If no name answers, **STOP** and say exactly:
   `none of the MCP servers <the names, comma-separated> is connected`
   (with one configured name that reads `none of the MCP servers atlas is connected`).

3. **Use the name, always.** Every graph tool is `mcp__<name>__<tool>` (load them with `select:mcp__<name>__<tool>`). Every agent brief carries a field `mcp_server: <name>`, the one resolved name, never the list: the graph agents name no server in their files and have no `tools:` line, so they find their tools at run time from that field, loading exactly the tools their **Graph tools** line lists with one ToolSearch call. Every script that writes the name into workflow inputs gets it as `--mcp-server <name>` (`kb_wf_script.py triage|identity|author|gate`): the flag must be one of the configured names, and it is required when the config lists more than one. There is nothing to bind per machine and nothing to redo after a plugin update. Nothing in a skill, brief or script writes a name itself.

`graph_stats` is the probe because both Atlas runtimes serve it among the common read tools. A passing preflight proves the name resolves and the server answers; it does not prove the token's audience or libraries (that is `list_libraries`, retrieval-protocol §2).
