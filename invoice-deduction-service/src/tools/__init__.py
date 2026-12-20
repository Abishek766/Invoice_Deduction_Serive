"""Detection tools package — registry, business logic modules, and exports.

Tool classes and their @lc_tool-decorated autonomous wrappers are imported here
to populate TOOL_REGISTRY and LANGCHAIN_TOOLS before any other module uses them.
Registry population (the former circular-import noqa block at the bottom of
base.py) now lives here, which is the natural place for package initialisation.
"""

from __future__ import annotations

from src.tools.base import (
    FIELD_TO_TOOL,
    LANGCHAIN_TOOLS,
    TOOL_REGISTRY,
    BaseTool,
    _register,
    decide_confidence,
    decide_variance,
    execute_tool_payload,
    get_langchain_tools,
    lc_tool,
)

# --- register all tools (singletons; tools are stateless) ---------------------
# Import order matters: modules appended after depend on TOOL_REGISTRY being
# present, but _register itself does not import tool modules — no circular dep.
from src.tools.invoice_validation_tool import InvoiceValidationTool
from src.tools.po_tool import POTool
from src.tools.tax_tool import TaxTool
from src.tools.total_tool import TotalAmountTool
from src.tools.vendor_tool import VendorTool

_register(VendorTool())
_register(POTool())
_register(TaxTool())
_register(TotalAmountTool())
_register(InvoiceValidationTool())

__all__ = [
    "FIELD_TO_TOOL",
    "LANGCHAIN_TOOLS",
    "TOOL_REGISTRY",
    "BaseTool",
    "VendorTool",
    "POTool",
    "TaxTool",
    "TotalAmountTool",
    "InvoiceValidationTool",
    "decide_confidence",
    "decide_variance",
    "execute_tool_payload",
    "get_langchain_tools",
    "lc_tool",
]
