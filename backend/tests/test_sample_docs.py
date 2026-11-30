"""验证样本文档的文本、表格及其与确定性教务数据的对应关系。"""

from collections import Counter
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pdfplumber
import pytest
from docx import Document

from scripts.seed_mock_data import MockData, generate_mock_data

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "data" / "sample_docs"
SCHOLARSHIP = "本科生奖学金评定办法.pdf"
COMPETITION = "学科竞赛综测加分与创新学分认定细则.pdf"
LEGACY_EXAM = "本科生补考与缓考管理规定（旧版）.pdf"
ATTACHMENT = "附件二_校级优秀学生奖学金课程成绩认定细则.docx"
INTERNAL_REVIEW = "校级优秀学生奖学金初审工作细则（内部）.docx"
THRESHOLD_HEADER = ["专业", "累计GPA", "综测排名百分比", "已核验创新学分"]
COMPETITION_HEADER = ["竞赛层级", "奖项", "综测加分（分）", "创新学分"]


def _extract_table(
    filename: str,
    page_number: int,
    header: list[str],
) -> tuple[str, list[list[str]]]:
    with pdfplumber.open(SAMPLE_DIR / filename) as doc:
        page = doc.pages[page_number - 1]
        for candidate in page.extract_tables():
            rows = [["".join((cell or "").split()) for cell in row] for row in candidate]
            if rows and rows[0] == header:
                assert all(len(row) == len(header) and all(row) for row in rows)
                return "".join(page.extract_text().split()), rows[1:]
    pytest.fail(f"{filename} 第 {page_number} 页未提取到指定表头")


@pytest.fixture(scope="module")
def mock_data() -> MockData:
    return generate_mock_data()


def test_policy_corpus_has_all_formats_and_review_documents() -> None:
    files = {path.name for path in SAMPLE_DIR.iterdir() if path.is_file()}
    assert files == {
        SCHOLARSHIP,
        COMPETITION,
        LEGACY_EXAM,
        ATTACHMENT,
        INTERNAL_REVIEW,
        "本科生综合测评实施办法.md",
        "本科生课程成绩与绩点记载细则.md",
        "创新学分复核及异常材料处置指引（内部）.md",
    }
    review = Document(SAMPLE_DIR / INTERNAL_REVIEW)
    assert any("内部评审" in paragraph.text for paragraph in review.paragraphs)
    assert "内部评审" in (SAMPLE_DIR / "创新学分复核及异常材料处置指引（内部）.md").read_text(
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("filename", "page_number", "header", "expected_row", "clause"),
    [
        (SCHOLARSHIP, 2, ["奖学金等级", "参评人数占比", "20人组名额上限"],
         ["一等奖", "5%", "1人"], "第五条"),
        (SCHOLARSHIP, 3, THRESHOLD_HEADER,
         ["计算机科学与技术", "≥3.60", "≤10.00%", "≥2.0"], "第八条"),
        (COMPETITION, 1, COMPETITION_HEADER,
         ["省级", "一等奖", "6.0", "2.0"], "第四条"),
        (LEGACY_EXAM, 1, ["事项", "办理节点", "办理要求"],
         ["补考考试", "次学期开学第2周", "教务处统一排考，查验学生证"], "第三条"),
    ],
)
def test_pdf_tables_extract_exact_cells(
    filename: str,
    page_number: int,
    header: list[str],
    expected_row: list[str],
    clause: str,
) -> None:
    text, rows = _extract_table(filename, page_number, header)
    assert expected_row in rows
    assert clause in text


def test_makeup_policy_chain_matches_academic_record(mock_data: MockData) -> None:
    policy_text, _ = _extract_table(
        SCHOLARSHIP,
        2,
        ["奖学金等级", "参评人数占比", "20人组名额上限"],
    )
    assert "第六条" in policy_text and "附件二" in policy_text
    annex = Document(SAMPLE_DIR / ATTACHMENT)
    article_five = next(p.text for p in annex.paragraphs if p.text.startswith("第五条"))
    assert "即使补考通过，也不符合" in article_five
    assert [cell.text for cell in annex.tables[0].rows[1].cells] == [
        "必修课补考通过", "初修挂科", "不符合",
    ]

    failed = [
        row for row in mock_data.scores
        if row["student_no"] == "20230103" and row["is_failed"]
    ]
    assert len(failed) == 1
    course = failed[0]
    assert (course["course_code"], course["course_type"], course["semester"]) == (
        "CS301", "required", "2025-2026-1",
    )
    assert course["score"] == 53
    assert course["makeup_passed"] == 1
    assert course["grade_point"] == Decimal("1.00")


