"""在空白演示库初始化固定的教务样本，也可补齐已初始化库的缺项。"""

import asyncio
import sys
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import SettingsError
from sqlalchemy import Table, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.app.core.config import Settings
from backend.app.core.security import BCRYPT_MAX_BYTES, hash_password
from backend.app.db.models import BizInnovationCredit, BizScore, BizStudent, SysUser
from backend.app.db.session import build_engine

COHORT_SIZE = 20
LAST_ACADEMIC_YEAR = 2025
SURNAMES = "陈林黄周许郑蒋邓谢何宋高唐梁吴叶傅徐钟罗"
GIVEN_NAMES = (
    "思远", "书涵", "景宁", "嘉树", "知夏", "明越", "若清", "致远", "予安", "云初",
    "可心", "锦程", "晓声", "文嘉", "星遥", "宜宁", "书航", "雨桐", "亦舟", "清和",
)

# 每学期两门公共课、两门专业课，覆盖入学至 2025-2026 学年的成绩。
COMMON_CURRICULUM = (
    (("GG101", "高等数学（一）", "required", 4), ("GG103", "大学英语（一）", "required", 3)),
    (("GG102", "高等数学（二）", "required", 4), ("GG104", "大学英语（二）", "required", 3)),
    (("GG201", "线性代数", "required", 3), ("GG203", "科技写作", "elective", 2)),
    (("GG202", "概率论与数理统计", "required", 3), ("GG204", "工程伦理", "elective", 2)),
    (("GG301", "形势与政策专题", "required", 1), ("GG302", "知识产权基础", "elective", 2)),
    (("GG303", "大学生职业规划", "required", 1), ("GG304", "创新创业训练", "practice", 2)),
)
MAJOR_CURRICULA = {
    "计算机科学与技术": (
        (("CS101", "程序设计基础", "required", 4), ("CS102", "计算机导论", "required", 2)),
        (("CS103", "面向对象程序设计", "required", 3), ("CS104", "离散数学", "required", 3)),
        (("CS201", "数据结构", "required", 4), ("CS202", "计算机组成原理", "required", 3)),
        (("CS203", "数据库原理", "required", 3), ("CS204", "数据结构课程设计", "practice", 2)),
        (("CS301", "操作系统", "required", 4), ("CS302", "计算机网络", "required", 3)),
        (("CS303", "软件工程", "required", 3), ("CS304", "软件工程实践", "practice", 2)),
    ),
    "自动化": (
        (("AU101", "工程制图", "required", 3), ("AU102", "自动化导论", "required", 2)),
        (("AU103", "电路原理", "required", 4), ("AU104", "电工实训", "practice", 2)),
        (("AU201", "模拟电子技术", "required", 4), ("AU202", "信号与系统", "required", 3)),
        (("AU203", "数字电子技术", "required", 3), ("AU204", "电子技术课程设计", "practice", 2)),
        (("AU301", "自动控制原理", "required", 4), ("AU302", "微机原理与接口", "required", 3)),
        (("AU303", "过程控制工程", "required", 3), ("AU304", "控制系统综合实验", "practice", 2)),
    ),
}
COMPETITION_CREDITS = {
    "国家级一等奖": Decimal("3.0"),
    "国家级二等奖": Decimal("2.5"),
    "国家级三等奖": Decimal("2.0"),
    "省级一等奖": Decimal("2.0"),
    "省级二等奖": Decimal("1.5"),
    "省级三等奖": Decimal("1.0"),
    "校级一等奖": Decimal("1.0"),
    "校级二等奖": Decimal("0.5"),
    "校级三等奖": Decimal("0.5"),
}
SPECIAL_AWARDS = {
    "20230101": "省级二等奖",
    "20230102": "省级一等奖",
    "20230105": "省级三等奖",
    "20230201": "校级二等奖",
}


