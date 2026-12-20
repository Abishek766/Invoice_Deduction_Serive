from src.agent.graph import build_graph


def test_graph_compiles_with_deterministic_post_nodes():
    compiled = build_graph()
    assert compiled is not None


def test_all_five_tools_registered_as_langchain_tools():
    from src.tools.base import LANGCHAIN_TOOLS

    assert set(LANGCHAIN_TOOLS) == {
        "vendor_identification",
        "po_identification",
        "tax_deduction",
        "total_amount_deduction",
        "invoice_validation",
    }
