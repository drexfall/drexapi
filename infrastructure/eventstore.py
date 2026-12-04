"""Event-store topic compatibility.

eventsourcing records each event's class as a topic ("module:Class.Event").
Aggregates used to live under es.*, then in flat domain.<context> modules;
events stored back then still carry those topics, so map the old modules onto
the current domain.<context>.aggregate modules before any replay.
"""
import importlib

from eventsourcing.utils import register_topic

LEGACY_MODULES = {
    "es.domain": "domain.projects.aggregate",
    "es.accounts.domain": "domain.accounts.aggregate",
    "es.forms.domain": "domain.forms.aggregate",
    "es.scan.domain": "domain.scan.aggregate",
    "es.carousels.domain": "domain.carousels.aggregate",
    "es.catalogue.domain": "domain.catalogue.aggregate",
    "domain.projects": "domain.projects.aggregate",
    "domain.accounts": "domain.accounts.aggregate",
    "domain.forms": "domain.forms.aggregate",
    "domain.scan": "domain.scan.aggregate",
    "domain.carousels": "domain.carousels.aggregate",
    "domain.catalogue": "domain.catalogue.aggregate",
}


def register_legacy_topics() -> None:
    """Idempotent: re-registering the same module is a no-op."""
    for old, new in LEGACY_MODULES.items():
        register_topic(old, importlib.import_module(new))