class SeedSettings(Settings):
    """在数据库配置之外，仅为初始化进程读取两个演示账号的密码。"""

    demo_student_password: SecretStr
    demo_admin_password: SecretStr

    @field_validator("demo_student_password", "demo_admin_password")
    @classmethod
    def validate_demo_password(cls, value: SecretStr) -> SecretStr:
        """拒绝模板值、空密码和 bcrypt 无法处理的超长密码。"""
        password = value.get_secret_value()
        if password in {"replace_student_demo_password", "replace_admin_demo_password"}:
            raise ValueError("请替换演示账号密码的模板值")
        if not password.strip() or len(password.encode("utf-8")) > BCRYPT_MAX_BYTES:
            raise ValueError("演示账号密码必须非空且至多为 72 个 UTF-8 字节")
        return value


class SeedError(Exception):
    """演示库冲突或并发初始化失败时可公开的说明。"""


@dataclass
class MockData:
    """将固定的学生、课程记录和创新成果按写入顺序分组。"""

    students: list[dict[str, Any]]
    scores: list[dict[str, Any]]
    innovation: list[dict[str, Any]]


def _score_rows(
    student_no: str,
    major: str,
    grade: int,
    rank: int,
) -> list[dict[str, Any]]:
    course_rows = []
    term_count = (LAST_ACADEMIC_YEAR - grade + 1) * 2
    for term_index in range(term_count):
        year = grade + term_index // 2
        semester = f"{year}-{year + 1}-{term_index % 2 + 1}"
        courses = COMMON_CURRICULUM[term_index] + MAJOR_CURRICULA[major][term_index]
        for course_index, (code, name, kind, credits) in enumerate(courses):
            score = Decimal(97 - rank + (term_index * 3 + course_index * 2 + rank) % 7 - 3)
            if student_no == "20230103" and code == "CS301":
                # 补考只改变计入绩点的档位，初修分数与挂科事实保留供附件二核验。
                score = Decimal(53)
                grade_point = Decimal("1.00")
                failed, makeup_passed = 1, 1
            else:
                grade_point = (score - 50) / 10
                failed, makeup_passed = 0, 0
            course_rows.append(
                {
                    "student_no": student_no,
                    "course_code": code,
                    "course_name": name,
                    "course_type": kind,
                    "credits": Decimal(credits),
                    "score": score,
                    "grade_point": grade_point,
                    "is_failed": failed,
                    "makeup_passed": makeup_passed,
                    "semester": semester,
                }
            )
    return course_rows


def _innovation_rows(student_no: str, major: str, position: int) -> list[dict[str, Any]]:
    levels = tuple(COMPETITION_CREDITS)
    award_level = SPECIAL_AWARDS.get(student_no, levels[(position - 1) % len(levels)])
    competition = {
        "计算机科学与技术": "大学生程序设计竞赛",
        "自动化": "大学生智能控制竞赛",
    }[major]
    return [
        {
            "student_no": student_no,
            "category": "competition",
            "award_level": award_level,
            "title": competition,
            "recognized_credits": COMPETITION_CREDITS[award_level],
            "verified": 1,
            "awarded_date": date(2026, 5, position),
        },
        {
            "student_no": student_no,
            "category": "project",
            "award_level": "校级",
            "title": "科研训练创新项目",
            "recognized_credits": Decimal("0.5"),
            "verified": int(student_no != "20230201"),
            "awarded_date": date(2026, 6, position),
        },
    ]


def generate_mock_data() -> MockData:
    """生成四个专业年级组共 80 名学生，按课程学分计算累计绩点。"""
    data = MockData(students=[], scores=[], innovation=[])
    for grade in (2023, 2024):
        for major_index, major in enumerate(MAJOR_CURRICULA, start=1):
            for position in range(1, COHORT_SIZE + 1):
                student_no = f"{grade}{major_index:02d}{position:02d}"
                rank = {"20230101": 2, "20230102": 1}.get(student_no, position)
                course_rows = _score_rows(student_no, major, grade, rank)

                weighted_points = sum(row["credits"] * row["grade_point"] for row in course_rows)
                total_credits = sum(row["credits"] for row in course_rows)
                gpa = (weighted_points / total_credits).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
                given_name_index = (position + major_index * 5 + (grade - 2023) * 10) % COHORT_SIZE
                data.students.append(
                    {
                        "student_no": student_no,
                        "name": SURNAMES[position - 1] + GIVEN_NAMES[given_name_index],
                        "major": major,
                        "grade": grade,
                        "gpa": gpa,
                        "comprehensive_rank_pct": Decimal(rank * 100) / COHORT_SIZE,
                        "has_disciplinary_record": int(student_no == "20240101"),
                    }
                )
                data.scores.extend(course_rows)
                data.innovation.extend(_innovation_rows(student_no, major, position))
    return data


