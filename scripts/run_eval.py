"""从命令行运行与管理员 API 相同的消融评测，可导出汇总。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessError
from backend.app.db.session import build_engine
from backend.app.eval.dataset import DATASETS, STRATEGIES, load_cases
from backend.app.eval.metrics import MEASURES
from backend.app.eval.runner import MAX_CONCURRENCY, EvalRunner
from backend.app.rag.services import open_rag_services


def parser() -> argparse.ArgumentParser:
    """默认沿用 40 题，内置题集与外部文件互斥。"""
    command = argparse.ArgumentParser(description="CampusFlow 教务消融评测")
    command.add_argument(
        "--strategy",
        choices=[*STRATEGIES, "all"],
        default="all",
        help="被测策略",
    )
    command.add_argument(
        "--limit",
        type=int,
        help="仅运行数据集的前 N 题",
    )
    datasets = command.add_mutually_exclusive_group()
    datasets.add_argument(
        "--dataset-id",
        choices=DATASETS,
        help="内置评测集，默认 sim_40",
    )
    datasets.add_argument(
        "--dataset",
        type=Path,
        help="评测集 JSON 路径",
    )
    command.add_argument(
        "--concurrency",
        type=int,
        choices=range(1, MAX_CONCURRENCY + 1),
        default=2,
    )
    command.add_argument(
        "--run-name",
        default="教务消融评测",
        help="批次名称",
    )
    command.add_argument(
        "--export",
        "--output",
        type=Path,
        help="汇总报告的 .md 或 .json 路径",
    )
    return command


def export_report(path: Path, summaries: list[dict]) -> None:
    """导出已持久化批次的指标与状态，空值显示为未测。"""
    if path.suffix.lower() == ".json":
        content = json.dumps(
            summaries,
            default=str,
            ensure_ascii=False,
            indent=2,
        )
    else:
        keys = list(MEASURES)
        lines = [
            "# 教务消融评测结果",
            "",
            "| 批次 | 策略 | 状态 | " + " | ".join(keys) + " |",
            "|" + " --- |" * (3 + len(keys)),
        ]
        for row in summaries:
            values = [row["run_id"], row["strategy_tag"], row["status"], *(row[k] for k in keys)]
            lines.append(
                "| "
                + " | ".join("未测" if value is None else str(value) for value in values)
                + " |"
            )
        content = "\n".join(lines)
    path.write_text(content + "\n", encoding="utf-8")


async def run(args: argparse.Namespace) -> int:
    """逐组使用相同样本；返回失败退出码并保留数据库的错误证据。"""
    cases = load_cases(args.dataset)
    if args.limit is not None:
        cases = cases[: args.limit]
    cfg = Settings()
    engine = build_engine(cfg.mysql_dsn.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    summaries = []
    try:
        async with open_rag_services(
            cfg,
            engine,
            sessions,
        ) as rag:
            runner = EvalRunner(
                cfg,
                engine,
                sessions,
                rag,
            )
            runner.start()
            try:
                for strategy in STRATEGIES if args.strategy == "all" else [args.strategy]:
                    run_id, task = await runner.launch(
                        args.run_name,
                        strategy,
                        cases,
                        args.concurrency,
                        dataset_id=args.dataset_id,
                    )
                    await task
                    result = await runner.reports.detail(run_id)
                    details = result.pop("results")
                    errors = sorted({r["error_code"] for r in details if r.get("error_code")})
                    summaries.append({**result, "error_codes": errors})
                    print(
                        json.dumps(
                            {
                                "run_id": run_id,
                                "strategy": strategy,
                                "status": result["status"],
                                "errors": errors,
                            },
                            ensure_ascii=False,
                        )
                    )
            finally:
                await runner.close()
    finally:
        await engine.dispose()
    if args.export:
        export_report(args.export, summaries)
    return int(any(row["status"] != "completed" for row in summaries))


def main(argv: list[str] | None = None) -> int:
    """校验命令行与配置，公开错误不包含数据源连接信息。"""
    command = parser()
    args = command.parse_args(argv)
    if args.dataset is None:
        args.dataset_id = args.dataset_id or "sim_40"
        args.dataset = DATASETS[args.dataset_id]
    else:
        args.dataset_id = next(
            (key for key, path in DATASETS.items() if path == args.dataset.resolve()),
            "custom",
        )
    if args.limit is not None and args.limit < 1:
        command.error("limit 应大于零")
    if not 1 <= len(args.run_name.strip()) <= 128:
        command.error("批次名称须为 1~128 字")
    if args.export and (
        args.export.suffix.lower() not in {".md", ".json"}
        or args.export.resolve() in {args.dataset.resolve(), *DATASETS.values()}
    ):
        command.error("请使用独立的 .md 或 .json 汇总路径")
    try:
        return asyncio.run(run(args))
    except BusinessError as exc:
        print(f"{exc.code} {exc.detail}", file=sys.stderr)
    except (OSError, ValidationError) as exc:
        print(f"评测配置或路径无效 ({type(exc).__name__})", file=sys.stderr)
    except Exception as exc:
        print(f"评测服务不可用 ({type(exc).__name__})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
