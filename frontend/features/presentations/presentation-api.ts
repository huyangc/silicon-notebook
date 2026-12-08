import { requestBlob, requestJson, requestVoid } from "../../app/api-client";

export const PRESENTATION_INPUT_LIMITS = {
  instructions: 1_000,
  title: 120,
  subtitle: 200,
  keyPoints: 8,
  visualNotes: 500,
  speakerNotes: 2_000,
} as const;

export type PresentationStylePreset = {
  id: string;
  name: string;
  description: string;
  visual_style: string;
  mode: string;
  recommended_page_range: string;
};

export type PresentationModeOption = { id: string; name: string; description: string };
export type PresentationVisualStyleOption = PresentationModeOption & { group: string };

export type PresentationRetrievalLevel = "light" | "standard" | "deep";
export type PresentationRetrievalLevelOption = {
  id: PresentationRetrievalLevel;
  name: string;
  description: string;
  max_searches: number;
  max_images: number;
};

export type PresentationCatalogResponse = {
  permitted?: boolean;
  available: boolean;
  unavailable_reason: string;
  llm_ready: boolean;
  presets: PresentationStylePreset[];
  visual_styles: PresentationVisualStyleOption[];
  modes: PresentationModeOption[];
  default_preset_id: string;
  max_slides: number;
  supports_notebook_retrieval?: boolean;
  retrieval_levels?: PresentationRetrievalLevelOption[];
  default_retrieval_level?: PresentationRetrievalLevel;
};

export type PresentationStyleConfig = {
  preset_id: string;
  visual_style: string;
  mode: string;
  page_range: "auto" | "compact" | "standard" | "detailed";
  target_pages?: number | null;
  canvas_format: "ppt169" | "ppt43";
  generation_flow: "direct" | "outline_first";
  with_notes: boolean;
  native_charts_and_tables: boolean;
  custom_instructions: string;
  notebook_retrieval_enabled?: boolean;
  notebook_retrieval_level?: PresentationRetrievalLevel;
};

export type PresentationCreateFromAnswerRequest = Partial<PresentationStyleConfig> & { answer_id: string };

export type PresentationSlideOutline = {
  slide_id?: string;
  page_number: number;
  role: "cover" | "toc" | "section" | "content" | "ending";
  title: string;
  key_points: string[];
  visual_notes: string;
  image_refs: string[];
  speaker_notes: string;
};

export type PresentationOutlineUpdateRequest = {
  title: string;
  subtitle: string;
  slides: PresentationSlideOutline[];
};
export type PresentationOutline = PresentationOutlineUpdateRequest & { palette: Record<string, string> };

export type PresentationFrameworkUpdateRequest = PresentationOutlineUpdateRequest & {
  visual_style?: string;
  mode?: string;
  canvas_format?: "" | PresentationStyleConfig["canvas_format"];
  supplement_from_notebook?: boolean;
};

export type PresentationSlidePreview = {
  page_number: number;
  title: string;
  role: string;
  speaker_notes: string;
  has_preview: boolean;
  can_revert?: boolean;
  revision?: number;
};

export type PresentationSlideReviseRequest = {
  instruction: string;
  supplement_from_notebook?: boolean;
  supplement_query?: string;
};

export type PresentationSummary = {
  id: string;
  notebook_id: string;
  answer_id: string;
  title: string;
  status: "planning" | "outline_ready" | "generating" | "done" | "failed" | "cancelled";
  stage: string;
  completed_pages: number;
  total_pages: number;
  style_config: PresentationStyleConfig;
  outline: PresentationOutline | null;
  slides: PresentationSlidePreview[];
  download_ready: boolean;
  pptx_filename: string;
  error_code: string;
  user_message: string;
  revision_notice?: string;
  created_at: string;
  updated_at: string;
  run_started_at?: string;
};

export type PresentationSourceCitation = {
  label: string;
  source_id: string;
  element_id: string;
  source_file_name: string;
  location_label: string;
  quoted_span: string;
};

export type PresentationSourceMaterials = {
  kind: "answer";
  question: string;
  answer: string;
  citations: PresentationSourceCitation[];
  image_count: number;
};

