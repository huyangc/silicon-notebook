from typing import Literal

from pydantic import BaseModel, Field

NotebookRetrievalLevel = Literal["light", "standard", "deep"]


class PresentationStylePreset(BaseModel):
    id: str
    name: str
    description: str
    visual_style: str
    mode: str
    recommended_page_range: str


class PresentationVisualStyleOption(BaseModel):
    id: str
    name: str
    group: str
    description: str


class PresentationModeOption(BaseModel):
    id: str
    name: str
    description: str


class PresentationRetrievalLevelOption(BaseModel):
    id: NotebookRetrievalLevel
    name: str
    description: str
    max_searches: int
    max_images: int


class PresentationCatalogResponse(BaseModel):
    permitted: bool = True
    available: bool
    unavailable_reason: str
    llm_ready: bool
    presets: list[PresentationStylePreset]
    visual_styles: list[PresentationVisualStyleOption]
    modes: list[PresentationModeOption]
    default_preset_id: str
    max_slides: int
    supports_notebook_retrieval: bool = False
    retrieval_levels: list[PresentationRetrievalLevelOption] = Field(default_factory=list)
    default_retrieval_level: NotebookRetrievalLevel = "standard"


class PresentationStyleConfig(BaseModel):
    preset_id: str
    visual_style: str
    mode: str
    page_range: Literal["auto", "compact", "standard", "detailed"]
    target_pages: int | None = Field(None, ge=3, le=30)
    canvas_format: Literal["ppt169", "ppt43"]
    generation_flow: Literal["direct", "outline_first"]
    with_notes: bool
    native_charts_and_tables: bool
    custom_instructions: str = ""
    notebook_retrieval_enabled: bool = True
    notebook_retrieval_level: NotebookRetrievalLevel = "standard"


class PresentationCreateFromAnswerRequest(BaseModel):
    answer_id: str
    preset_id: str = "engineering_blueprint"
    visual_style: str = ""
    mode: str = ""
    page_range: Literal["auto", "compact", "standard", "detailed"] = "auto"
    target_pages: int | None = Field(None, ge=3, le=30)
    canvas_format: Literal["ppt169", "ppt43"] = "ppt169"
    generation_flow: Literal["direct", "outline_first"] = "outline_first"
    with_notes: bool = True
    native_charts_and_tables: bool = True
    custom_instructions: str = Field("", max_length=1000)
    notebook_retrieval_enabled: bool = True
    notebook_retrieval_level: NotebookRetrievalLevel = "standard"


class PresentationSlideOutline(BaseModel):
    slide_id: str = Field("", max_length=64)
    page_number: int = Field(..., ge=1)
    role: Literal["cover", "toc", "section", "content", "ending"] = "content"
    title: str = Field(..., min_length=1, max_length=120)
    key_points: list[str] = Field(default_factory=list, max_length=8)
    visual_notes: str = Field("", max_length=500)
    image_refs: list[str] = Field(default_factory=list, max_length=4)
    speaker_notes: str = Field("", max_length=2000)


class PresentationOutline(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    subtitle: str = Field("", max_length=200)
    palette: dict[str, str] = Field(default_factory=dict)
    slides: list[PresentationSlideOutline] = Field(..., min_length=1)


class PresentationOutlineUpdateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    subtitle: str = Field("", max_length=200)
    slides: list[PresentationSlideOutline] = Field(..., min_length=1)


class PresentationFrameworkUpdateRequest(PresentationOutlineUpdateRequest):
    visual_style: str = ""
    mode: str = ""
    canvas_format: Literal["", "ppt169", "ppt43"] = ""
    supplement_from_notebook: bool = False


class PresentationSlidePreview(BaseModel):
    page_number: int
    title: str
    role: str
    speaker_notes: str
    has_preview: bool
    can_revert: bool = False
    revision: int = 0


class PresentationSlideReviseRequest(BaseModel):
    instruction: str = Field(..., min_length=1, max_length=1000)
    supplement_from_notebook: bool = False
    supplement_query: str = Field("", max_length=300)


class PresentationSummary(BaseModel):
    id: str
    notebook_id: str
    answer_id: str
    title: str
    status: Literal["planning", "outline_ready", "generating", "done", "failed", "cancelled"]
    stage: str
    completed_pages: int
    total_pages: int
    style_config: PresentationStyleConfig
    outline: PresentationOutline | None = None
    slides: list[PresentationSlidePreview] = Field(default_factory=list)
    download_ready: bool = False
    pptx_filename: str = ""
    error_code: str = ""
    user_message: str = ""
    revision_notice: str = ""
    created_at: str
    updated_at: str
    run_started_at: str = ""


class PresentationSourceCitation(BaseModel, frozen=True):
    label: str = ""
    source_id: str = ""
    element_id: str = ""
    source_file_name: str = ""
    location_label: str = ""
    quoted_span: str = ""


class PresentationSourceMaterials(BaseModel, frozen=True):
    kind: Literal["answer"] = "answer"
    question: str = ""
    answer: str = ""
    citations: list[PresentationSourceCitation] = Field(default_factory=list)
    image_count: int = 0


class PresentationActivityItem(BaseModel):
    timestamp: str
    stage: str
    message: str


class PresentationDetail(PresentationSummary):
    source_materials: PresentationSourceMaterials | None = None
    activity_log: list[PresentationActivityItem] = Field(default_factory=list)
