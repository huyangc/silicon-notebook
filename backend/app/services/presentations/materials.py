from app.models.ask import AskEvidenceItem
from app.models.presentations import PresentationSourceCitation


def evidence_citation(item: AskEvidenceItem, notebook_id: str) -> dict | None:
    anchor = item.anchor
    if anchor is None or anchor.notebook_id not in ("", notebook_id):
        return None
    return PresentationSourceCitation(
        label=anchor.label, source_id=anchor.source_id, element_id=anchor.element_id,
        source_file_name=anchor.source_file_name or anchor.source_title,
        location_label=anchor.location_label, quoted_span=anchor.snippet or item.text,
    ).model_dump(mode="json")


def citation_identity(citation: dict) -> tuple:
    return tuple(citation.get(field, "") for field in (
        "source_id", "element_id", "location_label", "quoted_span",
    ))
