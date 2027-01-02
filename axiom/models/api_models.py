"""Pydantic request/response schemas for the AXIOM REST + WebSocket API (PRD §8)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints


# ── Health ───────────────────────────────────────────────
class ReadyResponse(BaseModel):
    ready: bool
    database: bool
    model_loaded: bool
    worker: bool
    mode: Literal["multi-replica-safe", "single-process"] = "single-process"


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    database: bool
    ebpf_available: bool
    embed_provider: str
    air_gapped: bool


# ── Runtime (eBPF) ───────────────────────────────────────
class TracerStatus(BaseModel):
    enabled: bool  # AXIOM_EBPF_ENABLED
    connected: bool  # the tracer answered a real request


class RuntimeFunction(BaseModel):
    function_id: str
    label: str
    file_path: str
    syscall_count: int
    categories: dict[str, int] = Field(default_factory=dict)  # syscall histogram
    file_access_count: int
    net_connect_count: int
    spawn_count: int
    priv_esc_count: int
    top_paths: list[str] = Field(default_factory=list)  # admins only


class RuntimeResponse(BaseModel):
    tracer: TracerStatus
    functions: list[RuntimeFunction]


# ── Auth ─────────────────────────────────────────────────
class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int


class UserOut(BaseModel):
    id: str
    username: str
    email: str
    role: str


class RefreshRequest(BaseModel):
    refresh_token: str


class LocalLoginRequest(BaseModel):
    email: str
    password: str


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    project_id: str | None = None


class ApiKeyOut(BaseModel):
    id: str
    name: str
    project_id: str | None = None
    last_used: datetime | None = None
    created_at: datetime | None = None


class ApiKeyCreateResponse(BaseModel):
    id: str
    name: str
    api_key: str  # plaintext, shown only once


# ── Projects ─────────────────────────────────────────────
class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    root_path: str = Field(min_length=1)
    languages: list[str] = Field(default_factory=list)


class ProjectOut(BaseModel):
    id: str
    name: str
    root_path: str
    languages: list[str]
    created_at: datetime

    model_config = {"from_attributes": True}


# ── Analysis ─────────────────────────────────────────────
class AnalyzeFileRequest(BaseModel):
    project_id: str
    file_path: str
    force_reembed: bool = False


class AnalyzeSaveRequest(BaseModel):
    project_id: str
    file_path: str
    version: int = Field(ge=0)  # the editor's document version, echoed back


class SavedFunction(BaseModel):
    id: str
    label: str
    start_line: int
    end_line: int
    risk_score: float
    signals: list[str]
    affected: int  # functions in the blast radius; 0 when not computed (not edited)
    callers: list[str]  # the most at risk of them


class RiskChange(BaseModel):
    id: str
    file_path: str
    risk_score: float


class AnalyzeSaveResponse(BaseModel):
    version: int
    graph_version: int
    failed: bool  # the file did not read or parse: these are its previous functions
    functions: list[SavedFunction]
    risk_changes: list[RiskChange]  # functions of other files whose risk moved


class AnalyzeFunctionRequest(BaseModel):
    project_id: str
    function_id: str
    include_guessed: bool = False  # also follow guess-confidence call edges


class BreakRequest(BaseModel):
    project_id: str
    function_id: str


class JobResponse(BaseModel):
    job_id: str
    status: str
    estimated_seconds: int = 15


class JobStatus(BaseModel):
    job_id: str
    project_id: str
    type: str
    status: str
    error: str | None = None
    result: dict[str, Any] | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class BlastRadiusEntry(BaseModel):
    function_id: str
    function_name: str
    file_path: str = ""
    risk_score: float
    failure_path: list[str] = Field(default_factory=list)
    failure_reason: str = ""
    hops: int | None = None
    impact: float | None = None
    path_ids: list[str] = Field(default_factory=list)


class FunctionAnalysis(BaseModel):
    function_id: str
    function_name: str
    risk_score: float
    blast_radius: list[BlastRadiusEntry] = Field(default_factory=list)
    runtime_events: list[dict[str, Any]] = Field(default_factory=list)
    analysis_time_ms: int


# ── Graph ────────────────────────────────────────────────
class GraphNode(BaseModel):
    id: str
    label: str
    risk_score: float
    language: str
    file_path: str
    start_line: int = 0
    end_line: int = 0
    x: float = 0.0
    y: float = 0.0
    # Matched risk-signal names (e.g. "shell_true"), so clients can say *why* without a 2nd call.
    signals: list[str] = Field(default_factory=list)
    test: bool = False  # in a test/fixture file (hidden unless include_tests=true)


class GraphEdge(BaseModel):
    source: str
    target: str
    type: str
    weight: float = 1.0
    confidence: str = "exact"  # exact | import | flow | may | guess


class GraphResponse(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    total_nodes: int
    page: int = 1
    page_size: int = 1000
    version: int = 0
    truncated: bool = False


class FunctionPage(BaseModel):
    items: list[GraphNode]
    total: int
    limit: int
    offset: int


class FileFinding(BaseModel):
    file_path: str
    risk_score: float  # of the riskiest function
    functions: int
    signals: list[str]
    top_id: str
    top_name: str
    top_signals: list[str]


class FileFindingPage(BaseModel):
    items: list[FileFinding]
    total: int
    limit: int
    offset: int


class FunctionRef(BaseModel):
    id: str
    label: str
    file_path: str
    risk_score: float


class FunctionDetail(BaseModel):
    id: str
    label: str
    language: str
    file_path: str
    start_line: int
    end_line: int
    risk_score: float
    signals: dict[str, Any] = Field(default_factory=dict)
    signal_names: list[str] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)
    risk_breakdown: dict[str, float] = Field(default_factory=dict)
    taint: dict[str, str] = Field(default_factory=dict)
    callers: list[FunctionRef] = Field(default_factory=list)
    callees: list[FunctionRef] = Field(default_factory=list)
    # counts before `refs_limit`
    caller_total: int = 0
    callee_total: int = 0


class SimilarFunction(BaseModel):
    function_id: str
    label: str
    file_path: str
    start_line: int
    similarity: float
    risk_score: float


class SimilarResponse(BaseModel):
    semantic: bool  # False: the neighbours only share words with the function
    results: list[SimilarFunction]


class SearchHit(BaseModel):
    function_id: str
    label: str
    file_path: str
    start_line: int
    score: float
    risk_score: float


class SearchResponse(BaseModel):
    semantic: bool  # False: lexical fallback ranking
    hint: str | None = None  # what to do to get semantic ranking
    indexed: int
    total: int
    results: list[SearchHit]


class HealthPoint(BaseModel):
    version: int
    score: float
    created_at: datetime


class HealthScoreResponse(BaseModel):
    current_score: float
    trend_7d: float = 0.0
    trend_30d: float = 0.0
    high_risk_count: int = 0
    medium_risk_count: int = 0
    low_risk_count: int = 0
    history: list[HealthPoint] = []


# ── Patches ──────────────────────────────────────────────


class OverviewFunction(GraphNode):
    loc: int | None = None
    branches: int | None = None


class OverviewResponse(BaseModel):
    health: HealthScoreResponse
    top: list[OverviewFunction]
    total: int  # functions outside test files
    insights: dict[str, Any] | None


class PatchOut(BaseModel):
    patch_id: str
    function_id: str | None
    pattern: str
    confidence: float
    original: str
    patched: str
    verified: bool
    test_results: dict[str, Any] = Field(default_factory=dict)
    line: int | None = None
    diff: str | None = None
    description: str | None = None
    file_path: str | None = None
    status: str = "pending"
    source: str = "template"  # "template" or "llm" (a local model wrote it)
    created_at: datetime | None = None


class PatchGenerateRequest(BaseModel):
    file_path: str = Field(min_length=1)


# ── Insights ─────────────────────────────────────────────
_NoNul = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]


class ImpactRequest(BaseModel):
    """Changed files (project-relative or absolute) and/or function ids to map to tests.

    `base` is a git ref to compare with; without it any changed source file means run_all.
    `coverage` adds tests from per-test coverage recorded by `axiom impact --record-coverage`.
    """

    base: _NoNul | None = Field(None, min_length=1, max_length=200)
    changed_files: list[_NoNul] = Field(default_factory=list, max_length=5000)
    changed_function_ids: list[str] = Field(default_factory=list, max_length=20000)
    coverage: bool = False  # also use the recorded `.coverage` of the project; needs `base`
    mode: Literal["safe", "fast"] = "safe"  # fast narrows with coverage and can miss tests


class FsDir(BaseModel):
    name: str
    path: str


class FsDirs(BaseModel):
    path: str
    parent: str | None
    dirs: list[FsDir]
    roots: list[str]
