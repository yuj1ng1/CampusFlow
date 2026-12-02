"""校验 MySQL 查询的 AST、安全读子集与逐数据源的学生范围。"""

import re
from dataclasses import dataclass
from decimal import Decimal

from sqlglot import Dialect, exp
from sqlglot.errors import ParseError, SqlglotError
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.tokens import TokenType

from backend.app.core.errors import BusinessError
from backend.app.core.web_fetch import fetch_public_notice
from backend.app.db.models import UserRole

__all__ = ["prepare_query", "fetch_public_notice"]

_TABLES = {"biz_students", "biz_scores", "biz_innovation_credits"}
# 函数和语法节点采用允许列表，新方言节点默认关闭。聚合支持教务核验所需统计。
_NODES = frozenset(
    """
select from table tablealias identifier column alias star where join group having order ordered
limit offset distinct subquery with cte paren and or not eq neq gt gte lt lte is null boolean
literal in between like count sum avg min max round coalesce case if add sub mul div neg
""".split()
)
_SELECT_ARGS = {
    "expressions",
    "from_",
    "where",
    "joins",
    "group",
    "having",
    "order",
    "limit",
    "offset",
    "distinct",
    "with_",
}


@dataclass(frozen=True)
class PreparedQuery:
    """仅向执行层交付重新生成的 SQL 及单独绑定的字面量。"""

    statement: str
    parameters: dict[str, object]


def _denied() -> BusinessError:
    return BusinessError(
        403,
        "SQL_FORBIDDEN",
        "只允许查询授权教务表的单条只读 SELECT",
    )


def _own_only() -> BusinessError:
    return BusinessError(
        403,
        "STUDENT_SCOPE_DENIED",
        "学生仅可按本人绑定学号查询",
    )


def _check_student_scope(tree: exp.Select, student_no: str | None) -> None:
    if not student_no or any(tree.find_all(exp.Subquery, exp.CTE)):
        raise _own_only()
    tables = list(tree.find_all(exp.Table))
    aliases = {table.alias_or_name.casefold() for table in tables}
    where = tree.args.get("where")
    if where is None or len(aliases) != len(tables):
        raise _own_only()

    def source(node: exp.Expr) -> str | None:
        if isinstance(node, exp.Column) and node.name.lower() == "student_no":
            return node.table.casefold() or (next(iter(aliases)) if len(aliases) == 1 else None)
        return None

    # 只有 WHERE 的必要合取项才构成授权。每个参与 JOIN 的物理表还会单独加本人过滤。
    own_filter = False
    for term in where.this.flatten() if isinstance(where.this, exp.And) else [where.this]:
        term = term.unnest()
        if not isinstance(term, exp.EQ):
            continue
        for column, value in ((term.this, term.expression), (term.expression, term.this)):
            if source(column) in aliases and isinstance(value, exp.Literal):
                if value.this != student_no:
                    raise _own_only()
                own_filter = True
    if not own_filter:
        raise _own_only()
    for table in tables:
        inner = (
            exp.select("*")
            .from_(table.name)
            .where(exp.column("student_no").eq(exp.Literal.string(student_no)))
        )
        table.replace(inner.subquery(table.alias_or_name))


def prepare_query(
    sql: str,
    role: UserRole,
    student_no: str | None,
) -> PreparedQuery:
    """校验整棵树，给每个学生数据源加过滤，绑定参数并限制返回行数。"""
    if len(sql) > 8000 or "/*" in sql or role not in {"student", "teacher_admin"}:
        raise _denied()
    try:
        dialect = Dialect.get_or_raise("mysql")
        tokens = dialect.tokenize(sql)
        # 先定性多语句、写入及导出请求，避免把其中的语法错误交给模型纠错。
        if not tokens or tokens[0].token_type not in {TokenType.SELECT, TokenType.WITH}:
            raise _denied()
        if any(token.token_type == TokenType.SEMICOLON for token in tokens[:-1]):
            raise _denied()
        if any(token.token_type == TokenType.INTO for token in tokens):
            raise _denied()
        statements = dialect.parser().parse(tokens, sql=sql)
    except (ParseError, RecursionError):
        raise BusinessError(
            422,
            "SQL_INVALID",
            "查询语法有误，请按教务表结构修正",
        ) from None
    except SqlglotError:
        raise _denied() from None
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise _denied()
    tree = statements[0]
    tables = list(tree.find_all(exp.Table))
    if not tables:
        raise _denied()
    for table in tables:
        if table.db or table.catalog or not isinstance(table.this, exp.Identifier):
            raise _denied()
    # 逐个 SELECT 作用域区分真实表和派生关系，CTE 的名字本身不能授予读表权限。
    try:
        physical = [
            source
            for scope in traverse_scope(tree)
            for _, source in scope.selected_sources.values()
            if isinstance(source, exp.Table)
        ]
    except SqlglotError:
        raise _denied() from None
    if not physical or any(table.name.casefold() not in _TABLES for table in physical):
        raise _denied()
    for node in tree.walk():
        if node.key not in _NODES or node.comments:
            raise _denied()
        if isinstance(node, exp.Identifier) and not re.fullmatch(r"[^\W\d]\w*", node.name):
            raise _denied()
        if isinstance(node, exp.Select) and any(
            v for k, v in node.args.items() if k not in _SELECT_ARGS
        ):
            raise _denied()
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise _denied()
        if isinstance(node, exp.Column) and (node.db or node.catalog):
            raise _denied()
    if role == "student":
        _check_student_scope(tree, student_no)

    # LIMIT 和 OFFSET 只接受非负整数常量。其他 SQL 字面量交给驱动绑定。
    for clause in tree.find_all(exp.Limit, exp.Offset):
        if (
            not isinstance(clause.expression, exp.Literal)
            or not clause.expression.is_int
            or len(clause.expression.this) > 18
        ):
            raise _denied()
    limit = tree.args.get("limit")
    tree = tree.limit(min(50, int(limit.expression.this)) if limit else 50)
    parameters: dict[str, object] = {}
    for literal in list(tree.find_all(exp.Literal)):
        if isinstance(literal.parent, (exp.Limit, exp.Offset)):
            continue
        key = f"cf_value_{len(parameters)}"
        parameters[key] = literal.this if literal.is_string else Decimal(literal.this)
        literal.replace(exp.Placeholder(this=key))
    statement = tree.hint("MAX_EXECUTION_TIME(3000)").sql(dialect="mysql", identify=True)
    return PreparedQuery(statement, parameters)
