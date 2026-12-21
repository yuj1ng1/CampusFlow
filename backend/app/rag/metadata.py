"""从公文题名和首节推断检索偏好，授权始终由 MySQL 决定。"""

import re
import unicodedata
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict

from backend.app.core.mcp_contract import AwardScope, DocCategory, SearchFilters

DocKind = Literal["standalone", "compendium", "notice", "reference"]
# 先识别具体业务，避免“竞赛综测加分”“推免接收专业”等复合题名落在次要主题。
_CATEGORIES: tuple[tuple[DocCategory, str], ...] = (
    ("calendar", r"校历|学年历|教学日历|寒暑假安排"),
    ("workflow", r"流程图|办理流程|办事指南|审批表|处置指引"),
    ("major_transfer", r"转专业|专业分流|转入专业"),
    ("postgrad_recommend", r"推免|免试攻读|推荐免试"),
    ("scholarship", r"奖学金|评优评奖|学生奖励"),
    ("financial_aid", r"助学|资助|经济困难|勤工|学费减免"),
    ("competition", r"竞赛|创新创业|创新学分|学科比赛"),
    ("comprehensive_eval", r"综测|(?:综合(?:素质)?|素质综合)(?:测评|评价|考评)"),
    ("degree", r"学位"),
    ("academic_status", r"学籍|学历|休学|复学|退学|结业|毕业资格"),
    ("course_exam", r"课程考核|考试|补考|缓考|成绩|绩点|重修|免修|学分认定"),
    ("teaching_ops", r"教学|培养方案|选课|排课|调课|开课"),
)
_HISTORICAL = re.compile(r"历史(?:版本?|文件|网页|资料)|旧(?:版本?|规)|原版本?|已?废止|已失效|已作废")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


class DocMetadata(BaseModel):
    """旧索引和新载荷共用的只读文档描述，未知年份不做猜测。"""

    model_config = ConfigDict(frozen=True)
    category: DocCategory
    doc_kind: DocKind
    effective_year: int | None
    is_historical: bool
    award_scope: AwardScope


def infer_category(text: str) -> DocCategory:
    """文档题名和检索子问题共用类别词表，不能识别时不收窄检索。"""
    for category, pattern in _CATEGORIES:
        if re.search(pattern, text):
            return category
    return "general"


def _kind(title: str) -> DocKind:
    if re.search(r"节选|摘录|选摘", title):
        return "standalone"
    if re.search(r"手册|汇编|制度集|文件集", title):
        return "compendium"
    if re.search(r"名额.*表|目录|清单|一览表", title):
        return "reference"
    if re.search(r"通知|公告|安排表?|校历|日历|通告", title) and not re.search(
        r"(?:办法|细则|规定|条例).*(?:印发|发布)通知", title
    ):
        return "notice"
    return "standalone"


def _award_scope(title: str) -> AwardScope:
    if "国家励志" in title:
        return "general" if "国家奖学金" in title else "national_inspirational"
    if "国家奖学金" in title:
        return "national"
    if re.search(r"校(?:级|内)?(?:综合|优秀学生)?奖学金|综合奖学金|(?:本专科生|本科生|学生)奖学金评定", title):
        return "school_comprehensive"
    return "general"


def infer_metadata(
    title: str,
    section: str | None = None,
    first_text: str = "",
) -> DocMetadata:
    """仅缓存有限的首节信息，标题或首块变化后自动使用新键。"""
    return _infer(title, section or "", first_text[:160])


@lru_cache(maxsize=512)
def _infer(
    title: str,
    section: str,
    excerpt: str,
) -> DocMetadata:
    def compact(value: str) -> str:
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))

    title = compact(title)
    header = compact(section + excerpt)
    category = infer_category(title)
    kind = _kind(title)
    # 整册的第一个章节无法代表全书。无明确主题的单篇材料才借首节补全。
    if category == "general" and kind != "compendium":
        category = infer_category(header)
        if kind == "standalone" and not re.search(r"办法|规定|细则|条例|节选", title):
            kind = _kind(compact(section) or header[:48])

    # 学年按起始年；群文件下载日期、文中引用的其他年份均不能作为生效年。
    dated = re.sub(r"(?:群文件|下载|上传)\d{4}[-./]\d{1,2}[-./]\d{1,2}", "", title)
    year = _YEAR.search(dated) or re.search(
        r"[〔【\[]((?:19|20)\d{2})[〕】\]]|((?:19|20)\d{2})(?=年版|版|年修订|[-—–]\d{4}学年)", header
    )
    return DocMetadata(
        category=category,
        doc_kind=kind,
        effective_year=int(year[year.lastindex]) if year else None,
        is_historical=bool(_HISTORICAL.search(title + compact(section))),
        award_scope=_award_scope(title + compact(section)) if category == "scholarship" else "general",
    )


def candidate_ids(
    documents: dict[int, DocMetadata],
    filters: SearchFilters,
) -> list[int]:
    """在已授权的就绪集合内筛选。空集交由检索器回退，通知和目录保留独立价值。"""
    selected = {
        key: meta for key, meta in documents.items()
        if (filters.include_historical or filters.year is not None or not meta.is_historical)
        and (filters.year is None or meta.effective_year == filters.year)
        and (filters.category in (None, "general") or meta.category == filters.category)
        and (filters.award_scope in (None, "general") or meta.award_scope == filters.award_scope)
    }
    if filters.prefer_standalone and any(m.doc_kind == "standalone" for m in selected.values()):
        return [key for key, meta in selected.items() if meta.doc_kind != "compendium"]
    return list(selected)
