# Gateway package

This package owns HTTP contracts, Run lifecycle supervision, stable SSE events,
authentication, persistence and stream retention. The Agent protocol in
`agent_protocol.py` is the only execution seam; implementations are injected by
the embedding service.
