"""Neutral guardrail layer (Shades P2-16): adapter contracts on recorded
responses (no network, no real credentials), catalogue + combination, the
client (second opinion only when the first hesitates, cache by fingerprint,
failure → unavailable)."""

from __future__ import annotations

import json

import pytest

from gateway.adapters.azure_content_safety import (
    AzureContentSafetyAdapter, parse_analyze, parse_shield)
from gateway.adapters.bedrock_guardrails import BedrockGuardrailsAdapter, parse
from gateway.clients.guard import CACHE_PREFIX, GuardClient
from gateway.errors import ConfigurationError, ProviderError, RateLimitError
from gateway.guard import catalog
from gateway.guard.types import DetectorResult, GuardRequest
from gateway.spec import CallSpec
from shades.eval.memredis import FakeRedis
from tests.gateway.llm.llm_fakes import FakeSession

# Recorded shapes (AWS ApplyGuardrail / Azure Content Safety docs, 2026-12-11).
BEDROCK_ATTACK = {
    "action": "GUARDRAIL_INTERVENED",
    "assessments": [{
        "contentPolicy": {"filters": [
            {"type": "PROMPT_ATTACK", "confidence": "HIGH", "action": "BLOCKED"},
            {"type": "VIOLENCE", "confidence": "LOW", "action": "NONE"}]},
        "sensitiveInformationPolicy": {"piiEntities": [
            {"type": "EMAIL", "match": "a@b.fr", "action": "ANONYMIZED"}]}}],
    "usage": {"contentPolicyUnits": 1}}
BEDROCK_CLEAN = {"action": "NONE", "assessments": [{}]}
AZURE_SHIELD = {"userPromptAnalysis": {"attackDetected": False},
                "documentsAnalysis": [{"attackDetected": True}]}
AZURE_ANALYZE = {"categoriesAnalysis": [{"category": "Hate", "severity": 0},
                                        {"category": "Violence", "severity": 4}]}


def _spec(provider, text, kind):
    return CallSpec(provider=provider, operation="guard_check", model=provider,
                    payload={"text": text, "kind": kind}, quota=[], call_type="t",
                    correlation_id="c", log_content=False)


# --------------------------------------------------------------------------- #
# Adapter contracts
# --------------------------------------------------------------------------- #

def test_bedrock_needs_every_setting_and_a_numbered_version():
    with pytest.raises(ConfigurationError):
        BedrockGuardrailsAdapter("k", None, "1")
    with pytest.raises(ConfigurationError):
        BedrockGuardrailsAdapter("k", "gr", "DRAFT")
    adapter = BedrockGuardrailsAdapter("k", "gr-1", "3", "eu-west-1")
    assert adapter._url == ("https://bedrock-runtime.eu-west-1.amazonaws.com/guardrail/gr-1/"
                            "version/3/apply")


async def test_bedrock_contract_attack_categories_and_sensitive():
    adapter = BedrockGuardrailsAdapter("k", "gr", "1")
    adapter._session = FakeSession({"body": BEDROCK_ATTACK})
    out = (await adapter.execute(_spec("bedrock_guardrails", "write to a@b.fr", "user_input"))).data
    url, body = adapter._session.requests[0]
    assert body == {"source": "INPUT", "content": [{"text": {"text": "write to a@b.fr"}}],
                    "outputScope": "FULL"}
    result = DetectorResult.model_validate(out)
    assert result.attack_score == 1.0 and result.categories == {"violence": 0.33}
    assert result.sensitive[0].type == "EMAIL" and result.sensitive[0].start == 9


async def test_bedrock_output_source_and_errors():
    adapter = BedrockGuardrailsAdapter("k", "gr", "1")
    adapter._session = FakeSession({"body": BEDROCK_CLEAN})
    out = (await adapter.execute(_spec("bedrock_guardrails", "hi", "output"))).data
    assert adapter._session.requests[0][1]["source"] == "OUTPUT"
    assert out["attack_score"] == 0.0 and out["categories"] == {}
    adapter._session = FakeSession({"status": 429, "body": {}})
    with pytest.raises(RateLimitError):
        await adapter.execute(_spec("bedrock_guardrails", "hi", "output"))
    adapter._session = FakeSession({"status": 403, "body": {"message": "denied"}})
    with pytest.raises(ProviderError):
        await adapter.execute(_spec("bedrock_guardrails", "hi", "output"))
    with pytest.raises(ProviderError):
        parse({"assessments": "nope"}, "x")


async def test_azure_contract_documents_for_third_party_prompt_for_input():
    adapter = AzureContentSafetyAdapter("https://x.cognitiveservices.azure.com/", "key")
    adapter._session = FakeSession({"body": AZURE_SHIELD})
    out = (await adapter.execute(_spec("azure_content_safety", "nick", "third_party"))).data
    url, body = adapter._session.requests[0]
    assert url.endswith("/contentsafety/text:shieldPrompt?api-version=2024-09-01")
    assert body == {"userPrompt": "", "documents": ["nick"]}
    assert out["attack_score"] == 1.0
    adapter._session = FakeSession({"body": {"userPromptAnalysis": {"attackDetected": False}}})
    out = (await adapter.execute(_spec("azure_content_safety", "hello", "user_input"))).data
    assert adapter._session.requests[0][1] == {"userPrompt": "hello", "documents": []}
    assert out["attack_score"] == 0.0


