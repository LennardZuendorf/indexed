# Request workspace selection

An explicit workspace supplied by the caller has precedence over MCP client roots.
An answered root with a project definition has precedence over the configured default.
The configured default is a fallback for clients without a usable root.

## Empty roots

An empty root list is a valid response. Resolve a configured fallback, if present.