export type PresentationActivityItem = { timestamp: string; stage: string; message: string };

export type PresentationDetail = PresentationSummary & {
  source_materials?: PresentationSourceMaterials | null;
  activity_log?: PresentationActivityItem[];
};

export function isRunningPresentation(job: PresentationSummary) {
  return job.status === "planning" || job.status === "generating";
}

const tag = "presentation";
const notebookPath = (notebookId: string) => `/notebooks/${encodeURIComponent(notebookId)}/presentations`;
const jobPath = (notebookId: string, presentationId: string) =>
  `${notebookPath(notebookId)}/${encodeURIComponent(presentationId)}`;

export function fetchPresentationCatalog(signal?: AbortSignal) {
  return requestJson<PresentationCatalogResponse>("/presentations/catalog", { tag, signal });
}

export function listNotebookPresentations(notebookId: string, signal?: AbortSignal): Promise<PresentationSummary[]> {
  return requestJson<PresentationSummary[]>(notebookPath(notebookId), { tag: "presentations", signal });
}

export function listAnswerPresentations(notebookId: string, answerId: string, signal?: AbortSignal) {
  return requestJson<PresentationSummary[]>(`${notebookPath(notebookId)}?answer_id=${encodeURIComponent(answerId)}`, { tag, signal });
}

export function createPresentationFromAnswer(notebookId: string, payload: PresentationCreateFromAnswerRequest) {
  return requestJson<PresentationDetail>(`${notebookPath(notebookId)}/from-answer`, {
    tag, method: "POST", body: JSON.stringify(payload),
  });
}

export function fetchPresentationDetail(notebookId: string, presentationId: string, signal?: AbortSignal) {
  return requestJson<PresentationDetail>(jobPath(notebookId, presentationId), { tag, signal });
}

export function confirmPresentationOutline(notebookId: string, presentationId: string, payload: PresentationOutlineUpdateRequest) {
  return requestJson<PresentationDetail>(`${jobPath(notebookId, presentationId)}/confirm-outline`, {
    tag, method: "POST", body: JSON.stringify(payload),
  });
}

export function cancelPresentation(notebookId: string, presentationId: string) {
  return requestJson<PresentationDetail>(`${jobPath(notebookId, presentationId)}/cancel`, { tag, method: "POST" });
}

export function retryPresentation(notebookId: string, presentationId: string) {
  return requestJson<PresentationDetail>(`${jobPath(notebookId, presentationId)}/retry`, { tag, method: "POST" });
}

export function updatePresentationFramework(notebookId: string, presentationId: string, payload: PresentationFrameworkUpdateRequest) {
  return requestJson<PresentationDetail>(`${jobPath(notebookId, presentationId)}/framework`, {
    tag, method: "POST", body: JSON.stringify(payload),
  });
}

export function revisePresentationSlide(notebookId: string, presentationId: string, pageNumber: number, payload: PresentationSlideReviseRequest) {
  return requestJson<PresentationDetail>(`${jobPath(notebookId, presentationId)}/slides/${pageNumber}/revise`, {
    tag, method: "POST", body: JSON.stringify(payload),
  });
}

export function revertPresentationSlide(notebookId: string, presentationId: string, pageNumber: number) {
  return requestJson<PresentationDetail>(`${jobPath(notebookId, presentationId)}/slides/${pageNumber}/revert`, { tag, method: "POST" });
}

export function deletePresentation(notebookId: string, presentationId: string) {
  return requestVoid(jobPath(notebookId, presentationId), { tag, method: "DELETE" });
}

export function fetchPresentationSlidePreviewBlob(notebookId: string, presentationId: string, pageNumber: number, signal?: AbortSignal) {
  return requestBlob(`${jobPath(notebookId, presentationId)}/slides/${pageNumber}/preview`, { tag, signal });
}

export function downloadPresentationPptxBlob(notebookId: string, presentationId: string, signal?: AbortSignal) {
  return requestBlob(`${jobPath(notebookId, presentationId)}/download`, { tag, signal });
}
