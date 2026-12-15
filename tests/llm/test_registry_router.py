import pytest

from app.llm.model_registry import ModelRegistry, capabilities_of
from app.llm.model_router import Investigation, ModelRouter, model_matches
from tests.llm import payloads

HAIKU, SONNET, OPUS = (
    "anthropic/claude-haiku-5.5",
    "anthropic/claude-sonnet-5.5",
    "anthropic/claude-opus-5.5",
)


@pytest.fixture
def settings(make_settings):
    return make_settings(
        openrouter_api_key="sk-or-test",
        extraction_model=HAIKU,
        decision_model=SONNET,
        decision_escalation_model=OPUS,
        qa_model=HAIKU,
    )


def test_registry_reads_workloads_from_settings(settings) -> None:
    reg = ModelRegistry.from_settings(settings)
    assert set(reg.configured()) == {"extraction", "decision", "qa"}
    assert reg.get("decision").escalation_model == OPUS
    assert reg.get("qa").escalation_model is None
    assert reg.get("summary") is None  # EC-ROUTE-01: unset -> disabled


def test_no_key_disables_every_workload(make_settings) -> None:
    reg = ModelRegistry.from_settings(make_settings(decision_model=SONNET))
    assert not reg.enabled("decision") and "OPENROUTER_API_KEY" in reg.disabled["decision"]


def test_capabilities_from_catalogue() -> None:
    by_id = {m["id"]: m for m in payloads.catalogue()}
    assert capabilities_of(by_id[HAIKU]) == {"tools", "structured_outputs", "image"}
    assert capabilities_of(by_id["vendor/text-only"]) == set()


def test_ec_route_02_check_and_disable(make_settings) -> None:
    reg = ModelRegistry.from_settings(
        make_settings(
            openrouter_api_key="k",
            decision_model="vendor/text-only",  # lacks tools + schema
            qa_model="vendor/does-not-exist",
            summary_model=HAIKU,
            decision_escalation_model="vendor/also-missing",
        )
    )
    problems = {(p.workload, p.model, p.problem) for p in reg.apply_check(payloads.catalogue())}
    assert ("qa", "vendor/does-not-exist", "not in the catalogue") in problems
    assert ("decision", "vendor/text-only", "missing structured_outputs, tools") in problems
    assert ("decision", "vendor/also-missing", "not in the catalogue") in problems
    assert not reg.enabled("decision") and not reg.enabled("qa") and reg.enabled("summary")


def test_temperature_dropped_where_the_model_does_not_support_it(make_settings) -> None:
    # Live finding: with require_parameters, a sent-but-unsupported parameter matches no provider,
    # and Claude 5.5 models don't list `temperature` on OpenRouter.
    reg = ModelRegistry.from_settings(
        make_settings(
            openrouter_api_key="k", decision_model=SONNET, summary_model="vendor/text-only"
        )
    )
    assert reg.get("decision").temperature == 0.2  # before the catalogue check
    reg.apply_check(payloads.catalogue())
    assert reg.get("decision").temperature is None
    assert reg.get("summary").temperature == 0.3  # model lists temperature: kept


def test_escalation_drops_temperature_the_stronger_model_does_not_accept(make_settings) -> None:
    """Found while building the benchmark: a primary that accepts temperature, escalating to a
    Claude 5.5 model that doesn't, sent temperature on the escalated call (no provider)."""
    reg = ModelRegistry.from_settings(
        make_settings(
            openrouter_api_key="k",
            decision_model="vendor/text-only",  # lists temperature (capabilities aside)
            decision_escalation_model=OPUS,
        )
    )
    reg.apply_check(payloads.catalogue())
    router = ModelRouter(reg)
    primary = reg.configured()["decision"]
    assert primary.temperature == 0.2 and OPUS in reg.no_temperature
    # The text-only primary fails the capability check, so start the investigation by hand.
    inv = router.escalate(Investigation(1, "decision", primary.model, primary), "hard_critical")
    assert inv.model == OPUS and inv.config.temperature is None


def test_router_pins_and_escalates_as_a_new_investigation(settings) -> None:
    router = ModelRouter(ModelRegistry.from_settings(settings))
    inv = router.start("decision")
    assert inv.model == SONNET
    assert router.record_response(inv, SONNET)
    up = router.escalate(inv, "hard_critical")
    assert up.model == OPUS and up.escalated and up.id != inv.id and up.responses == 0
    assert inv.model == SONNET  # the original stays pinned
    assert router.escalate(up, "round_cap") is None  # never escalate twice
    with pytest.raises(ValueError):
        router.escalate(inv, "because")


def test_ec_route_03_04_nothing_to_escalate_to(make_settings) -> None:
    for escalation in (None, SONNET):
        router = ModelRouter(
            ModelRegistry.from_settings(
                make_settings(
                    openrouter_api_key="k",
                    decision_model=SONNET,
                    decision_escalation_model=escalation,
                )
            )
        )
        assert router.escalate(router.start("decision"), "validation_failed") is None


def test_ec_route_05_06_fallback_only_before_first_response(make_settings) -> None:
    router = ModelRouter(
        ModelRegistry.from_settings(
            make_settings(openrouter_api_key="k", decision_model=SONNET, llm_fallback_model=HAIKU)
        )
    )
    inv = router.start("decision")
    assert router.fallback(inv).model == HAIKU
    router.record_response(inv, SONNET)
    assert router.fallback(inv) is None


def test_disabled_workload_does_not_start(make_settings) -> None:
    assert ModelRouter(ModelRegistry.from_settings(make_settings())).start("decision") is None


@pytest.mark.parametrize(
    ("answered", "ok"),
    [
        (SONNET, True),
        (SONNET + "-20261201", True),
        (SONNET + ":beta", True),
        ("", True),
        ("anthropic/claude-sonnet-5", False),
        ("openai/gpt-6-luna", False),
    ],
)
def test_ec_llm_09_model_mismatch_detection(answered: str, ok: bool) -> None:
    assert model_matches(SONNET, answered) is ok
