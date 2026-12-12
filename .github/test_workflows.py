#!/usr/bin/env python3
"""Static contract tests for .github/workflows/*.yml (zero external dependencies)."""

from pathlib import Path
import re
import unittest

WORKFLOWS_DIR = Path(__file__).resolve().parent / "workflows"
PRIMARY_WIRED_WORKFLOWS = [('ci.yml', 'build-and-test')]
EXPECTED_RUNS_ON = "ubuntu-latest"


def strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def parse_jobs(text: str) -> dict[str, dict[str, object]]:
    """Minimal indentation-aware parser for GitHub Actions jobs blocks."""
    lines = text.splitlines()
    jobs: dict[str, dict[str, object]] = {}
    in_jobs = False
    jobs_indent = -1
    current_job: str | None = None
    job_indent = -1
    block_scalar_indent: int | None = None

    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))

        if block_scalar_indent is not None:
            if indent > block_scalar_indent:
                if current_job is not None:
                    jobs[current_job]["lines"].append(raw)
                continue
            block_scalar_indent = None

        code = strip_comment(raw)
        if not code.strip():
            continue

        if not in_jobs:
            if indent == 0 and re.match(r"^jobs:\s*$", code):
                in_jobs = True
                jobs_indent = indent
            continue

        if indent <= jobs_indent:
            in_jobs = False
            current_job = None
            continue

        if current_job is None or indent == job_indent:
            m = re.match(r"^([A-Za-z0-9_-]+):\s*$", code.strip())
            if m and (job_indent == -1 or indent == job_indent):
                current_job = m.group(1)
                job_indent = indent
                jobs[current_job] = {
                    "line": idx,
                    "runs_on": None,
                    "timeout_minutes": None,
                    "lines": [],
                }
                continue

        if current_job is not None:
            jobs[current_job]["lines"].append(raw)
            if indent == job_indent + 2:
                m_runs = re.match(r"^runs-on:\s*(.+)$", code.strip())
                if m_runs:
                    jobs[current_job]["runs_on"] = m_runs.group(1).strip()
                m_timeout = re.match(r"^timeout-minutes:\s*(.+)$", code.strip())
                if m_timeout:
                    jobs[current_job]["timeout_minutes"] = m_timeout.group(1).strip()

            if re.search(r":\s*[|>][+-]?\s*$", code):
                block_scalar_indent = indent

    return jobs


def extract_step_block(lines: list[str], start_idx: int) -> str:
    """Return lines belonging to the step containing start_idx."""
    base_line = lines[start_idx]
    base_indent = len(base_line) - len(base_line.lstrip(" "))
    # If line is `      - uses: ...`, step keys sit at base_indent + 2;
    # if line is `        uses: ...`, step item started at base_indent - 2.
    step_indent = base_indent if base_line.lstrip().startswith("- ") else max(0, base_indent - 2)
    collected = [base_line]
    for raw in lines[start_idx + 1 :]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            collected.append(raw)
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent <= step_indent:
            break
        collected.append(raw)
    return "\n".join(collected)


def iter_workflow_files() -> list[Path]:
    return sorted(
        list(WORKFLOWS_DIR.glob("*.yml")) + list(WORKFLOWS_DIR.glob("*.yaml"))
    )


class WorkflowContractTests(unittest.TestCase):
    def test_workflows_exist_and_have_valid_structure(self) -> None:
        files = iter_workflow_files()
        self.assertGreater(len(files), 0, "Expected at least one workflow file")
        for wf in files:
            text = wf.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), start=1):
                leading = line[: len(line) - len(line.lstrip(" \t"))]
                self.assertNotIn(
                    "\t",
                    leading,
                    f"{wf.name}:{lineno}: tab character in YAML indentation",
                )
            jobs = parse_jobs(text)
            self.assertGreater(
                len(jobs), 0, f"{wf.name}: must define at least one job under jobs:"
            )

    def test_every_job_has_explicit_timeout_minutes(self) -> None:
        for wf in iter_workflow_files():
            jobs = parse_jobs(wf.read_text(encoding="utf-8"))
            for job_name, job in jobs.items():
                raw_timeout = job["timeout_minutes"]
                self.assertIsNotNone(
                    raw_timeout,
                    f"{wf.name}#{job_name}: missing explicit timeout-minutes",
                )
                self.assertRegex(
                    str(raw_timeout),
                    r"^[0-9]+$",
                    f"{wf.name}#{job_name}: timeout-minutes must be an integer, got {raw_timeout!r}",
                )
                timeout_val = int(str(raw_timeout))
                self.assertGreaterEqual(timeout_val, 1, f"{wf.name}#{job_name}: timeout < 1")
                self.assertLessEqual(timeout_val, 180, f"{wf.name}#{job_name}: timeout > 180")

    def test_runs_on_policy(self) -> None:
        for wf in iter_workflow_files():
            jobs = parse_jobs(wf.read_text(encoding="utf-8"))
            for job_name, job in jobs.items():
                self.assertEqual(
                    job["runs_on"],
                    EXPECTED_RUNS_ON,
                    f"{wf.name}#{job_name}: expected runs-on {EXPECTED_RUNS_ON!r}",
                )

    def test_ci_evidence_is_bounded(self) -> None:
        for wf in iter_workflow_files():
            text = wf.read_text(encoding="utf-8")
            if "ci-evidence" not in text:
                continue
            self.assertRegex(
                text,
                r"tail -n \+|mtime \+",
                f"{wf.name}: ci-evidence write must prune old directories",
            )
            self.assertIn(
                "failure()",
                text,
                f"{wf.name}: ci-evidence host-disk copy must be gated on failure()",
            )

    def test_prebaked_install_skips(self) -> None:
        for wf in iter_workflow_files():
            text = wf.read_text(encoding="utf-8")
            lines = text.splitlines()
            for idx, line in enumerate(lines):
                if "actions/setup-node@" in line:
                    step_block = extract_step_block(lines, idx)
                    if re.search(r"\bcache\s*:", step_block):
                        self.assertIn(
                            "github-hosted",
                            step_block,
                            f"{wf.name}:{idx + 1}: setup-node cache must be guarded with runner.environment == 'github-hosted'",
                        )
                if "playwright install" in line:
                    window = "\n".join(lines[max(0, idx - 6) : idx + 2])
                    self.assertTrue(
                        "executablePath" in window or "AIRBOTIX_CI_PREBAKED" in window,
                        f"{wf.name}:{idx + 1}: playwright install must check for pre-baked browser first",
                    )
                if "apt-get install" in line:
                    window = "\n".join(lines[max(0, idx - 4) : idx + 1])
                    self.assertIn(
                        "command -v",
                        window,
                        f"{wf.name}:{idx + 1}: apt-get install must guard with command -v",
                    )

    def test_primary_workflow_runs_workflow_tests(self) -> None:
        for wf_name, job_name in PRIMARY_WIRED_WORKFLOWS:
            wf = WORKFLOWS_DIR / wf_name
            self.assertTrue(wf.is_file(), f"Missing primary workflow {wf_name}")
            jobs = parse_jobs(wf.read_text(encoding="utf-8"))
            self.assertIn(job_name, jobs, f"{wf_name}: missing job {job_name}")
            job_body = "\n".join(jobs[job_name]["lines"])
            self.assertIn(
                "python3 -m unittest discover -s .github -p 'test_*.py'",
                job_body,
                f"{wf_name}#{job_name}: must run python3 -m unittest discover -s .github -p 'test_*.py'",
            )


if __name__ == "__main__":
    unittest.main()
