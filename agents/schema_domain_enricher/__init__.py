__all__ = [
    "SchemaDomainEnrichmentError",
    "apply_enrichment_patch",
    "build_enrichment_prompt",
    "generate_enrichment_patch",
    "run_enrichment",
]


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    from agents.schema_domain_enricher import agent

    return getattr(agent, name)
