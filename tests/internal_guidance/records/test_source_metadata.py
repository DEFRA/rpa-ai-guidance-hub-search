"""What the CMS says about a guide."""

from app.internal_guidance.records import source_metadata

GUIDE = source_metadata.GuideMetadata(
    version_number="2.1",
    schemes=("Sustainable Farming Incentive",),
    scheme_year=2026,
    systems=("Rural Payments service",),
    audience=("Farmers", "Agents"),
    guidance_types=("Process guide",),
    owner="Schemes team",
)


class TestGuideMetadata:
    def test_reads_back_as_it_was_stored(self):
        assert source_metadata.GuideMetadata.from_record(GUIDE.to_record()) == GUIDE

    def test_is_stored_with_snake_case_keys_and_lists(self):
        assert GUIDE.to_record() == {
            "version_number": "2.1",
            "schemes": ["Sustainable Farming Incentive"],
            "scheme_year": 2026,
            "systems": ["Rural Payments service"],
            "audience": ["Farmers", "Agents"],
            "guidance_types": ["Process guide"],
            "owner": "Schemes team",
        }

    def test_reads_absent_fields_as_empty(self):
        assert source_metadata.GuideMetadata.from_record({}) == (
            source_metadata.GuideMetadata.empty()
        )

    def test_ignores_fields_it_does_not_know(self):
        stored = {**GUIDE.to_record(), "goal": "Not kept."}

        assert source_metadata.GuideMetadata.from_record(stored) == GUIDE


class TestOf:
    def test_reads_a_source_types_record(self):
        assert source_metadata.of(GUIDE.to_record()) == GUIDE

    def test_reads_no_record_as_empty(self):
        assert source_metadata.of(None) == (source_metadata.GuideMetadata.empty())
