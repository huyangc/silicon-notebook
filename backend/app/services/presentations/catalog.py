from pathlib import Path

from app.models.presentations import (
    NotebookRetrievalLevel,
    PresentationCreateFromAnswerRequest,
    PresentationModeOption,
    PresentationRetrievalLevelOption,
    PresentationStyleConfig,
    PresentationStylePreset,
    PresentationVisualStyleOption,
)

DEFAULT_PRESET_ID = "engineering_blueprint"
DEFAULT_RETRIEVAL_LEVEL: NotebookRetrievalLevel = "standard"
RETRIEVAL_LEVELS = (
    PresentationRetrievalLevelOption(
        id="light", name="轻量补充", description="仅补关键缺口，速度更快", max_searches=4, max_images=6,
    ),
    PresentationRetrievalLevelOption(
        id="standard", name="标准均衡", description="兼顾内容完整度与耗时", max_searches=10, max_images=12,
    ),
    PresentationRetrievalLevelOption(
        id="deep", name="深度核查", description="充分查证细节与原图，耗时较长", max_searches=18, max_images=18,
    ),
)
_RETRIEVAL_LEVELS_BY_ID = {level.id: level for level in RETRIEVAL_LEVELS}

_PRESET_ROWS = (
    ("engineering_blueprint", "工程蓝图与架构深潜", "讲清系统分层、接口和工程权衡。", "blueprint", "instructional", "detailed"),
    ("executive_decision", "管理层决策汇报", "先给建议，再交代依据、风险和下一步。", "swiss-minimal", "pyramid", "compact"),
    ("data_review", "高密度数据与实验复盘", "对照实验条件、数据差异及可重复的结论。", "data-journalism", "briefing", "standard"),
    ("academic_reading", "学术论文与组会导读", "依次解读研究问题、方法、发现与局限。", "editorial", "instructional", "detailed"),
    ("dark_showcase", "深色科技成果展示", "突出成果、对比和关键演示。", "dark-tech", "showcase", "standard"),
    ("clean_training", "清爽教学与培训讲义", "用分步说明和示例帮助学习。", "soft-rounded", "instructional", "standard"),
)
PRESETS = tuple(
    PresentationStylePreset(
        id=id_, name=name, description=description, visual_style=style,
        mode=mode, recommended_page_range=page_range,
    )
    for id_, name, description, style, mode, page_range in _PRESET_ROWS
)
VISUAL_STYLES = tuple(
    PresentationVisualStyleOption(id=id_, name=name, group=group, description=description)
    for id_, name, group, description in (
        ("swiss-minimal", "瑞士极简", "现代", "以网格和清晰的文字层次组织内容。"),
        ("soft-rounded", "柔和圆角", "现代", "采用柔和色彩和圆角卡片。"),
        ("glassmorphism", "玻璃质感", "现代", "用半透明叠层表现空间关系。"),
        ("dark-tech", "深色科技", "现代", "在深色背景上突出关键数字与结构。"),
        ("blueprint", "工程蓝图", "信息设计", "用网格、标线和图解呈现工程细节。"),
        ("editorial", "编辑排版", "信息设计", "采用杂志式栏格和大标题。"),
        ("photo-editorial", "摄影编辑", "信息设计", "围绕来源图片编排文字。"),
        ("data-journalism", "数据新闻", "信息设计", "用可读的图表、标注和对比讲述数据。"),
        ("brutalist", "粗野主义", "表现", "使用硬边块面和粗体字形成对比。"),
        ("memphis", "孟菲斯", "表现", "以明快几何图形和跳色组织重点。"),
        ("zine", "独立刊物", "表现", "用拼贴和错落排版表达观点。"),
        ("vintage-poster", "复古海报", "表现", "以有限色板和醒目字形强调主题。"),
        ("paper-cut", "剪纸", "手工", "用层叠色块和剪纸轮廓表现结构。"),
        ("sketch-notes", "手绘笔记", "手工", "用速写线条和注释串联要点。"),
        ("ink-notes", "墨线笔记", "手工", "采用墨线和留白呈现推导。"),
        ("chalkboard", "粉笔黑板", "手工", "用深底和粉笔笔触分步讲解。"),
        ("ink-wash", "水墨", "手工", "以疏密、留白和淡墨营造层次。"),
        ("pixel-art", "像素艺术", "表现", "在像素网格中构建图形和重点。"),
    )
)
MODES = tuple(
    PresentationModeOption(id=id_, name=name, description=description)
    for id_, name, description in (
        ("pyramid", "金字塔论证", "结论先行，按层展开论据。"),
        ("narrative", "叙事", "沿时间或因果关系推进。"),
        ("instructional", "教学讲解", "按概念、步骤和示例循序展开。"),
        ("showcase", "成果展示", "用亮点、展示和结果串联。"),
        ("briefing", "简报", "以要点和数据快速交代现状。"),
    )
)
_PRESETS_BY_ID = {preset.id: preset for preset in PRESETS}
_STYLES_BY_ID = {style.id: style for style in VISUAL_STYLES}
_MODES_BY_ID = {mode.id: mode for mode in MODES}
_REFERENCE_CHARS = 16000
_PLAN_REFERENCE_CHARS = 1800


