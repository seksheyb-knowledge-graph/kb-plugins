# kb-pipeline

A Claude Code plugin for working with a knowledge base held in the kb-graph (Atlas) Neo4j knowledge graph:
provenance-cited queries scoped by library and audience, plus ingest, edit, audit and remediation skills.

Install:

    /plugin marketplace add <this repository>
    /plugin install kb-pipeline@knowledge-plugins

It talks to an Atlas MCP server. Queries need only a read-only Atlas connection; the write skills need an
operator connection. See `plugins/kb-pipeline/README.md`.
