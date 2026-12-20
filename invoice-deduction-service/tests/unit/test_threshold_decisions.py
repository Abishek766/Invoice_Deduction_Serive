# Feature: invoice-deduction-service, Property 9/13: threshold decision correctness
from hypothesis import given, settings
from hypothesis import strategies as st

from src.schemas.tool_result import ThresholdDecision
from src.tools.base import decide_confidence, decide_variance


def test_confidence_bands_at_boundaries(threshold_config):
    assert decide_confidence(0.85, threshold_config, "vendor") is ThresholdDecision.ACCEPTED
    assert decide_confidence(0.8499, threshold_config, "po") is ThresholdDecision.HUMAN_REVIEW
    assert decide_confidence(0.65, threshold_config, "po") is ThresholdDecision.HUMAN_REVIEW
    assert decide_confidence(0.6499, threshold_config, "vendor") is ThresholdDecision.REJECTED


def test_variance_bands_at_boundaries(threshold_config):
    assert decide_variance(0.01, threshold_config) is ThresholdDecision.ACCEPTED
    assert decide_variance(0.02, threshold_config) is ThresholdDecision.HUMAN_REVIEW
    assert decide_variance(0.031, threshold_config) is ThresholdDecision.REJECTED


@given(score=st.floats(min_value=0.0, max_value=1.0))
@settings(max_examples=100)
def test_confidence_decision_all_bands(score, threshold_config):
    decision = decide_confidence(score, threshold_config, "vendor")
    assert decision in set(ThresholdDecision)


@given(variance=st.floats(min_value=0.0, max_value=1.0, allow_nan=False))
@settings(max_examples=100)
def test_variance_decision_all_bands(variance, threshold_config):
    decision = decide_variance(variance, threshold_config)
    assert decision in set(ThresholdDecision)