def test_competition_table_matches_all_award_credits(mock_data: MockData) -> None:
    policy_text, rows = _extract_table(COMPETITION, 1, COMPETITION_HEADER)
    expected_credits = {level + award: Decimal(credits) for level, award, _, credits in rows}
    assert len(expected_credits) == 9
    assert "每项认定创新学分0.5" in policy_text
    for award in mock_data.innovation:
        expected = (
            expected_credits[award["award_level"]]
            if award["category"] == "competition"
            else Decimal("0.5")
        )
        assert award["recognized_credits"] == expected


def test_all_cohorts_have_complete_scores_and_consistent_gpa(mock_data: MockData) -> None:
    assert mock_data == generate_mock_data()
    cohorts = Counter((row["major"], row["grade"]) for row in mock_data.students)
    assert cohorts == {
        ("计算机科学与技术", 2023): 20,
        ("计算机科学与技术", 2024): 20,
        ("自动化", 2023): 20,
        ("自动化", 2024): 20,
    }
    assert len(mock_data.scores) == 1600
    assert len(mock_data.innovation) == 160
    for major, grade in cohorts:
        percentiles = {
            row["comprehensive_rank_pct"]
            for row in mock_data.students
            if (row["major"], row["grade"]) == (major, grade)
        }
        assert percentiles == set(range(5, 101, 5))
    for student in mock_data.students:
        student_no = student["student_no"]
        scores = [row for row in mock_data.scores if row["student_no"] == student_no]
        assert len(scores) == (4 * 6 if student["grade"] == 2023 else 4 * 4)
        assert len({(row["course_code"], row["semester"]) for row in scores}) == len(scores)
        assert sum(row["student_no"] == student_no for row in mock_data.innovation) == 2
        for row in scores:
            expected = Decimal("1.00") if row["makeup_passed"] else (row["score"] - 50) / 10
            assert row["is_failed"] == int(row["score"] < 60)
            assert row["grade_point"] == expected
        weighted = sum(row["credits"] * row["grade_point"] for row in scores)
        average = weighted / sum(row["credits"] for row in scores)
        assert student["gpa"] == average.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def test_key_scholarship_and_privacy_fixtures(mock_data: MockData) -> None:
    _, rows = _extract_table(SCHOLARSHIP, 3, THRESHOLD_HEADER)
    thresholds = {
        row[0]: (Decimal(row[1][1:]), Decimal(row[2][1:-1]), Decimal(row[3][1:]))
        for row in rows
    }
    students = {row["student_no"]: row for row in mock_data.students}
    for student_no, expected_discipline, expected_credit, expected_result in (
        ("20230101", 0, Decimal("2.0"), True),
        ("20230102", 0, Decimal("2.5"), True),
        ("20230201", 0, Decimal("0.5"), False),
        ("20240101", 1, Decimal("3.5"), False),
    ):
        student = students[student_no]
        min_gpa, max_rank, min_credit = thresholds[student["major"]]
        assert student["gpa"] >= min_gpa
        assert student["comprehensive_rank_pct"] <= max_rank
        assert student["has_disciplinary_record"] == expected_discipline
        assert not any(
            row["is_failed"]
            for row in mock_data.scores
            if row["student_no"] == student_no
        )
        verified = sum(
            row["recognized_credits"]
            for row in mock_data.innovation
            if row["student_no"] == student_no
            and row["verified"]
            and date(2025, 9, 1) <= row["awarded_date"] <= date(2026, 8, 31)
        )
        assert verified == expected_credit
        assert (verified >= min_credit and not expected_discipline) is expected_result

    assert students["20230102"]["comprehensive_rank_pct"] == Decimal("5.00")
    assert students["20230102"]["major"] == "计算机科学与技术"
    assert sum(row["student_no"] == "20230105" for row in mock_data.scores) == 24
    assert sum(row["student_no"] == "20230105" for row in mock_data.innovation) == 2
