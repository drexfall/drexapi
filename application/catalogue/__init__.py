"""Parts catalogue (PartsPulse).

Two halves with different storage on purpose:

- Catalogue data (products, listings, price points, sync runs) is scraped on a
  local machine and pushed through /ingest/catalogue. It is high-volume,
  replaceable telemetry, so it is written straight to the CatalogueStore read
  model (domain/catalogue/readmodels/store.py), not to the event store.
- Per-project state people create (BOMs, alerts, which stores a project uses)
  is event-sourced like the rest of drexapi (domain/catalogue/aggregate.py,
  service.py) and projected by infrastructure/projections/catalogue.py.
"""