def retrieval_budget_for(level: str) -> tuple[int, int]:
    option = _RETRIEVAL_LEVELS_BY_ID[level]
    return option.max_searches, option.max_images


def resolve_style_config(req: PresentationCreateFromAnswerRequest, *, max_slides: int = 30) -> PresentationStyleConfig:
    if req.target_pages is not None and not 3 <= req.target_pages <= max_slides:
        raise ValueError("target page count is outside the allowed range")
    preset = _PRESETS_BY_ID.get(req.preset_id)
    if preset is None:
        raise ValueError("unknown presentation preset")
    style = req.visual_style or preset.visual_style
    mode = req.mode or preset.mode
    if style not in _STYLES_BY_ID or mode not in _MODES_BY_ID:
        raise ValueError("unknown presentation visual style or mode")
    return PresentationStyleConfig(
        **req.model_dump(exclude={"answer_id", "visual_style", "mode"}),
        visual_style=style, mode=mode,
    )


def _selected_guidance(visual_style: str, mode: str) -> dict[str, tuple[str, str]]:
    style = _STYLES_BY_ID.get(visual_style)
    argument = _MODES_BY_ID.get(mode)
    return {
        "visual_style": (
            f"visual-styles/{style.id}.md" if style else "",
            style.description if style else "使用清楚一致的版式。",
        ),
        "mode": (
            f"modes/{argument.id}.md" if argument else "",
            argument.description if argument else "围绕回答中的结论与证据组织内容。",
        ),
    }


def _read_guidance(
    skill_dir: Path, inputs: dict[str, tuple[str, str]], max_chars: int,
) -> dict[str, str]:
    references = (skill_dir / "references").resolve()
    guidance = {}
    for key, (relative, fallback) in inputs.items():
        try:
            path = (references / relative).resolve()
            if relative and path.is_relative_to(references) and path.is_file():
                with path.open(encoding="utf-8") as stream:
                    guidance[key] = stream.read(max_chars).strip() or fallback
                    continue
        except (OSError, RuntimeError, UnicodeError):
            pass
        guidance[key] = fallback
    return guidance


def load_plan_guidance(skill_dir: Path, visual_style: str, mode: str) -> dict[str, str]:
    return _read_guidance(skill_dir, _selected_guidance(visual_style, mode), _PLAN_REFERENCE_CHARS)


def load_skill_guidance(skill_dir: Path, visual_style: str, mode: str) -> dict[str, str]:
    inputs = _selected_guidance(visual_style, mode)
    inputs.update({
        "standards": ("shared-standards-core.md", "保持画布统一、文字可读、对比清晰。"),
        "semantic_svg": ("semantic-svg.md", "使用可编辑的形状和文本，保留语义分组。"),
    })
    return _read_guidance(skill_dir, inputs, _REFERENCE_CHARS)
