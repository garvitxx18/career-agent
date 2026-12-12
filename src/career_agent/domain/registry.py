"""Load and validate the company registry (config/companies.registry.yaml)."""

from __future__ import annotations

from pathlib import Path

import yaml

from career_agent.domain.models import Company


class RegistryError(ValueError):
    pass


def load_registry(path: Path) -> list[Company]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "companies" not in raw:
        raise RegistryError("registry must be a mapping with a 'companies' list")
    defaults = raw.get("defaults") or {}
    companies: list[Company] = []
    seen: set[str] = set()
    for row in raw["companies"]:
        merged = {**defaults, **row}
        company = Company.model_validate(merged)
        if company.company_id in seen:
            raise RegistryError(f"duplicate company_id {company.company_id}")
        seen.add(company.company_id)
        companies.append(company)
    excluded = {e["company_id"] for e in raw.get("excluded", []) or []}
    clash = seen & excluded
    if clash:
        raise RegistryError(f"excluded companies present in registry: {sorted(clash)}")
    return companies
