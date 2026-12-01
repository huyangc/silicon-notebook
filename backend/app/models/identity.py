from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from app.domain.memory_suggest_contracts import MemoryMode

# Closed value domains for the per-user search/answer style preference
# document. They LIVE here (the models layer) rather than in
# ``app.services.search_profile`` because the domain-model boundary guard
# (``test_model_domain_boundaries``) forbids ``app.models`` importing
# ``app.services`` — and both layers need these: the wire models below
# validate requests against them, and the service module validates stored
# documents against the SAME sets (it imports them from here; services →
# models is the allowed direction). Definitions and prose contract stay
# documented in ``app.services.search_profile``'s module docstring.
ANSWER_LANGUAGE_VALUES: frozenset[str] = frozenset({"auto", "zh", "en"})
ANSWER_SHAPE_VALUES: frozenset[str] = frozenset(
    {"auto", "bullets", "table_first", "prose"}
)
ANSWER_DETAIL_VALUES: frozenset[str] = frozenset({"auto", "concise", "detailed"})
#: Bounds for the user-authored ``domain_terms`` list. Exact values are
#: registered only in ``docs/product-and-api*.md`` (numeric-limit red line).
SEARCH_PROFILE_DOMAIN_TERMS_MAX = 10
SEARCH_PROFILE_DOMAIN_TERM_MAX_CHARS = 32


class UserProfile(BaseModel):
    # Only the async authentication dependency may certify a freshly read mode.
    # Never serialized, accepted from a request, or projected to the SDK.
    _memory_mode_epoch: int | None = PrivateAttr(default=None)
    id: str
    email: str
    display_name: str
    role: str
    username: str = ""
    memory_mode: str = "manual"
    domain_focus: List[str] = Field(default_factory=list)
    ui_mode: str = "auto"
    #: Agentic Memory P3 (T6) — the per-user search/answer style preference
    #: document (``user_profiles.search_profile_json``, parsed). ``None``
    #: means "the user has never set a preference and no inference job has
    #: ever written one" — same NULL-means-unset contract as ``ui_mode``,
    #: but represented as an optional structured dict instead of a string
    #: default, since a per-field ``{value, origin, updated_at}`` shape has
    #: no single sentinel to fall back to. See
    #: ``app.services.search_profile`` for the document contract.
    search_profile: Optional[Dict[str, Any]] = None


class UiModeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ui_mode: Literal["auto", "advanced"]


class MemoryModeUpdate(BaseModel):
    """``PATCH /me/memory-mode`` request body (auto user-memory, plan G14).

    ``memory_mode`` is validated as a Literal here only — ``UserProfile.
    memory_mode`` stays ``str`` and the stores fold unknown stored values to
    ``manual`` (G27). ``delete_unadopted`` is honoured only when switching to
    ``manual``: it deletes the user's suggestions still waiting for review
    (``candidate``), never the dismissed or expired ones.
    """

    model_config = ConfigDict(extra="forbid")

    memory_mode: MemoryMode
    delete_unadopted: bool = False


class MemoryModeResponse(BaseModel):
    """``PATCH /me/memory-mode`` 200: the caller's profile with the mode now
    stored, and how many suggestions still waiting for review this request
    deleted (0 unless ``delete_unadopted`` was set while turning off)."""

    user: UserProfile
    deleted_suggestion_count: int = 0


#: Wire-level Literal restatements of search_profile.py's closed value
#: domains, kept in sync by the assertions below — same "duplicate as a
#: Literal, then assert the two agree" idiom `agent_profile.py`'s
#: `UnderstandingLabel` already uses, so a value added in one place and not
#: the other fails at import time instead of the wire model silently
#: accepting (or rejecting) a value the store-layer validator disagrees with.
AnswerLanguage = Literal["auto", "zh", "en"]
AnswerShape = Literal["auto", "bullets", "table_first", "prose"]
AnswerDetail = Literal["auto", "concise", "detailed"]
assert set(AnswerLanguage.__args__) == ANSWER_LANGUAGE_VALUES, (
    "AnswerLanguage and ANSWER_LANGUAGE_VALUES must name exactly the same values"
)
assert set(AnswerShape.__args__) == ANSWER_SHAPE_VALUES, (
    "AnswerShape and ANSWER_SHAPE_VALUES must name exactly the same values"
)
assert set(AnswerDetail.__args__) == ANSWER_DETAIL_VALUES, (
    "AnswerDetail and ANSWER_DETAIL_VALUES must name exactly the same values"
)


