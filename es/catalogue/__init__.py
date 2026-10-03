"""Parts catalogue (PartsPulse).

Two halves with different storage on purpose:

- Catalogue data (products, listings, price points, sync runs) is scraped on a
  local machine and pushed through /ingest/catalogue. It is high-volume,
  replaceable telemetry, so it lives in plain Mongo collections (store.py), not
  in the event store.
- Per-project state people create (BOMs, alerts, which stores a project uses)
  is event-sourced like the rest of drexapi (domain.py, app.py) and projected
  into Mongo read models.
"""