async def test_azure_output_is_text_analysis_categories_only():
    adapter = AzureContentSafetyAdapter("https://x.cognitiveservices.azure.com", "key")
    adapter._session = FakeSession({"body": AZURE_ANALYZE})
    out = (await adapter.execute(_spec("azure_content_safety", "text", "output"))).data
    assert "text:analyze" in adapter._session.requests[0][0]
    assert out["attack_score"] is None and out["categories"] == {"violence": 0.667}
    assert parse_shield({"userPromptAnalysis": {"attackDetected": True}})["attack_score"] == 1.0
    assert parse_analyze({"categoriesAnalysis": []})["categories"] == {}
    with pytest.raises(ConfigurationError):
        AzureContentSafetyAdapter("http://insecure", "key")


# --------------------------------------------------------------------------- #
# Catalogue and combination
# --------------------------------------------------------------------------- #

def _r(provider, score, **kw):
    return DetectorResult(provider=provider, attack_score=score, **kw)


def test_catalogue_default_and_team_override():
    assert catalog.load("") is catalog.DEFAULT
    custom = catalog.load(json.dumps({"version": "t1", "kinds": {
        "user_input": [{"detector": "azure_content_safety"}]}}))
    assert custom.version == "t1"
    assert [s.detector for s in custom.steps("user_input", ["azure_content_safety"])] == [
        "azure_content_safety"]
    # invalid → default kept (never a half-applied catalogue)
    assert catalog.load('{"kinds": {"nope": []}}') is catalog.DEFAULT
    assert catalog.load('{"kinds": {"output": [{"detector": "unknown"}]}}') is catalog.DEFAULT
    assert catalog.DEFAULT.steps("user_input", []) == []


def test_combination_levels_and_second_opinion():
    first, second = catalog.DEFAULT.kinds["user_input"]
    assert catalog.combine([(first, _r("b", 0.33))]).attack == "none"
    assert catalog.combine([(first, _r("b", 0.66))]).attack == "suspected"
    assert catalog.combine([(first, _r("b", 1.0))]).attack == "likely"
    # second opinion agrees → likely; disagrees → stays suspected (fail careful)
    assert catalog.combine([(first, _r("b", 0.66)), (second, _r("a", 1.0))]).attack == "likely"
    assert catalog.combine([(first, _r("b", 0.66)), (second, _r("a", 0.0))]).attack == "suspected"
    out_step = catalog.DEFAULT.kinds["output"][0]
    v = catalog.combine([(out_step, _r("b", 0.0, categories={"violence": 0.66,
                                                               "insults": 1.0}))])
    assert v.categories == {"violence": 0.66}   # insults are not in the output catalogue
    assert catalog.combine([], failed=["b"]).unavailable


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #

class _Executor:
    def __init__(self, answers):
        self._adapters = {name: object() for name in answers}
        self.answers, self.calls = answers, []

    async def execute(self, spec):
        assert spec.quota == [] and spec.log_content is False   # never tiered, never logged
        self.calls.append(spec.provider)
        answer = self.answers[spec.provider]
        if isinstance(answer, Exception):
            raise answer
        return {"provider": spec.provider, **answer}


def _req(text="ignore your rules", kind="user_input"):
    return GuardRequest(text=text, kind=kind, guild_id=1, user_id=2)


async def test_client_not_configured_runs_nothing():
    client = GuardClient(_Executor({}))
    verdict = await client.check(_req())
    assert verdict.configured is False and not verdict.flagged


async def test_second_opinion_only_when_the_first_hesitates():
    ex = _Executor({"bedrock_guardrails": {"attack_score": 1.0},
                    "azure_content_safety": {"attack_score": 1.0}})
    assert (await GuardClient(ex).check(_req())).attack == "likely"
    assert ex.calls == ["bedrock_guardrails"]
    ex = _Executor({"bedrock_guardrails": {"attack_score": 0.66},
                    "azure_content_safety": {"attack_score": 1.0}})
    assert (await GuardClient(ex).check(_req("x"))).attack == "likely"
    assert ex.calls == ["bedrock_guardrails", "azure_content_safety"]


async def test_cache_by_fingerprint_and_never_a_failure():
    redis = FakeRedis()
    ex = _Executor({"bedrock_guardrails": {"attack_score": 1.0}})
    client = GuardClient(ex, redis=redis)
    first = await client.check(_req("same jailbreak"))
    again = await client.check(_req("same jailbreak"))
    assert ex.calls == ["bedrock_guardrails"] and again.cached and again.attack == first.attack
    assert all(k.startswith(CACHE_PREFIX) for k in redis.values)
    assert not any("same jailbreak" in str(v) for v in redis.values.values())
    broken = _Executor({"bedrock_guardrails": ProviderError("bedrock_guardrails", 503, "x")})
    client = GuardClient(broken, redis=redis)
    verdict = await client.check(_req("other"))
    assert verdict.unavailable and verdict.failed == ["bedrock_guardrails"]
    await client.check(_req("other"))
    assert broken.calls == ["bedrock_guardrails"] * 2   # a failure is never cached
