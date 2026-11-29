"""Source adapters, ingestion and the canonical dataset.

This package owns everything that touches an outside source. Later stages
(features, models, simulation) never import it: they read only the canonical
dataset it produces.
"""
