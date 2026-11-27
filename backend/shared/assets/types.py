"""Canonical asset categories used by the ledger and quote providers."""
from enum import StrEnum


class AssetType(StrEnum):
    STOCK = "stock"
    FUND = "fund"


ASSET_TYPE_VALUES = ", ".join(f"'{kind.value}'" for kind in AssetType)