async def _insert_missing(
    connection: AsyncConnection,
    table: Table,
    rows: list[dict[str, Any]],
    key_fields: tuple[str, ...],
) -> int:
    # 成绩与学分表的基线没有联合唯一键，持锁后按各自业务键检查缺项。
    columns = [table.c[field] for field in key_fields]
    first_key = key_fields[0]
    selected_keys = select(*columns).where(columns[0].in_({row[first_key] for row in rows}))
    existing = {tuple(row) for row in await connection.execute(selected_keys)}
    missing = [
        row for row in rows
        if tuple(row[field] for field in key_fields) not in existing
    ]
    if missing:
        await connection.execute(table.insert(), missing)
    return len(missing)


async def _seed_accounts(connection: AsyncConnection, settings: SeedSettings) -> int:
    table = SysUser.__table__
    identities = {
        "student_demo": ("学生演示账号", "student", "20230101", settings.demo_student_password),
        "admin_demo": ("教务管理员演示账号", "teacher_admin", None, settings.demo_admin_password),
    }
    account_query = select(
        table.c.username,
        table.c.role,
        table.c.student_no,
    ).where(table.c.username.in_(identities))
    existing: set[str] = set()
    for username, role, student_no in await connection.execute(account_query):
        identity = identities.get(username)
        if identity is None or (role, student_no) != identity[1:3]:
            raise SeedError("现有演示账号与预设角色或学号绑定冲突")
        existing.add(username)

    missing = [
        {
            "username": username,
            "display_name": display_name,
            "role": role,
            "student_no": student_no,
            "password_hash": hash_password(password.get_secret_value()),
        }
        for username, (display_name, role, student_no, password) in identities.items()
        if username not in existing
    ]
    if missing:
        await connection.execute(table.insert(), missing)
    return len(missing)


async def seed_mock_data(settings: SeedSettings) -> dict[str, int]:
    """加 MySQL 会话锁并按单个事务补齐样本，保留已有记录及演示密码。"""
    data = generate_mock_data()
    engine = build_engine(settings.mysql_dsn.get_secret_value())
    try:
        async with engine.connect() as connection:
            lock = await connection.scalar(text("SELECT GET_LOCK('campusflow.stage1.seed', 10)"))
            if lock != 1:
                raise SeedError("未获取模拟数据初始化锁，请稍后重试")
            await connection.commit()
            async with connection.begin():
                return {
                    "biz_students": await _insert_missing(
                        connection,
                        BizStudent.__table__,
                        data.students,
                        ("student_no",),
                    ),
                    "biz_scores": await _insert_missing(
                        connection,
                        BizScore.__table__,
                        data.scores,
                        ("student_no", "course_code", "semester"),
                    ),
                    "biz_innovation_credits": await _insert_missing(
                        connection,
                        BizInnovationCredit.__table__,
                        data.innovation,
                        ("student_no", "category", "title", "awarded_date"),
                    ),
                    "sys_users": await _seed_accounts(connection, settings),
                }
    finally:
        # 专用引擎关闭物理连接，成功或回滚后由 MySQL 释放该会话持有的锁。
        await engine.dispose()


def main() -> int:
    """运行一次初始化并输出新增行数，遇到配置或数据库错误时返回非零状态。"""
    try:
        inserted = asyncio.run(seed_mock_data(SeedSettings()))
    except (ValidationError, SettingsError):
        print("初始化配置无效，请检查 MYSQL_DSN、JWT 密钥及两个演示密码。", file=sys.stderr)
        return 1
    except SeedError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(f"数据库操作失败（{type(exc).__name__}），请检查连接及建表状态。", file=sys.stderr)
        return 1

    summary = "，".join(f"{table} 新增 {count} 条" for table, count in inserted.items())
    print(f"模拟数据初始化完成。{summary}。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
