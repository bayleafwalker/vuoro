"""Pure generated-contract validation; no domain or transport authority."""
from .errors import ContractError
from .failures import ErrorClassification, classify_error, error_code_table
from .profile import DIALECT, validate_bundle
from .references import check_attempt, check_continuation, check_domain_value, check_reference
from .semantics import bind_semantics, canonical_json, semantic_sha256, verify_binding
from .validation import ABSENT, ContractBundle, parse_json, parse_wire_json, validate_wire_json_limit

__all__ = ["ABSENT", "ContractBundle", "ContractError", "DIALECT", "ErrorClassification",
           "bind_semantics", "canonical_json", "check_attempt", "check_continuation",
           "check_domain_value", "check_reference", "classify_error", "error_code_table",
           "parse_json", "parse_wire_json", "semantic_sha256", "validate_bundle",
           "validate_wire_json_limit", "verify_binding"]
