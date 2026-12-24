"""Shared commitment budgets (docs/architecture/commitment-budget.md)."""

from .errors import BudgetError
from .inventory import Inventory, InventoryError, control_label, load_inventory
from .migrations import DEFAULT_SCHEMA, compatibility, migrate_schema, require_compatible_schema, runtime_grants
from .store import BudgetStore, Caller, Enforcement

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_SCHEMA", "BudgetError", "BudgetStore", "Caller", "Enforcement", "Inventory", "InventoryError",
    "compatibility", "control_label", "load_inventory", "migrate_schema", "require_compatible_schema",
    "runtime_grants",
]
