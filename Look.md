backend/src/incidentops_api/
├── code_intelligence/
│   ├── __init__.py
│   ├── repository.py       # Repository discovery and file filtering
│   ├── parser.py           # Tree-sitter parsing
│   ├── extractor.py        # Extract code entities
│   ├── relationships.py    # Build code relationships
│   ├── graph.py            # Knowledge graph operations
│   ├── chunker.py          # Create semantic code chunks
│   ├── embeddings.py       # Embedding generation
│   └── retrieval.py        # Hybrid search
├── mcp/
│   ├── __init__.py
│   └── server.py           # Our own MCP server
├── agents/
├── tools/
├── services/
└── core/