class SearchProfileUpdate(BaseModel):
    """``PATCH /me/search-profile`` request body.

    Every field is ``Optional`` with a default of ``None`` — but ``None`` is
    NOT "leave unchanged". The route handler distinguishes "field omitted
    from the request body" (leave that field alone) from "field sent as
    ``null``" (clear that field) via ``model_fields_set``, which pydantic
    populates with exactly the field names that were present in the payload
    regardless of what value they carried. A field absent from
    ``model_fields_set`` is never touched; one present with value ``None``
    is passed through to ``search_profile.merge_field`` as a clear.
    """

    model_config = ConfigDict(extra="forbid")

    answer_language: Optional[AnswerLanguage] = None
    answer_shape: Optional[AnswerShape] = None
    answer_detail: Optional[AnswerDetail] = None
    domain_terms: Optional[List[str]] = None

    @field_validator("domain_terms")
    @classmethod
    def _validate_domain_terms(cls, value: "List[str] | None") -> "List[str] | None":
        if value is None:
            return value
        if len(value) > SEARCH_PROFILE_DOMAIN_TERMS_MAX:
            raise ValueError(
                f"at most {SEARCH_PROFILE_DOMAIN_TERMS_MAX} domain terms are allowed"
            )
        cleaned: List[str] = []
        for term in value:
            trimmed = term.strip()
            if not trimmed or len(trimmed) > SEARCH_PROFILE_DOMAIN_TERM_MAX_CHARS:
                raise ValueError(
                    "each domain term must be 1.."
                    f"{SEARCH_PROFILE_DOMAIN_TERM_MAX_CHARS} characters after trimming"
                )
            cleaned.append(trimmed)
        return cleaned


class AgentProfile(BaseModel):
    id: str
    owner_id: str
    name: str
    description: str = ""
    status: Literal["active", "revoked"] = "active"
    created_at: str
    updated_at: str


class AgentProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)


class AgentProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=500)
    status: Optional[Literal["active", "revoked"]] = None


class AgentTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_profile_id: str
    scopes: List[str] = Field(default_factory=list)
    default_notebook_id: str = Field(min_length=1)
    notebook_ids: List[str] = Field(default_factory=list)
    expires_at: Optional[str] = None
    allow_answer_links: bool = False


def _same_expiry(left: Optional[str], right: Optional[str]) -> bool:
    """Compare two stored/echoed expiry values as instants.

    SQLite echoes the normalized ``...Z`` form while PostgreSQL echoes an
    offset form, so string equality would report a false conflict."""
    if not left or not right:
        return not left and not right
    try:
        return datetime.fromisoformat(left) == datetime.fromisoformat(right)
    except ValueError:
        return left == right


class AgentTokenAccess(BaseModel):
    """A token's access configuration exactly as a client last read it."""

    model_config = ConfigDict(extra="forbid")

    scopes: List[str]
    default_notebook_id: str = Field(min_length=1)
    notebook_ids: List[str]
    expires_at: Optional[str]
    allow_answer_links: bool = False

    def matches(self, token: "AgentTokenSummary") -> bool:
        return (
            set(self.scopes) == set(token.scopes)
            and self.default_notebook_id == token.default_notebook_id
            and set(self.notebook_ids) == set(token.notebook_ids)
            and _same_expiry(self.expires_at, token.expires_at)
            and self.allow_answer_links == token.allow_answer_links
        )


class AgentTokenAccessUpdate(BaseModel):
    """``PUT /agent-tokens/{token_id}/access`` request body.

    A whole-object replace of the token's access configuration, so every
    access field is required — none has a default a caller could omit and
    silently narrow (or widen) scopes/notebooks by accident. ``expires_at``
    still carries its ``Optional`` type (``null`` clears the expiry) but no
    default value, so the field itself must be present in the payload;
    leaving it out entirely is a 422, not "leave unchanged" (there is no
    partial-update semantics here, unlike ``AgentProfileUpdate``).

    ``expected`` is an optional compare-and-swap precondition: the access
    configuration the editor started from. When present and the stored
    configuration has changed since, the write is refused (409) instead of
    silently restoring a permission another session just removed.
    """

    model_config = ConfigDict(extra="forbid")

    scopes: List[str]
    default_notebook_id: str = Field(min_length=1)
    notebook_ids: List[str]
    expires_at: Optional[str]
    allow_answer_links: bool
    expected: Optional[AgentTokenAccess] = None


class AgentTokenSummary(BaseModel):
    id: str
    agent_profile_id: str
    profile_name: str
    scopes: List[str] = Field(default_factory=list)
    default_notebook_id: str = Field(min_length=1)
    notebook_ids: List[str] = Field(default_factory=list)
    expires_at: Optional[str] = None
    revoked_at: Optional[str] = None
    last_used_at: Optional[str] = None
    created_at: str
    # The plaintext is stored (issued after plaintext storage shipped) and the
    # token is not revoked: ``GET /agent-tokens/{id}/secret`` can return it.
    # The list never carries the plaintext itself.
    copyable: bool = False
    allow_answer_links: bool = False


class AgentTokenSecret(BaseModel):
    token: str


class AgentTokenIssued(BaseModel):
    id: str
    token: str
    agent_profile_id: str
    scopes: List[str] = Field(default_factory=list)
    default_notebook_id: str = Field(min_length=1)
    notebook_ids: List[str] = Field(default_factory=list)
    expires_at: Optional[str] = None
    created_at: str
    allow_answer_links: bool = False


class AgentPrincipal(BaseModel):
    profile_id: str
    profile_name: str
    owner_id: str
    owner_display_name: str | None = None
    owner_role: str | None = None
    scopes: List[str] = Field(default_factory=list)
    default_notebook_id: str = Field(min_length=1)
    notebook_ids: List[str] = Field(default_factory=list)
    token_id: str
    allow_answer_links: bool = False


class AuthRequest(BaseModel):
    username: str
    password: str


class AuthResult(BaseModel):
    token: str
    user: UserProfile


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_password: str
    new_password: str
