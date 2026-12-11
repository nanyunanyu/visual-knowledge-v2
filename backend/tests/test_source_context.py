from __future__ import annotations

from types import SimpleNamespace

import pytest

from sandbox_runner import probes
from sandbox_runner.image_context import attach_image_descriptions
from app.llm.agent import SITE_MANIFEST_SCHEMA
from app.source_context.service import build_asset_context, context_payload, model_evaluation, normalize_item_context, summarize_item_contexts


def test_normalize_item_context_preserves_source_mapping() -> None:
    result = normalize_item_context(
        {
            "description": "  A labeled microscopy specimen. ",
            "page_url": "https://example.org/item/1",
            "description_meta": {
                "source_kind": "figcaption",
                "match_method": "same_figure",
                "confidence": "high",
            },
        }
    )
    assert result["raw_description"] == "A labeled microscopy specimen."
    assert result["source_kind"] == "figcaption"
    assert result["match_method"] == "same_figure"
    assert result["confidence"] == "high"


def test_rejected_source_description_is_not_prompt_context() -> None:
    asset = SimpleNamespace(raw_description="This text conflicts with the image.")
    context = SimpleNamespace(
        raw_description=asset.raw_description,
        status="rejected",
        source_kind="item_text",
        source_url="https://example.org/item/1",
        match_method="same_item",
        confidence="low",
        reason="The text is not specific to this image.",
        prompt_injected=False,
        last_prompt_injected_at=None,
        evaluated_at=None,
    )
    result = build_asset_context(asset, context)
    assert "source_description" not in result
    assert result["source_description_status"] == "rejected"


def test_http_image_parser_extracts_figcaption_per_image() -> None:
    html = """
    <figure><img src="/a.png" alt="A"><figcaption>First caption</figcaption></figure>
    <figure><img src="/b.png" alt="B"><figcaption>Second caption</figcaption></figure>
    """
    records = attach_image_descriptions(
        html,
        "https://example.org/gallery",
        [
            {"src": "https://example.org/a.png", "alt": "A"},
            {"src": "https://example.org/b.png", "alt": "B"},
        ],
    )
    assert records[0]["description"] == "First caption"
    assert records[1]["description"] == "Second caption"
    assert records[0]["description_meta"]["match_method"] == "same_figure"


@pytest.mark.parametrize("status", ["helpful", "limited", "unassessed"])
def test_source_description_is_available_for_supported_states(status: str) -> None:
    asset = SimpleNamespace(raw_description="Legacy description")
    context = SimpleNamespace(
        raw_description="Stored caption", status=status, source_kind="figcaption",
        source_url="https://example.org/1", match_method="same_figure", confidence="high", reason="",
    )
    result = build_asset_context(asset, context)
    assert result["source_description"] == "Stored caption"
    assert result["source_description_status"] == status


def test_legacy_and_missing_descriptions_have_safe_defaults() -> None:
    asset = SimpleNamespace(raw_description="Historical caption", page_url="https://example.org/1")
    assert build_asset_context(asset)["source_description"] == "Historical caption"
    assert context_payload(None, asset)["status"] == "unassessed"
    asset.raw_description = ""
    assert build_asset_context(asset) == {"source_description_status": "missing"}
    assert context_payload(None, asset)["status"] == "missing"


def test_legacy_collectors_and_malformed_metadata_are_supported() -> None:
    result = normalize_item_context({"description": "First line\nSecond line", "description_meta": "invalid"})
    assert result["raw_description"] == "First line\nSecond line"
    assert result["confidence"] == "low"
    assert normalize_item_context({})["raw_description"] == ""


@pytest.mark.parametrize("model_status", ["helpful", "missing", "invalid", None])
def test_withheld_rejected_description_stays_rejected(model_status: str | None) -> None:
    result = model_evaluation(
        {"source_description_status": model_status},
        {"source_description_status": "rejected", "source_description_reason": "Wrong image"},
    )
    assert result["source_description_status"] == "rejected"
    assert result["source_description_reason"] == "Wrong image"
    assert result["source_description_prompt_injected"] is False


def test_prompt_inclusion_is_independent_of_model_usefulness() -> None:
    for status in ("helpful", "limited", "unassessed", "rejected"):
        result = model_evaluation({"source_description_status": status}, {"source_description": "Caption"})
        assert result["source_description_prompt_injected"] is True
        assert result["source_description_status"] == status
    result = model_evaluation({"source_description_status": "helpful"}, {})
    assert result["source_description_status"] == "missing"


def _parse_images(html: str) -> list[dict]:
    parser = probes._HtmlDigestParser("https://example.org/")
    parser.feed(html)
    return attach_image_descriptions(html, "https://example.org/", parser.images)


def test_caption_mapping_ignores_images_without_sources() -> None:
    records = _parse_images('<img><figure><img data-src="/a.png"><figcaption>Correct caption</figcaption></figure>')
    assert len(records) == 1
    assert records[0]["description"] == "Correct caption"


def test_shared_page_text_is_not_assigned_to_multiple_images() -> None:
    records = _parse_images('<article>Shared introduction<img src="a.png"><img src="b.png"></article>')
    assert all("description" not in record for record in records)
    records = _parse_images('<figure><img src="a.png" alt="A"><img src="b.png" alt="B"><figcaption>Shared caption</figcaption></figure>')
    assert [r["description"] for r in records] == ["A", "B"]
    assert all(r["description_meta"]["confidence"] == "low" for r in records)


def test_aria_description_and_item_text_fallbacks() -> None:
    records = _parse_images('<img src="a.png" aria-describedby="caption"><p id="caption">Specific description</p><li><img src="b.png">Another specimen</li>')
    assert records[0]["description"] == "Specific description"
    assert records[0]["description_meta"]["source_kind"] == "aria_describedby"
    assert records[1]["description"] == "Another specimen"
    assert records[1]["description_meta"]["confidence"] == "medium"


def test_trial_statistics_include_coverage_and_repeated_text() -> None:
    stats = summarize_item_contexts([
        {"description": "Caption", "description_meta": {}},
        {"description": "Caption", "description_meta": {"confidence": "high", "source_kind": "api", "match_method": "same_api_record"}},
        {},
    ])
    assert stats["items_with_description"] == 2
    assert stats["items_with_metadata"] == 1
    assert stats["coverage"] == 0.6667
    assert stats["confidence"] == {"low": 1, "high": 1}
    assert stats["repeated_description_groups"] == 1
    assert summarize_item_contexts([])["coverage"] == 0


def test_manifest_description_strategy_obeys_strict_schema_contract() -> None:
    def check_object_schema(schema: dict) -> None:
        schema_type = schema.get("type")
        if schema_type == "object" or isinstance(schema_type, list) and "object" in schema_type:
            assert set(schema["required"]) == set(schema["properties"])
            assert schema["additionalProperties"] is False
            for prop in schema["properties"].values():
                check_object_schema(prop)
        if schema_type == "array":
            check_object_schema(schema["items"])

    check_object_schema(SITE_MANIFEST_SCHEMA)
    assert SITE_MANIFEST_SCHEMA["properties"]["description_strategy"]["type"] == ["object", "null"]
