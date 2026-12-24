"""Command line: plan, run, demo."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from .model import ApiBackend, CliBackend, ScriptedBackend
from .study import ABLATIONS, run_study
from .swarm import RunConfig, Swarm, discover_functions, summary

FIXTURES = Path(__file__).resolve().parent / "demo_fixtures"

PRESETS = {"full": {"package": None, "modules": "", "ablations": ""}}

DEMO_PLAN = {
    # the model gets it right
    "paginate": ["strong"],
    "chunk": ["strong"],
    "humanize_bytes": ["strong"],
    "parse_duration": ["strong"],
    "dedupe": ["strong"],
    "split_quota": ["strong"],
    "backoff": ["strong"],
    "median": ["strong"],
    "slugify": ["strong"],
    # it invents a function that does not exist, then fixes it from the error text
    "normalize": ["hallucinated", "strong"],
    # it writes a test that passes and asserts nothing
    "clamp": ["weak"],
    # it passes alone because it reads a file the worker left behind, then fixes it
    "safe_div": ["artifact_dependent", "strong"],
    # it fails on its own for an unrelated reason, then fixes it
    "moving_average": ["broken", "strong"],
}


def _backend(args):
    if args.backend == "cli":
        if not args.model_cmd:
            raise SystemExit("--backend cli needs --model-cmd")
        return CliBackend(args.model_cmd)
    plan = {}
    if args.plan:
        plan = json.loads(Path(args.plan).read_text())
    return ScriptedBackend.from_path(Path(args.cases) if args.cases else None, plan=plan)


def cmd_plan(args) -> int:
    tickets = discover_functions(Path(args.target))
    for ticket in tickets:
        print(f"{ticket.module}.{ticket.function}  ({ticket.file})")
    print(f"\n{len(tickets)} tickets")
    return 0


def cmd_run(args) -> int:
    target = Path(args.target).resolve()
    scratch = Path(args.scratch).resolve() if args.scratch else Path(tempfile.mkdtemp(prefix="swarmtest-"))
    config = RunConfig(
        target=target,
        scratch=scratch,
        backend=_backend(args),
        workers=args.workers,
        max_retries=args.max_retries,
        lease_seconds=args.lease_seconds,
        mutation=not args.no_mutation,
        mutation_limit=args.mutation_limit,
        require_kill=not args.allow_weak,
        min_kill_rate=args.min_kill_rate,
        flaky_check=not args.no_flaky_check,
        resume=args.resume,
    )
    report = Swarm(config).run()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(summary(report))
        print(f"\nreport: {scratch / 'report.json'}\nevents: {scratch / 'events.jsonl'}")
    return 0 if report["final_suite_passed"] else 1


def build_demo_repo(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURES / "toylib.py", dest / "toylib.py")
    shutil.copyfile(FIXTURES / "cases.json", dest / "cases.json")
    (dest / "README.md").write_text(
        "# demo target\n\nA module with functions and no tests, which is what the swarm eats.\n"
    )
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "-A"],
        ["git", "-c", "user.name=demo", "-c", "user.email=demo@localhost", "commit", "-qm", "target with no tests"],
    ):
        subprocess.run(command, cwd=str(dest), check=True, capture_output=True, text=True)
    return dest

def _remove_readonly(func, path, exc_info):
    os.chmod(path, stat.S_IWRITE)
    func(path)

def cmd_demo(args) -> int:
    root = Path(tempfile.mkdtemp(prefix="swarmtest-demo-"))
    try:
        target = build_demo_repo(root / "target")
        scratch = root / "run"
        config = RunConfig(
            target=target,
            scratch=scratch,
            backend=ScriptedBackend.from_path(target / "cases.json", plan=DEMO_PLAN),
            workers=args.workers,
            mutation=not args.no_mutation,
            mutation_limit=args.mutation_limit,
        )
        print(summary(Swarm(config).run()))
        if args.keep:
            print(f"\nreport: {scratch / 'report.json'}\nevents: {scratch / 'events.jsonl'}")
        report = json.loads((scratch / "report.json").read_text())
        return 0 if report["final_suite_passed"] else 1
    finally:
        if not args.keep:
            shutil.rmtree(root, onerror=_remove_readonly)


def cmd_study(args) -> int:
    preset = PRESETS.get(args.preset or "", {})
    args.package = args.package or preset.get("package")
    args.modules = args.modules or preset.get("modules")
    args.ablations = args.ablations or preset.get("ablations")
    plan = json.loads(Path(args.plan).read_text()) if args.plan else {}
    cases = Path(args.cases) if args.cases else None

    def factory(ablation):
        if args.backend == "api":
            if not args.model:
                raise SystemExit("--backend api needs --model")
            return ApiBackend(model=args.model, base_url=args.base_url,
                              api_key_env=args.api_key_env, min_interval=args.min_interval,
                              timeout=args.api_timeout)
        if args.backend == "cli":
            if not args.model_cmd:
                raise SystemExit("--backend cli needs --model-cmd")
            return CliBackend(args.model_cmd)
        return ScriptedBackend.from_path(cases, plan=plan)

    by_name = {a.name: a for a in ABLATIONS}
    if args.ablations:
        wanted = [by_name[name] for name in args.ablations.split(",") if name in by_name]
    else:
        wanted = list(ABLATIONS)
    scratch = Path(args.scratch).resolve() if args.scratch else Path(tempfile.mkdtemp(prefix="swarmtest-study-"))
    result = run_study(
        target=Path(args.target).resolve(),
        scratch=scratch,
        backend_factory=factory,
        ablations=wanted,
        package=args.package,
        modules=tuple(args.modules.split(",")) if args.modules else (),
        workers=args.workers,
        mutation_limit=args.mutation_limit,
        flaky_check=not args.no_flaky_check,
        pytest_args=tuple(args.pytest_arg),
        limit=args.limit,
        resume=args.resume,
        stop_after=args.stop_after,
    )
    print(result["table"])
    if args.json:
        print(json.dumps({k: v for k, v in result.items() if k != "table"}, indent=2))
    else:
        print(f"\nscratch: {scratch}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="swarmtest", description="a test-writing swarm with trust gates")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("plan", help="list the tickets the swarm would create")
    p.add_argument("--target", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("run", help="run the swarm on a repo")
    p.add_argument("--target", required=True)
    p.add_argument("--scratch")
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--backend", choices=("scripted", "cli"), default="scripted")
    p.add_argument("--model-cmd", help="command that reads a prompt on stdin and writes code to stdout")
    p.add_argument("--cases", help="cases.json for the scripted backend")
    p.add_argument("--plan", help="JSON file of scripted per-attempt behaviours")
    p.add_argument("--max-retries", type=int, default=3)
    p.add_argument("--lease-seconds", type=float, default=90.0)
    p.add_argument("--mutation-limit", type=int, default=4)
    p.add_argument("--min-kill-rate", type=float, default=0.0)
    p.add_argument("--allow-weak", action="store_true", help="keep tests that killed no mutant")
    p.add_argument("--no-mutation", action="store_true")
    p.add_argument("--no-flaky-check", action="store_true")
    p.add_argument("--resume", action="store_true", help="continue a run in an existing scratch dir")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("study", help="run the ablations and tabulate what each gate buys")
    p.add_argument("--target", required=True)
    p.add_argument("--scratch")
    p.add_argument("--preset", choices=sorted(PRESETS), help="a named study shape")
    p.add_argument("--package", help="importable package name for coverage")
    p.add_argument("--modules", help="comma-separated modules to restrict tickets to")
    p.add_argument("--ablations", help="comma-separated ablation names")
    p.add_argument("--backend", choices=("scripted", "cli", "api"), default="scripted")
    p.add_argument("--model-cmd")
    p.add_argument("--model", help="model id for --backend api")
    p.add_argument("--base-url", default="https://api.groq.com/openai/v1")
    p.add_argument("--api-key-env", default="GROQ_API_KEY")
    p.add_argument("--limit", type=int, help="only the first N tickets")
    p.add_argument("--stop-after", type=int, default=None,
                   help="finish this pass after N tickets reach a terminal state, so a long "
                        "run can be chunked across processes that get killed")
    p.add_argument("--resume", action="store_true",
                   help="continue an earlier study in the same scratch dir instead of restarting")
    p.add_argument("--pytest-arg", action="append", default=[],
                   help="extra pytest flags for the target repo, e.g. -p no:asyncio")
    p.add_argument("--api-timeout", type=float, default=120.0,
                   help="seconds to wait for one model reply")
    p.add_argument("--min-interval", type=float, default=6.5,
                   help="seconds between api calls; 6.5 keeps a 10 rpm tier happy")
    p.add_argument("--cases")
    p.add_argument("--plan")
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--mutation-limit", type=int, default=4)
    p.add_argument("--no-flaky-check", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_study)

    p = sub.add_parser("demo", help="build a throwaway target repo and run the whole thing")
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--mutation-limit", type=int, default=4)
    p.add_argument("--no-mutation", action="store_true")
    p.add_argument("--keep", action="store_true")
    p.set_defaults(func=cmd_demo)

    args = parser.parse_args(argv)
    return args.func(args)
